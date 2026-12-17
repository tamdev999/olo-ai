"""olo/discovery/effects.py — a decision's effect on work, written atomically (Fable's W2–W7,
M4, M5; specification §6, Processed once and Work items).

One transaction writes the decision (olo.canonical.record_decision), any new item, every
attachment, version increase, superseded proposal, merge and safe stop, and the record of the
audience judged and of each candidate item's version (``work_decisions``).  Before anything is
written the judgement is checked against the database as it is now: if the signal's basis,
the candidate set or any candidate's version changed while it was judged, nothing is written
and the signal is judged again (W5).  A crash, or any refusal (a second opening, a second
answering item, a merge of unequal audiences), leaves the whole effect or none of it.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Optional

from olo.canonical import Basis
from olo.discovery.audience import Kind
from olo.discovery.candidates import GatherConfig, snapshot
from olo.discovery.items import (
    ANSWERS,
    INFORMS,
    attach,
    merge,
    open_item,
    restate_audience,
    stop,
)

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
    decision: str
    reason: str = ""
    merges: tuple[tuple[str, str], ...] = ()
    restate: Optional[Restatement] = None
    opens: Optional[NewItem] = None
    answers: Optional[str] = None
    reopen: bool = False
    informs: tuple[str, ...] = ()
    stops: tuple[str, ...] = ()


def _write(conn: sqlite3.Connection, e: Effect, now: str) -> Optional[str]:
    from olo.discovery.candidates import items_linked
    for a, b in e.merges:
        merge(conn, a, b, items_linked(conn, a, b), now)
    if e.restate is not None:
        restate_audience(conn, e.restate.item_id, e.restate.kind, e.restate.added,
                         e.restate.identified, now)
    answered = e.answers
    if e.opens is not None:
        answered = open_item(conn, e.source, e.canonical, e.opens.kind, e.opens.members,
                             e.opens.statement, e.opens.reason, now)
    elif e.answers is not None:
        attach(conn, e.answers, e.source, e.canonical, ANSWERS, now, reopen=e.reopen)
    for item_id in e.informs:
        attach(conn, item_id, e.source, e.canonical, INFORMS, now)
    for item_id in e.stops:
        stop(conn, item_id, e.source, e.canonical, now, related_item=answered)
    return answered


def apply(conn: sqlite3.Connection, e: Effect, now: str,
          cfg: GatherConfig = GatherConfig()) -> tuple[bool, Optional[str]]:
    """Write *e* in its own transaction.  ``(False, None)``: nothing written — the basis or
    the candidates moved on; judge again.  ``(True, item)``: written; *item* answers the
    signal (None when none does).  Any other failure rolls everything back and is raised."""
    from olo.canonical import record_decision
    conn.execute("BEGIN IMMEDIATE")
    try:
        if snapshot(conn, e.source, e.canonical, now, cfg) != e.candidates or not \
                record_decision(conn, e.source, e.canonical, e.decision, e.basis, now,
                                e.reason):
            conn.execute("ROLLBACK")
            return False, None
        (seq,) = conn.execute("SELECT MAX(seq) FROM processed_signals WHERE source=? AND"
                              " canonical_id=?", (e.source, e.canonical)).fetchone()
        conn.execute(
            "INSERT INTO work_decisions (source, canonical_id, seq, audience_kind, audience,"
            " candidates) VALUES (?,?,?,?,?,?)",
            (e.source, e.canonical, seq, e.kind.value, json.dumps(sorted(e.members)),
             json.dumps(sorted([list(c) for c in e.candidates]))))
        answered = _write(conn, e, now)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return True, answered
