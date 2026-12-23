"""olo/discovery/effects.py — a decision's effect on work, written atomically (Fable's W2–W7,
M4, M5; specification §6, Processed once and Work items).

One transaction writes the decision (olo.canonical.record_decision), any new item, every
attachment, version increase, superseded proposal, merge and safe stop, and the record of the
audience judged and of each candidate item's version (``work_decisions``).  Before anything is
written the judgement is checked against the database as it is now: if the signal's basis or
the gathering's scope (olo.discovery.candidates: its audience, the candidate set and each
candidate's version, and what each view was shown) changed while it was judged, nothing is
written and the signal is judged again (W5).  A crash, or any refusal (a second opening, a second
answering item, a merge of unequal audiences), leaves the whole effect or none of it.

The item already answering the signal is checked too (M1, T5): it must still answer it, at the
version it was judged at.  The answering item's audience is restated first, so that matching
in the same decision (K3, T1) merges it as identified; each merge is written between the
pair's current survivors, so a chain of merges that ends where one already did is written
once.

The decision's evidence (olo.discovery.evidence) is written in the same transaction.  If the
threshold set in force for the Jev version judged with changed while it was judged, the record
would name a set no longer in force: nothing is written and the signal is judged again.

What each pass was shown is recorded beside what it wrote (A29, A34; olo.purges.derived), from the
gathering made in this transaction: the same one, or nothing is written.  So a purge recorded while
a signal is judged either changes what was shown, and voids the judgement, or withholds none of it.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Optional

from olo.canonical import Basis
from olo.discovery.audience import Kind
from olo.discovery.candidates import GatherConfig, Gathering, gather
from olo.discovery.items import (
    ANSWERS,
    INFORMS,
    answering_item,
    attach,
    current,
    merge,
    open_item,
    restate_audience,
    stop,
    survivor,
)
from olo.purges import DECISION, ITEM, Text, record

__all__ = [
    "Effect",
    "NewItem",
    "Restatement",
    "apply",
]


@dataclass(frozen=True)
class NewItem:
    kind: Kind
    members: frozenset[str]
    statement: str
    reason: str


@dataclass(frozen=True)
class Restatement:
    """M5/K3: the answering item's audience as settlement or an upgrade changed it."""
    item_id: str
    kind: Kind
    added: frozenset[str]
    identified: dict


@dataclass(frozen=True)
class Effect:
    source: str
    canonical: str
    basis: Basis
    #: Every candidate (item, version) the judgement was made against (W5).
    candidates: frozenset[tuple[str, int]]
    #: The audience judged: its kind and members (M5: what a later change is measured from).
    kind: Kind
    members: frozenset[str]
    #: Everything the judgement's requests were restricted to (``Gathering.scope``).
    scope: tuple
    decision: str
    reason: str = ""
    merges: tuple[tuple[str, str], ...] = ()
    restate: Optional[Restatement] = None
    opens: Optional[NewItem] = None
    answers: Optional[str] = None
    reopen: bool = False
    informs: tuple[str, ...] = ()
    stops: tuple[str, ...] = ()
    #: The item answering the signal when judged, and its version then (None: none did).
    prior: Optional[tuple[str, int]] = None
    #: Who decided whether there is work (``jev``, ``triage``, or ``rule`` when no one was
    #: asked), the threshold set in force when judged ("" when not stated), the Jev version
    #: judged with, and the evidence as olo.discovery.evidence.dumps gives it.
    decider: str = "rule"
    thresholds: str = ""
    jev_model: str = ""
    evidence: str = "{}"
    #: Each party told of a gap → their own record of that pass (A17).
    participants: tuple[tuple[str, str], ...] = ()
    #: The items (and versions) selection was asked about.
    selected: frozenset[tuple[str, int]] = frozenset()
    #: The signal preceded its source's boundary when judged (A2, A3).
    historical: bool = False


def _still(conn: sqlite3.Connection, e: Effect, now: str,
           cfg: GatherConfig) -> Optional[Gathering]:
    """W5, M1: what the judgement was made on, gathered again, when it still holds — the same
    answering item (or none) at the same version, and the same scope: audience, candidates at
    the same versions, and what each view was shown."""
    from olo.boundary import historical
    if historical(conn, e.source, e.canonical) != e.historical:
        return None                                    # the boundary moved while it was judged
    holder = e.prior[0] if e.prior else None
    if answering_item(conn, e.source, e.canonical) != holder:
        return None
    if e.prior and current(conn, holder).version != e.prior[1]:
        return None
    if e.thresholds:
        from olo.discovery.thresholds import version_in_force
        if version_in_force(conn, e.jev_model) != e.thresholds:
            return None
    g = gather(conn, e.source, e.canonical, now, cfg, holder)
    return g if g is not None and g.scope == e.scope else None


def _provenance(conn: sqlite3.Connection, e: Effect, g: Gathering, seq: int,
                answered: Optional[str]) -> None:
    """What each pass that wrote a reason, and the shared one's statement, was shown.  Selection
    writes one of its own, on candidates chosen after the passes answered."""
    if e.decider == "rule":
        return                                         # no one was asked, so nothing was written
    for view in ("shared", *sorted(g.private)):
        record(conn, Text(DECISION, (e.source, e.canonical, seq, view)), g.shown_to(conn, view))
    if e.selected:
        record(conn, Text(DECISION, (e.source, e.canonical, seq, "selection")),
               g.shown_to(conn, "selection", e.selected))
    if e.opens is not None:
        record(conn, Text(ITEM, (answered, 1)), g.shown_to(conn, "shared"))


def _write(conn: sqlite3.Connection, e: Effect, now: str) -> Optional[str]:
    from olo.discovery.candidates import items_linked
    if e.restate is not None:
        restate_audience(conn, e.restate.item_id, e.restate.kind, e.restate.added,
                         e.restate.identified, now)
    for a, b in e.merges:
        a, b = survivor(conn, a), survivor(conn, b)
        if a != b:
            merge(conn, a, b, items_linked(conn, a, b), now)
    answered = survivor(conn, e.answers) if e.answers is not None else None
    if e.opens is not None:
        answered = open_item(conn, e.source, e.canonical, e.opens.kind, e.opens.members,
                             e.opens.statement, e.opens.reason, now)
    elif answered is not None:
        attach(conn, answered, e.source, e.canonical, ANSWERS, now, reopen=e.reopen)
    for item_id in sorted({survivor(conn, i) for i in e.informs} - {answered}):
        attach(conn, item_id, e.source, e.canonical, INFORMS, now)
    for item_id in e.stops:
        stop(conn, item_id, e.source, e.canonical, now, related_item=answered)
    return answered


def _place(conn: sqlite3.Connection, e: Effect, seq: int, answered: Optional[str]) -> None:
    """What the decision was judged against, and what had been recorded once it was written (A47):
    the last record stored, and the answering item at the version it left."""
    conn.execute(
        "INSERT INTO work_decisions (source, canonical_id, seq, audience_kind, audience, candidates,"
        " signals_through, item_id, item_version) VALUES (?,?,?,?,?,?,(SELECT COALESCE(MAX(id), 0)"
        " FROM signals),?,?)",
        (e.source, e.canonical, seq, e.kind.value, json.dumps(sorted(e.members)),
         json.dumps(sorted([list(c) for c in e.candidates])), answered,
         current(conn, answered).version if answered else None))


def apply(conn: sqlite3.Connection, e: Effect, now: str,
          cfg: GatherConfig = GatherConfig()) -> tuple[bool, Optional[str]]:
    """Write *e* in its own transaction.  ``(False, None)``: nothing written — the basis or
    the candidates moved on; judge again.  ``(True, item)``: written; *item* answers the
    signal (None when none does).  Any other failure rolls everything back and is raised."""
    from olo.canonical import record_decision
    conn.execute("BEGIN IMMEDIATE")
    try:
        gathered = _still(conn, e, now, cfg)
        if gathered is None or not record_decision(
                conn, e.source, e.canonical, e.decision, e.basis, now, e.reason):
            conn.execute("ROLLBACK")
            return False, None
        (seq,) = conn.execute("SELECT MAX(seq) FROM processed_signals WHERE source=? AND"
                              " canonical_id=?", (e.source, e.canonical)).fetchone()
        from olo.discovery.evidence import write as write_evidence
        from olo.discovery.evidence import write_participant
        write_evidence(conn, e.source, e.canonical, seq, e.decision, e.decider,
                       e.thresholds, e.evidence)
        for member, evidence in e.participants:
            write_participant(conn, e.source, e.canonical, seq, member, evidence)
        answered = _write(conn, e, now)
        _place(conn, e, seq, answered)
        _provenance(conn, e, gathered, seq, answered)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return True, answered
