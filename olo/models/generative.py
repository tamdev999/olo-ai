"""olo/models/generative.py — the model-access seam for worker-side generative calls (decision B,
closing A1; specification §4 and I11).

Every generative call the worker makes goes through ``GenerativeClient.complete``: one
structured request, one typed answer.  Nothing here or in its callers names a provider: the
endpoint, model, key file, prices and any provider-specific request fields come from
configuration (``GenerativeConfig``), so a change of provider changes configuration only.

* **Wire format.** A chat-completions request (``POST <endpoint>/chat/completions``) with a
  system and a user message, ``max_tokens`` and a JSON-object response format.  The answer is
  the first choice's message content, parsed as JSON and checked against the caller's shape
  (olo.models.shapes); fields the shape does not name are dropped.
* **Limits.** ``max_output_tokens`` is sent with every request; an answer cut off at that
  limit, empty, not JSON or not of the shape is no answer (``Refused``), never repaired.
* **Spending.** Before sending, the call's worst case (bytes sent as input tokens, the output
  limit as output tokens, at the configured prices) must fit in what is left of the day's
  budget, or nothing is sent (``OverBudget``).  Afterwards the reported usage, or the worst
  case when none is reported, is written to the usage ledger (olo.models.usage).
* **Failures.** Timeouts and temporary statuses are retried by the transport; what remains is
  ``Unavailable`` (try later) or ``Refused`` (this request will not succeed).  The caller
  decides what no answer means; for discovery it is "undecided, retried" (S2).
"""
from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Optional

from olo.models.shapes import Invalid, Shape
from olo.models.transport import Refused, Unavailable, endpoint, post_json, read_key
from olo.models.usage import Ledger, OverBudget

__all__ = [
    "Completion",
    "GenerativeClient",
    "GenerativeConfig",
]

SERVICE = "generative"
#: Request fields configuration may not override.
_RESERVED = frozenset({"model", "messages", "max_tokens", "response_format", "stream", "n"})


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
    #: Provider-specific request fields, from configuration only.
    request_options: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.model.strip() or not self.key_file.strip():
            raise ValueError("a generative model and key file are required")
        for name in ("input_usd_per_mtok", "output_usd_per_mtok", "budget_usd_per_day",
                     "timeout_s"):
            _positive(name, getattr(self, name))
        _positive("max_output_tokens", self.max_output_tokens, whole=True)
        _positive("attempts", self.attempts, whole=True)
        if self.attempts > 5:
            raise ValueError("attempts must be at most 5")
        if _RESERVED & set(self.request_options):
            raise ValueError("request_options may not set " + ", ".join(
                sorted(_RESERVED & set(self.request_options))))
        endpoint(self.endpoint, self.allowed_hosts)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object]) -> GenerativeConfig:
        known = {f for f in cls.__dataclass_fields__}
        unknown = set(raw) - known
        if unknown:
            raise ValueError("unknown generative settings: " + ", ".join(sorted(unknown)))
        values = dict(raw)
        values["allowed_hosts"] = tuple(values.get("allowed_hosts") or ())
        values["request_options"] = dict(values.get("request_options") or {})
        return cls(**values)


@dataclass(frozen=True)
class Completion:
    value: dict[str, object]
    #: The model the service says answered.
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float


def _usage(body: object) -> Optional[tuple[int, int]]:
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict):
        return None
    i, o = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in (i, o)):
        return None
    return i, o


def _content(body: object) -> tuple[str, str]:
    """``(content, finish_reason)`` of the first choice."""
    try:
        choice = body["choices"][0]
        content, finish = choice["message"]["content"], choice.get("finish_reason") or ""
    except (KeyError, IndexError, TypeError):
        raise Refused("the reply has no answer") from None
    if not isinstance(content, str):
        raise Refused("the reply has no answer")
    return content, str(finish)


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

    def _record(self, purpose: str, outcome: str, i: int, o: int, estimated: bool) -> float:
        cost = self._cost(i, o)
        self.ledger.record(SERVICE, self.cfg.model, purpose, outcome, i, o, cost, estimated)
        return cost

    def complete(self, purpose: str, system: str, user: str, shape: Shape) -> Completion:
        """One structured answer of *shape*, or ``OverBudget``, ``Unavailable`` or
        ``Refused``."""
        instructions = (system + "\n\nAnswer with one JSON object of exactly this form, and"
                        " nothing else:\n" + json.dumps(shape.example, ensure_ascii=False))
        body = {**self.cfg.request_options, "model": self.cfg.model,
                "messages": [{"role": "system", "content": instructions},
                             {"role": "user", "content": user}],
                "max_tokens": self.cfg.max_output_tokens,
                "response_format": {"type": "json_object"}}
        size = len(json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        worst = self._cost(size, self.cfg.max_output_tokens)
        if self.ledger.spent(SERVICE).usd + worst > self.cfg.budget_usd_per_day:
            raise OverBudget("the day's generative budget does not cover this call")
        try:
            reply = post_json(self._ep, "/chat/completions", self._key, body,
                              timeout=self.cfg.timeout_s, attempts=self.cfg.attempts,
                              sleep=self._sleep)
        except Unavailable as exc:
            self._record(purpose, "unavailable", exc.reached * exc.sent, 0, True)
            raise
        if reply.reached > 1:
            self._record(purpose, "retried", (reply.reached - 1) * reply.sent, 0, True)
        used = _usage(reply.body)
        if reply.status != 200:
            self._record(purpose, f"http_{reply.status}", reply.sent, 0, True)
            raise Refused(f"the generative service refused the request (HTTP {reply.status})")
        i, o = used if used else (reply.sent, self.cfg.max_output_tokens)
        cost = self._record(purpose, "answered", i, o, used is None)
        content, finish = _content(reply.body)
        if finish == "length":
            raise Refused("the answer was cut off at the output limit")
        try:
            value = shape.validate(json.loads(content))
        except (json.JSONDecodeError, Invalid) as exc:
            raise Refused(f"the answer does not have the shape asked for ({exc})") from None
        named = reply.body.get("model") if isinstance(reply.body, dict) else None
        return Completion(value, named if isinstance(named, str) and named else self.cfg.model,
                          i, o, cost)
