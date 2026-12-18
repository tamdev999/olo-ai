"""olo/discovery/evidence.py — who decided a signal, and on what (Fable's U1–U7; I3).

**Two deciders (U1).**  A signal is dismissed only by a conclusive "no": Jev's, with a
probability strictly beyond the low threshold of the set in force (olo.discovery.thresholds),
or triage's explicit typed answer.  Triage answers in three values — work, no work, cannot
tell — and "cannot tell" opens work (U2, W4).  Jev concludes nothing while no set is in force,
and never "no" while the set in force has no low threshold (U3), or while Jev may not dismiss
the signal (M7).  The promise question follows the same rules (U7).  ``conclusive`` enforces
this on every answer, whoever built it: a conclusion that fails is no answer.

**No invented probability (U5).**  Triage is never asked for a confidence figure, and its
answer's shape names none, so none can be stored.  Triage's evidence is its typed answer, its
reason, and the model and prompt versions.

**Jev's probabilities are always kept (U6).**  Whenever Jev was asked, its answers are in the
record, triage's decision included; when it was unavailable or its answer refused, the record
says so.  A participant pass's probabilities are recorded here and enter no other request (M2).

**The record.**  ``decision_evidence`` holds, beside each decision in ``processed_signals``,
the decider of the work question, the threshold set in force ("none" included) and every
pass's evidence.  It is written in the decision's own transaction and is append-only.
"""
from __future__ import annotations

import dataclasses
import json
import sqlite3
from dataclasses import dataclass
from typing import Optional

from olo.discovery.thresholds import QUESTIONS, band, in_force, version_in_force

__all__ = [
    "ANSWERED",
    "NOT_ASKED",
    "REFUSED",
    "UNAVAILABLE",
    "Conclusion",
    "Inconclusive",
    "JevEvidence",
    "PassEvidence",
    "TriageEvidence",
    "adopt",
    "conclusive",
    "dumps",
    "write",
]

ANSWERED, NOT_ASKED, UNAVAILABLE, REFUSED = "answered", "not_asked", "unavailable", "refused"
#: Each question's yes, no and cannot-tell values in triage's typed answer.
TRIAGE_VALUES = {"work": ("work", "no_work", "cannot_tell"),
                 "promise": ("promise", "no_promise", "cannot_tell")}

_DDL = (
    """CREATE TABLE IF NOT EXISTS decision_evidence (
    source        TEXT NOT NULL,
    canonical_id  TEXT NOT NULL,
    seq           INTEGER NOT NULL,
    decider       TEXT NOT NULL,
    thresholds    TEXT NOT NULL,
    evidence      TEXT NOT NULL,
    PRIMARY KEY (source, canonical_id, seq)
)""",
)


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    for ddl in _DDL:
        conn.execute(ddl)
    for op in ("UPDATE", "DELETE"):
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS decision_evidence_no_{op.lower()} BEFORE {op} ON"
            f" decision_evidence BEGIN SELECT RAISE(ABORT, 'decision_evidence is append-only');"
            f" END")


@dataclass(frozen=True)
class JevEvidence:
    """What Jev was asked and said: ``answered``, ``not_asked``, ``unavailable`` or
    ``refused`` (an answer that was not one: no probability, the wrong model)."""
    status: str
    #: The version that answered, or the configured one ("" when Jev is not configured).
    model: str = ""
    #: The question set's version.
    questions: str = ""
    #: Question name → Jev's own value, unaltered.
    values: tuple[tuple[str, float], ...] = ()

    def value(self, name: str) -> Optional[float]:
        return dict(self.values).get(name)


@dataclass(frozen=True)
class TriageEvidence:
    #: The typed fields triage was asked, as it answered them (never a confidence figure).
    answers: tuple[tuple[str, object], ...]
    reason: str
    model: str
    prompt: str

    def answer(self, name: str) -> object:
        return dict(self.answers).get(name)


@dataclass(frozen=True)
class Conclusion:
    """One question's outcome and who drew it; for Jev, the threshold it passed."""
    question: str
    yes: bool
    by: str
    threshold: Optional[float] = None


@dataclass(frozen=True)
class PassEvidence:
    jev: JevEvidence
    triage: Optional[TriageEvidence]
    #: The threshold set in force when judged, or "none".
    thresholds: str
    conclusions: tuple[Conclusion, ...] = ()

    def conclusion(self, question: str) -> Optional[Conclusion]:
        return next((c for c in self.conclusions if c.question == question), None)


class Inconclusive(ValueError):
    """An answer that is not a conclusion a decider may draw."""


def _jev(conn: sqlite3.Connection, question: str, yes: bool, ev: PassEvidence,
         may_say_no: bool) -> None:
    p = ev.jev.value(question) if ev.jev.status == ANSWERED else None
    if p is None:
        raise Inconclusive("a Jev answer without a probability")
    s = in_force(conn, ev.jev.model)
    if s is None:
        raise Inconclusive("no threshold set is in force for this Jev version")
    high, low = (getattr(s, f) for f in QUESTIONS[question])
    if not yes and not may_say_no:
        raise Inconclusive("Jev may not dismiss this signal")
    if band(p, high, low) != ("high" if yes else "low"):
        raise Inconclusive("Jev's probability is not beyond the threshold in force")
    c = ev.conclusion(question)
    if c is None or c.by != "jev" or c.yes != yes or c.threshold != (high if yes else low):
        raise Inconclusive("the record does not name the threshold Jev passed")


def conclusive(conn: sqlite3.Connection, question: str, yes: bool, by: str,
               ev: Optional[PassEvidence], may_say_no: bool = True) -> None:
    """U1–U3, U7: raise ``Inconclusive`` unless *by* may conclude *yes* on *question*."""
    if ev is not None and ev.thresholds != version_in_force(conn, ev.jev.model):
        raise Inconclusive("the record names a threshold set that is not in force")
    if by == "jev":
        if ev is None:
            raise Inconclusive("a Jev answer without a probability")
        _jev(conn, question, yes, ev, may_say_no)
        return
    if by != "triage":
        raise Inconclusive("unknown decider")
    said = ev.triage.answer(question) if ev is not None and ev.triage is not None else None
    yes_value, no_value, unsure = TRIAGE_VALUES[question]
    if not yes and said != no_value:
        raise Inconclusive("a dismissal without triage's explicit answer")
    if yes and said is not None and said not in (yes_value, unsure):
        raise Inconclusive("the record contradicts the answer")


def as_json(value: object) -> object:
    """``json.dumps`` default for evidence: dataclasses as objects, sets as sorted lists."""
    if dataclasses.is_dataclass(value):
        return dataclasses.asdict(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f"not evidence: {type(value).__name__}")


def dumps(evidence: dict) -> str:
    return json.dumps(evidence, sort_keys=True, default=as_json)


def write(conn: sqlite3.Connection, source: str, canonical: str, seq: int, decider: str,
          thresholds: str, evidence: str) -> None:
    """Inside the decision's transaction; *evidence* as ``dumps`` gives it."""
    conn.execute(
        "INSERT INTO decision_evidence (source, canonical_id, seq, decider, thresholds,"
        " evidence) VALUES (?,?,?,?,?,?)",
        (source, canonical, seq, decider, thresholds, evidence))
