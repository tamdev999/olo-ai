"""olo/discovery/evidence.py — who decided a signal, and on what (Fable's U1–U7; I3).

**Two deciders (U1).**  A signal is dismissed only by a conclusive "no": Jev's, with a
probability strictly beyond the low threshold of the set in force (olo.discovery.thresholds),
or triage's explicit typed answer.  Triage answers in three values — work, no work, cannot
tell — and "cannot tell" opens work (U2, W4); a triage "no" carries its reason (I3).  Jev
concludes nothing while no set is in force, and never "no" while the set in force has no low
threshold (U3), or while Jev may not dismiss the signal (M7).  The promise question follows
the same rules (U7).  Each candidate's same-matter question is concluded the same way, and
recorded per candidate.  ``conclusive`` enforces this on every answer, whoever built it: a
conclusion that fails is no answer.

**No invented probability (U5).**  Triage is never asked for a confidence figure, and its
answer's shape names none, so none can be stored.  Triage's evidence is its typed answer, its
reason, and the model and prompt versions.

**Jev's probabilities are always kept (U6).**  Whenever Jev was asked, its answers are in the
record, triage's decision included; when it was unavailable or its answer refused, the record
says so.  A participant pass's probabilities are recorded here and enter no other request (M2).

**The record.**  ``decision_evidence`` holds, beside each decision in ``processed_signals``,
the decision itself — so a dismissal (``no_work``) is told from a signal that only informed
items (``informed``) — the decider of the work question, the threshold set in force ("none"
included) and every pass's evidence, with each conclusion and the threshold a Jev conclusion
passed.  A statement triage did not write, under A22's rule, is marked ``statement_by: rule``.
It is written in the decision's own transaction and is append-only.  ``decision_record`` is how it is
read: a reason written from what the owner has since purged is withheld from it, and the decision, its
decider and every typed answer and probability stay as they were (A31).

**A private gap stays private (A17).**  A party whose record has a gap answers the work question
in their own pass, having been told of it.  Everything that pass was told and said is in
``participant_evidence``, that party's own record.  ``decision_evidence`` holds of it only what it
would hold with no gap, and, when the pass did not conclude that nothing is needed, that some
participant pass did not (``common``).

**What answered (A16; product owner, 2026-12-20).**  Triage's evidence names the model, its prompt and the
build the provider reported.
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
    "common",
    "conclusive",
    "decision_record",
    "dumps",
    "urgency",
    "write",
    "write_participant",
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
    decision      TEXT NOT NULL,
    decider       TEXT NOT NULL,
    thresholds    TEXT NOT NULL,
    evidence      TEXT NOT NULL,
    PRIMARY KEY (source, canonical_id, seq)
)""",
    # A17: what a party's own pass was told of the gaps in their record and what it answered.
    """CREATE TABLE IF NOT EXISTS participant_evidence (
    source        TEXT NOT NULL,
    canonical_id  TEXT NOT NULL,
    seq           INTEGER NOT NULL,
    member        TEXT NOT NULL,
    evidence      TEXT NOT NULL,
    PRIMARY KEY (source, canonical_id, seq, member)
)""",
)
_APPEND_ONLY = ("decision_evidence", "participant_evidence")


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    for ddl in _DDL:
        conn.execute(ddl)
    for table in _APPEND_ONLY:
        for op in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table}"
                f" BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END")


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
    #: The build the provider reported for the model that answered ("" when it named none).
    build: str = ""

    def answer(self, name: str) -> object:
        return dict(self.answers).get(name)


@dataclass(frozen=True)
class Conclusion:
    """One question's outcome and who drew it; for Jev, the threshold it passed.  A
    same-matter conclusion names its candidate (*item*)."""
    question: str
    yes: bool
    by: str
    threshold: Optional[float] = None
    item: str = ""


@dataclass(frozen=True)
class PassEvidence:
    jev: JevEvidence
    triage: Optional[TriageEvidence]
    #: The threshold set in force when judged, or "none".
    thresholds: str
    conclusions: tuple[Conclusion, ...] = ()

    def conclusion(self, question: str, item: str = "") -> Optional[Conclusion]:
        return next((c for c in self.conclusions if c.question == question and c.item == item),
                    None)

    def same_matter(self) -> tuple[Conclusion, ...]:
        """The per-candidate same-matter conclusions."""
        return tuple(c for c in self.conclusions if c.question == "same")


def common(ev: Optional[PassEvidence], prompt: str) -> Optional[PassEvidence]:
    """A participant pass's evidence as the shared decision record may hold it: its same-matter
    part alone, under the *prompt* a pass told of no gap has (A17).  Triage appears only where it
    judged a candidate: a pass told of no gap asks triage nothing once Jev has settled them all,
    so a triage call made for the gap alone leaves no trace here."""
    if ev is None:
        return None
    named = ev.triage.answer("same_matter") if ev.triage else None
    judged = any(c.by == "triage" for c in ev.same_matter())
    said = None if named is None or not judged else dataclasses.replace(
        ev.triage, answers=(("same_matter", named),), reason="", prompt=prompt)
    return dataclasses.replace(ev, triage=said, conclusions=ev.same_matter())


class Inconclusive(ValueError):
    """An answer that is not a conclusion a decider may draw."""


def _jev(conn: sqlite3.Connection, question: str, yes: bool, ev: PassEvidence,
         may_say_no: bool, item: str) -> None:
    from olo.discovery.questions import same_name
    name = same_name(item) if question == "same" else question
    p = ev.jev.value(name) if ev.jev.status == ANSWERED else None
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
    c = ev.conclusion(question, item)
    if c is None or c.by != "jev" or c.yes != yes or c.threshold != (high if yes else low):
        raise Inconclusive("the record does not name the threshold Jev passed")


def _triage_same(yes: bool, ev: Optional[PassEvidence], item: str) -> None:
    named = ev.triage.answer("same_matter") if ev is not None and ev.triage else None
    if not isinstance(named, (tuple, list, frozenset)) or (item in named) != yes:
        raise Inconclusive("the record contradicts triage's same-matter answer")


def conclusive(conn: sqlite3.Connection, question: str, yes: bool, by: str,
               ev: Optional[PassEvidence], may_say_no: bool = True, item: str = "") -> None:
    """U1–U3, U7: raise ``Inconclusive`` unless *by* may conclude *yes* on *question* (for
    ``same``, on candidate *item*)."""
    if ev is not None and ev.thresholds != version_in_force(conn, ev.jev.model):
        raise Inconclusive("the record names a threshold set that is not in force")
    if by == "jev":
        if ev is None:
            raise Inconclusive("a Jev answer without a probability")
        _jev(conn, question, yes, ev, may_say_no, item)
        return
    if by != "triage":
        raise Inconclusive("unknown decider")
    if question == "same":
        _triage_same(yes, ev, item)
        return
    said = ev.triage.answer(question) if ev is not None and ev.triage is not None else None
    yes_value, no_value, unsure = TRIAGE_VALUES[question]
    if not yes and said != no_value:
        raise Inconclusive("a dismissal without triage's explicit answer")
    if not yes and not ev.triage.reason.strip():
        raise Inconclusive("a triage dismissal without its reason")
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


def write(conn: sqlite3.Connection, source: str, canonical: str, seq: int, decision: str,
          decider: str, thresholds: str, evidence: str) -> None:
    """Inside the decision's transaction; *evidence* as ``dumps`` gives it."""
    conn.execute(
        "INSERT INTO decision_evidence (source, canonical_id, seq, decision, decider,"
        " thresholds, evidence) VALUES (?,?,?,?,?,?,?)",
        (source, canonical, seq, decision, decider, thresholds, evidence))


def write_participant(conn: sqlite3.Connection, source: str, canonical: str, seq: int,
                      member: str, evidence: str) -> None:
    """Inside the decision's transaction: one party's own record (A17)."""
    conn.execute(
        "INSERT INTO participant_evidence (source, canonical_id, seq, member, evidence)"
        " VALUES (?,?,?,?,?)", (source, canonical, seq, member, evidence))


# ── Reading ──────────────────────────────────────────────────────────────────

def _with_reason(said: object, reason: str) -> object:
    """A pass's evidence with *reason* for what triage gave."""
    if isinstance(said, dict) and isinstance(said.get("triage"), dict) and said["triage"]["reason"]:
        return {**said, "triage": {**said["triage"], "reason": reason}}
    return said


def urgency(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[float]:
    """How urgent the signal's latest decision found it, 0 to 1: Jev's score where Jev answered,
    else triage's level (olo.discovery.deciders); None where no one was asked."""
    from olo.discovery.triage import URGENCY
    row = conn.execute("SELECT evidence FROM decision_evidence WHERE source=? AND canonical_id=?"
                       " ORDER BY seq DESC LIMIT 1", (source, canonical)).fetchone()
    said = ((json.loads(row[0]).get("shared") or {}) if row else {}).get("evidence") or {}
    if said.get("jev", {}).get("status") == ANSWERED:
        return dict(said["jev"]["values"]).get("urgency")
    level = dict((said.get("triage") or {}).get("answers") or ()).get("urgency")
    return URGENCY.get(level)


def decision_record(conn: sqlite3.Connection, source: str, canonical: str, seq: int) -> dict:
    """One decision as a reader may see it.  KeyError: there is none."""
    from olo.discovery.wording import FIXED
    from olo.purges import DECISION, WITHHELD, Text, withheld
    row = conn.execute(
        "SELECT p.decision, p.reason, e.decider, e.thresholds, e.evidence FROM processed_signals p"
        " JOIN decision_evidence e ON e.source=p.source AND e.canonical_id=p.canonical_id AND"
        " e.seq=p.seq WHERE p.source=? AND p.canonical_id=? AND p.seq=?",
        (source, canonical, seq)).fetchone()
    if row is None:
        raise KeyError((source, canonical, seq))

    def refused(view: str) -> bool:
        return withheld(conn, (Text(DECISION, (source, canonical, seq, view)),))
    decision, reason, decider, thresholds, stored = row
    said = json.loads(stored)
    told = {member: json.loads(e) for member, e in conn.execute(
        "SELECT member, evidence FROM participant_evidence WHERE source=? AND canonical_id=? AND"
        " seq=?", (source, canonical, seq))}
    if refused("shared"):
        reason = reason if reason in FIXED else WITHHELD
        if said["shared"]:
            said["shared"]["evidence"] = _with_reason(said["shared"]["evidence"], WITHHELD)
    if refused("selection"):
        said["selections"] = [s and {**s, "reason": WITHHELD} for s in said["selections"]]
    for member in {*said["participants"], *told}:
        if refused(member):
            if member in told:
                told[member]["evidence"] = _with_reason(told[member]["evidence"], WITHHELD)
            if member in said["participants"]:
                said["participants"][member] = _with_reason(said["participants"][member], WITHHELD)
    return {"decision": decision, "reason": reason, "decider": decider, "thresholds": thresholds,
            "evidence": said, "participants": told}
