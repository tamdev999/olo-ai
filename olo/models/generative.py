"""olo/models/generative.py — the model-access seam for worker-side generative calls (decision B,
closing A1; specification §4 and I11).

Every generative call the worker makes goes through ``GenerativeClient.complete``: one
structured request, one typed answer.  Nothing here or in its callers names a provider: the
endpoint, model, key file, prices and the few request options a provider may need come from
configuration (``GenerativeConfig``), so a change of provider changes configuration only.

* **Wire format.** A chat-completions request (``POST <endpoint>/chat/completions``) with a
  system and a user message, ``max_tokens`` and a JSON-object response format.  The answer is
  the first choice's message content, parsed as JSON and checked against the caller's shape
  (olo.models.shapes); fields the shape does not name are dropped.  The model and the build the
  reply names (``system_fingerprint``) are returned with it, so each record can say what
  answered.
* **Request options.** Configuration may set only the options named in ``OPTIONS`` —
  sampling, a stop sequence, and whether and how hard the model reasons — each checked.  No
  other field can be configured: not the output limit under any name, tools, functions,
  server-side search, streaming, several choices or another response format, which would
  bypass a guarantee of this seam.  Validated options are frozen, and checked again as each
  request is built; the seam's own fields are written last.
* **Limits.** ``max_output_tokens`` is sent with every request; an answer cut off at that
  limit, empty, not JSON or not of the shape is no answer (``Refused``), never repaired.
* **Spending.** Every attempt, retries included, is admitted before it is sent: its worst case
  (bytes sent as input tokens, the output limit as output tokens, at the configured prices)
  must fit in what is left of the day's budget, or it is not sent (``OverBudget``).  Each
  attempt is then settled in the usage ledger by how it ended (olo.models.usage): the reported
  usage, or the worst case when none is reported or the outcome is uncertain.
* **Failures.** Timeouts and temporary statuses are retried by the transport; what remains is
  ``Unavailable`` (try later) or ``Refused`` (this request will not succeed: refused by the
  service, malformed or cut off).  The caller decides what no answer means; for discovery it
  is "undecided, retried" (S2).
"""
from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Optional

from olo.models.shapes import Invalid, Shape
from olo.models.transport import (
    MAX_ATTEMPTS,
    Attempt,
    Refused,
    endpoint,
    post_json,
    read_key,
    rejection,
)
from olo.models.usage import Charge, Ledger, Limits, Ticket

__all__ = [
    "OPTIONS",
    "Completion",
    "GenerativeClient",
    "GenerativeConfig",
]

SERVICE = "generative"


def _between(low: float, high: float) -> Callable[[object], bool]:
    return lambda v: (isinstance(v, (int, float)) and not isinstance(v, bool)
                      and math.isfinite(v) and low <= v <= high)


def _one_of(*allowed: str) -> Callable[[object], bool]:
    return lambda v: isinstance(v, str) and v in allowed


def _stop(v: object) -> bool:
    return isinstance(v, str) or (isinstance(v, (list, tuple)) and 0 < len(v) <= 4
                                  and all(isinstance(x, str) for x in v))


def _thinking(v: object) -> bool:
    return isinstance(v, Mapping) and set(v) == {"type"} and _one_of(
        "enabled", "disabled")(v["type"])


#: The request options configuration may set, each with its check.  Nothing else can be set.
OPTIONS: Mapping[str, Callable[[object], bool]] = MappingProxyType({
    "frequency_penalty": _between(-2, 2),
    "presence_penalty": _between(-2, 2),
    "reasoning_effort": _one_of("minimal", "low", "medium", "high"),
    "seed": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "stop": _stop,
    "temperature": _between(0, 2),
    "thinking": _thinking,
    "top_p": _between(0, 1),
})
#: The fields the seam writes itself, after the options.
_OWN = ("model", "messages", "max_tokens", "response_format")


def _checked(options: Mapping[str, object]) -> None:
    refused = sorted(k for k in options if k not in OPTIONS)
    if refused:
        raise ValueError("request_options may not set " + ", ".join(map(str, refused)))
    for name, value in options.items():
        if not OPTIONS[name](value):
            raise ValueError(f"request_options {name} is not a value it may take")


def _frozen(value: object) -> object:
    if isinstance(value, Mapping):
        return MappingProxyType({k: _frozen(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_frozen(v) for v in value)
    return value


def _plain(value: object) -> object:
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_plain(v) for v in value]
    return value


def _positive(name: str, value: object, *, whole: bool = False) -> None:
    ok = (isinstance(value, int) if whole else isinstance(value, (int, float)))
    if not ok or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive {'whole ' if whole else ''}number")


@dataclass(frozen=True)
class GenerativeConfig:
    """Parsed where configuration enters; every limit is explicit."""
    endpoint: str
    model: str
    key_file: str
    allowed_hosts: tuple[str, ...]
    input_usd_per_mtok: float
    output_usd_per_mtok: float
    budget_usd_per_day: float
    max_output_tokens: int = 1024
    timeout_s: float = 60.0
    attempts: int = 2
    #: The variable holding the key in a ``NAME=value`` key file ("" — the file is the key).
    key_name: str = ""
    #: Request options (``OPTIONS`` only), from configuration; frozen once checked.
    request_options: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.model.strip() or not self.key_file.strip():
            raise ValueError("a generative model and key file are required")
        for name in ("input_usd_per_mtok", "output_usd_per_mtok", "budget_usd_per_day",
                     "timeout_s"):
            _positive(name, getattr(self, name))
        _positive("max_output_tokens", self.max_output_tokens, whole=True)
        _positive("attempts", self.attempts, whole=True)
        if self.attempts > MAX_ATTEMPTS:
            raise ValueError(f"attempts must be at most {MAX_ATTEMPTS}")
        if not isinstance(self.request_options, Mapping):
            raise ValueError("request_options must be a mapping")
        _checked(self.request_options)
        object.__setattr__(self, "request_options", _frozen(self.request_options))
        object.__setattr__(self, "allowed_hosts", tuple(self.allowed_hosts))
        endpoint(self.endpoint, self.allowed_hosts)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object]) -> GenerativeConfig:
        """From configuration, which must say how the model reasons or state its own output limit:
        reasoning spends the same limit as the answer, and one cut off is no answer."""
        known = {f for f in cls.__dataclass_fields__}
        unknown = set(raw) - known
        if unknown:
            raise ValueError("unknown generative settings: " + ", ".join(sorted(unknown)))
        values = dict(raw)
        values["allowed_hosts"] = tuple(values.get("allowed_hosts") or ())
        values["request_options"] = dict(values.get("request_options") or {})
        if (values["request_options"].get("thinking") is None
                and values.get("max_output_tokens") is None):
            raise ValueError("state request_options.thinking, or a max_output_tokens that covers"
                             " the model's reasoning")
        return cls(**values)


@dataclass(frozen=True)
class Completion:
    value: dict[str, object]
    #: The model the service says answered.
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    #: The build the service says it ran ("" when it names none): what it serves under one
    #: model name can change.
    build: str = ""


def _usage(body: object) -> Optional[tuple[int, int]]:
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict):
        return None
    i, o = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in (i, o)):
        return None
    return i, o


def _named(body: object, field_: str) -> str:
    """A name the reply carries, bounded; '' when it carries none."""
    value = body.get(field_) if isinstance(body, dict) else None
    return value.strip()[:200] if isinstance(value, str) else ""


def _answer(body: object, shape: Shape) -> tuple[str, object]:
    """``(outcome, the checked value or why there is none)`` for a 200 reply's body."""
    try:
        choice = body["choices"][0]
        message, finish = choice["message"], choice.get("finish_reason") or ""
    except (KeyError, IndexError, TypeError, AttributeError):
        return "malformed", "the reply has no answer"
    refusal = message.get("refusal") if isinstance(message, dict) else None
    if (isinstance(refusal, str) and refusal.strip()) or finish == "content_filter":
        return "refused", "the service declined to answer"
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        return "malformed", "the reply has no answer"
    if finish == "length":
        return "truncated", "the answer was cut off at the output limit"
    try:
        return "answered", shape.validate(json.loads(content))
    except (json.JSONDecodeError, Invalid) as exc:
        return "malformed", f"the answer does not have the shape asked for ({exc})"


class GenerativeClient:
    """The one generative client (decision B)."""

    def __init__(self, cfg: GenerativeConfig, ledger: Ledger, *,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.cfg, self.ledger, self._sleep = cfg, ledger, sleep
        self._ep = endpoint(cfg.endpoint, cfg.allowed_hosts)
        self._key = read_key(cfg.key_file, cfg.key_name)

    @property
    def model(self) -> str:
        return self.cfg.model

    def _cost(self, input_tokens: int, output_tokens: int) -> float:
        return (input_tokens * self.cfg.input_usd_per_mtok
                + output_tokens * self.cfg.output_usd_per_mtok) / 1_000_000

    def _body(self, system: str, user: str, shape: Shape) -> dict:
        """The request: the checked options, then the seam's own fields."""
        _checked(self.cfg.request_options)
        instructions = (system + "\n\nAnswer with one JSON object of exactly this form, and"
                        " nothing else:\n" + json.dumps(shape.example, ensure_ascii=False))
        own = {"model": self.cfg.model,
               "messages": [{"role": "system", "content": instructions},
                            {"role": "user", "content": user}],
               "max_tokens": self.cfg.max_output_tokens,
               "response_format": {"type": "json_object"}}
        body = {**{k: _plain(v) for k, v in self.cfg.request_options.items()}, **own}
        if set(body) - set(OPTIONS) - set(_OWN):
            raise ValueError("a request field outside the seam's options")
        return body

    def _admit(self, purpose: str) -> Callable[[int], Ticket]:
        out = self.cfg.max_output_tokens

        def admit(size: int) -> Ticket:
            return self.ledger.admit(SERVICE, self.cfg.model, purpose,
                                     Charge(1, size, out, self._cost(size, out)),
                                     Limits(usd=self.cfg.budget_usd_per_day))
        return admit

    def complete(self, purpose: str, system: str, user: str, shape: Shape) -> Completion:
        """One structured answer of *shape*, or ``OverBudget``, ``Unavailable`` or
        ``Refused``."""
        reply, ticket = post_json(self._ep, "/chat/completions", self._key,
                                  self._body(system, user, shape), timeout=self.cfg.timeout_s,
                                  attempts=self.cfg.attempts, admit=self._admit(purpose),
                                  settle=self.ledger.unanswered, sleep=self._sleep)
        return self._settled(ticket, reply, shape)

    def _settled(self, ticket: Ticket, reply: Attempt, shape: Shape) -> Completion:
        used = _usage(reply.body)
        actual = Charge(1, *used, self._cost(*used)) if used else None
        if reply.status != 200:
            outcome, value = "refused", f"the service refused the request (HTTP {reply.status})"
        elif reply.body is None:
            outcome, value = "malformed", reply.problem
        else:
            outcome, value = _answer(reply.body, shape)
        self.ledger.settle(ticket, outcome, reply.status, actual)
        if outcome != "answered":
            raise rejection(reply.status, str(value))
        charge = actual or ticket.worst
        return Completion(value, _named(reply.body, "model") or self.cfg.model,
                          charge.input_tokens, charge.output_tokens, charge.usd,
                          _named(reply.body, "system_fingerprint"))
