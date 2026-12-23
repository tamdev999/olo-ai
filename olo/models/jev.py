"""olo/models/jev.py — the Jev client (specification §6, Jev; X2 introduce: pinned, endpoint
allowlist, key file, call and token budgets).

Jev evaluates typed questions against a supplied state and answers with probabilities; it
does not write.  One request carries one state and several questions, each evaluated in
isolation on that state (documented, and verified in X0.5).  Question names are not shown to
the model.

* **Pinned.** The configured model must be a named version (``jev-<major>.<minor>.<patch>``),
  never an alias, and every answer must say it came from that version.  An answer from any
  other model is refused.
* **Allowlist and key.** As for every model endpoint (olo.models.transport).
* **Budgets.** Calls and billable input tokens per UTC day.  Every attempt, retries included,
  is admitted before it is sent as one call and its bytes as an upper bound on its tokens,
  and is not sent when either would pass the day's budget.  Each attempt is settled in the
  ledger by how it ended (olo.models.usage), at the reported usage or, when none is reported
  or the outcome is uncertain, at that worst case.  Jev's output tokens are documented as
  free; they are recorded, not priced.  At most ``MAX_ATTEMPTS`` attempts, as for every model.
* **Answers are checked.** Every question asked must be answered, with its own type and a
  probability in range, by the pinned version.  Anything else refuses the whole answer
  (``malformed`` in the ledger): no partial answer is used.
"""
from __future__ import annotations

import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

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
    "JevAnswer",
    "JevClient",
    "JevConfig",
    "Noul",
    "Question",
    "Score",
    "pinned",
]

SERVICE = "jev"


def pinned(model: str) -> bool:
    """A named Jev version such as ``jev-1.14.0``: never an alias."""
    head, _, version = model.partition("-")
    parts = version.split(".")
    return head == "jev" and len(parts) == 3 and all(p.isdigit() for p in parts)


def _whole(name: str, value: object) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{name} must be a positive whole number")


@dataclass(frozen=True)
class JevConfig:
    model: str
    key_file: str
    calls_per_day: int
    input_tokens_per_day: int
    #: Price of billable input tokens, for the ledger (output is documented as free).
    input_usd_per_mtok: float
    endpoint: str = "https://api.typesafe.ai"
    allowed_hosts: tuple[str, ...] = ("api.typesafe.ai", "api.us.typesafe.ai")
    key_name: str = ""
    timeout_s: float = 10.0
    attempts: int = 3

    def __post_init__(self) -> None:
        if not pinned(self.model):
            raise ValueError("the Jev model must be a named version such as jev-1.14.0, never"
                             " an alias")
        if not self.key_file.strip():
            raise ValueError("a Jev key file is required")
        _whole("calls_per_day", self.calls_per_day)
        _whole("input_tokens_per_day", self.input_tokens_per_day)
        _whole("attempts", self.attempts)
        if self.attempts > MAX_ATTEMPTS:
            raise ValueError(f"attempts must be at most {MAX_ATTEMPTS}")
        object.__setattr__(self, "allowed_hosts", tuple(self.allowed_hosts))
        for name in ("input_usd_per_mtok", "timeout_s"):
            value = getattr(self, name)
            if (not isinstance(value, (int, float)) or isinstance(value, bool)
                    or not math.isfinite(value) or value <= 0):
                raise ValueError(f"{name} must be a positive number")
        endpoint(self.endpoint, self.allowed_hosts)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object]) -> JevConfig:
        unknown = set(raw) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError("unknown Jev settings: " + ", ".join(sorted(unknown)))
        values = dict(raw)
        hosts = values.get("allowed_hosts")
        if hosts is not None:
            values["allowed_hosts"] = tuple(hosts)
        return cls(**values)


@dataclass(frozen=True)
class Noul:
    """A 0–1 truth value."""
    instructions: str


@dataclass(frozen=True)
class Score:
    """A position on ordered levels; answered as the expected level, scaled to 0–1."""
    instructions: str
    levels: tuple[str, ...]

    def __post_init__(self) -> None:
        if not 2 <= len(self.levels) <= 10:
            raise ValueError("a score has 2 to 10 levels")


Question = Noul | Score


@dataclass(frozen=True)
class JevAnswer:
    #: The version that answered (always the pinned one).
    model: str
    #: Question name → probability (Noul) or scaled expected level (Score), each 0–1.
    values: dict[str, float]


def _wire(q: Question) -> dict:
    if isinstance(q, Noul):
        return {"type": "noul", "instructions": q.instructions}
    return {"type": "score", "instructions": q.instructions, "criteria": list(q.levels)}


def _unit(value: object, top: float = 1.0) -> float:
    if (not isinstance(value, (int, float)) or isinstance(value, bool)
            or not math.isfinite(value) or not 0.0 <= value <= top):
        raise Refused("Jev answered without a probability in range")
    return float(value)


def _answers(body: dict, questions: Mapping[str, Question]) -> dict[str, float]:
    answers = body.get("answers")
    if not isinstance(answers, dict):
        raise Refused("Jev's reply has no answers")
    out: dict[str, float] = {}
    for name, q in questions.items():
        a = answers.get(name)
        if not isinstance(a, dict):
            raise Refused("Jev left a question unanswered")
        if isinstance(q, Noul):
            if a.get("type") != "noul":
                raise Refused("Jev answered a question with the wrong type")
            out[name] = _unit(a.get("noul"))
        else:
            if a.get("type") != "score":
                raise Refused("Jev answered a question with the wrong type")
            top = len(q.levels) - 1
            out[name] = _unit(a.get("score"), top) / top
    return out


class JevClient:
    def __init__(self, cfg: JevConfig, ledger: Ledger, *,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.cfg, self.ledger, self._sleep = cfg, ledger, sleep
        self._ep = endpoint(cfg.endpoint, cfg.allowed_hosts)
        self._key = read_key(cfg.key_file, cfg.key_name)

    @property
    def model(self) -> str:
        return self.cfg.model

    def _admit(self, purpose: str) -> Callable[[int], Ticket]:
        price = self.cfg.input_usd_per_mtok

        def admit(size: int) -> Ticket:
            return self.ledger.admit(SERVICE, self.cfg.model, purpose,
                                     Charge(1, size, 0, size * price / 1_000_000),
                                     Limits(calls=self.cfg.calls_per_day,
                                            input_tokens=self.cfg.input_tokens_per_day))
        return admit

    def ask(self, purpose: str, state: object, questions: Mapping[str, Question]) -> JevAnswer:
        """Every question answered on *state*, or ``OverBudget``, ``Unavailable`` or
        ``Refused``."""
        if not questions:
            raise ValueError("ask at least one question")
        body = {"model": self.cfg.model, "state": state,
                "questions": {name: _wire(q) for name, q in questions.items()}}
        reply, ticket = post_json(self._ep, "/v1/systemone", self._key, body,
                                  timeout=self.cfg.timeout_s, attempts=self.cfg.attempts,
                                  admit=self._admit(purpose), settle=self.ledger.unanswered,
                                  sleep=self._sleep)
        return self._settled(ticket, reply, questions)

    def _settled(self, ticket: Ticket, reply: Attempt, questions: Mapping[str, Question]
                 ) -> JevAnswer:
        body = reply.body if isinstance(reply.body, dict) else None
        usage = body.get("usage") if body is not None else None
        i = usage.get("input_tokens") if isinstance(usage, dict) else None
        o = usage.get("output_tokens") if isinstance(usage, dict) else None
        counted = all(isinstance(v, int) and not isinstance(v, bool) and v >= 0
                      for v in (i, o))
        actual = Charge(1, i, o, i * self.cfg.input_usd_per_mtok / 1_000_000) if counted \
            else None
        values: dict[str, float] = {}
        if reply.status != 200:
            outcome, why = "refused", f"Jev refused the request (HTTP {reply.status})"
        elif body is None:
            outcome, why = "malformed", reply.problem or "Jev's reply is not an answer"
        elif body.get("model") != self.cfg.model:
            outcome, why = "malformed", "Jev answered from a model other than the pinned version"
        else:
            try:
                values = _answers(body, questions)
                outcome, why = "answered", ""
            except Refused as exc:
                outcome, why = "malformed", str(exc)
        self.ledger.settle(ticket, outcome, reply.status, actual)
        if outcome != "answered":
            raise rejection(reply.status, why)
        return JevAnswer(self.cfg.model, values)
