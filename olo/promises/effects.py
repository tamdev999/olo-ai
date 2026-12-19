"""olo/promises/effects.py — a writer run's whole effect, in one transaction (Fable's C9, C12, C13,
C16, C19, C19.3, C19.4).

Inside the transaction the run is gathered again.  If its decision is no longer the latest or a
new one is owed, if an earlier message now holds it back, or if any commitment, audience or
text it was judged on moved, nothing is written and the run is tried again.  Then, together:

* the outcome — a second one for the same signal, decision and cause is refused by the database;
* every version, and the versions set aside;
* the replays this run settles, and the ones it causes: one for each later message to each
  counterparty whose commitment now says something else.  They commit with the change, so
  there is no moment at which a changed commitment looks settled (C19.3).  A later message
  whose own run was never called for is recorded so, and is replayed like the others.

A replay causes none: every later message to that counterparty is already owed (C19.4).
"""
from __future__ import annotations

import secrets
import sqlite3

from olo.memory.business_commitments import append_version
from olo.memory.schema import write_transaction
from olo.promises.order import Due, blocked, due, later_signals
from olo.promises.passes import Plan, Work, Write, gather
from olo.promises.records import (
    DECISION,
    NOT_REQUIRED,
    NOTHING,
    WRITTEN,
    owe_replay,
    set_aside,
    settle_replays,
    write_outcome,
)

__all__ = ["apply", "participants", "ready"]


def ready(conn: sqlite3.Connection, source: str, canonical: str, owed: Due) -> Due | str:
    """What may run now: *owed*, or — for a replay — the part of it nothing earlier holds back
    (C19.5), or why it must wait."""
    if owed.by_rule:
        return owed
    if owed.kind == DECISION:
        return blocked(conn, source, canonical, participants(conn, source, canonical)) or owed
    why = {c: blocked(conn, source, canonical, frozenset({c})) for c in owed.contacts}
    free = frozenset(c for c, w in why.items() if w is None)
    return owed.only(free) if free else next(w for _, w in sorted(why.items()))


def participants(conn: sqlite3.Connection, source: str, canonical: str) -> frozenset[str]:
    """The signal's identified participants, Bcc recipients included (C14)."""
    from olo.canonical import records
    from olo.participants import participants_of
    record = next(iter(records(conn, source, canonical).values()))[0]
    return frozenset(participants_of(conn, source, record))


def _still(conn: sqlite3.Connection, work: Work) -> bool:
    """C13: the run is still owed as judged, and everything it was judged on is the same."""
    owed = due(conn, work.source, work.canonical)
    if owed is None or ready(conn, work.source, work.canonical, owed) != work.due:
        return False
    return gather(conn, work.source, work.canonical, work.due) == work


def _version(conn: sqlite3.Connection, w: Write, work: Work, outcome: int, now: str) -> None:
    if w.contact_id not in work.due.contacts:
        raise ValueError("a write to a counterparty outside the run")           # C19.2
    append_version(conn, w.commitment_id or f"bc_{secrets.token_hex(10)}", w.contact_id, w.state,
                   source_handle=w.source_handle, derived_by=w.derived_by, recorded_at=now,
                   outcome_id=outcome, restores=w.restores)


def apply(conn: sqlite3.Connection, work: Work, plan: Plan, now: str) -> bool:
    """Write *plan*.  False: nothing written — what it was judged on moved.  Any failure rolls
    everything back and is raised."""
    changed = frozenset(w.contact_id for w in plan.writes if w.changed)
    with write_transaction(conn, "commitment_outcome"):
        if not _still(conn, work):
            return False
        # Read before anything is written: the change itself would call for their writers.
        later = (later_signals(conn, work.source, work.canonical, changed)
                 if changed and work.due.kind != "replay" else [])
        outcome = write_outcome(
            conn, work.source, work.canonical, work.due.seq, work.due.cause,
            WRITTEN if plan.writes else NOTHING, now, contacts=tuple(work.due.contacts),
            unresolved=plan.unresolved, evidence=plan.evidence)
        for s in plan.aside:
            if s.contact_id not in work.due.contacts:
                raise ValueError("a write to a counterparty outside the run")   # C19.2
            set_aside(conn, s.commitment_id, s.versions, outcome)
        for w in plan.writes:
            _version(conn, w, work, outcome, now)
        for signal in later:
            if signal.unrecorded is not None:
                write_outcome(conn, signal.source, signal.canonical, signal.unrecorded,
                              DECISION, NOT_REQUIRED, now)
            for contact in sorted(signal.contacts):
                owe_replay(conn, outcome, signal.source, signal.canonical, contact, now)
        settle_replays(conn, work.source, work.canonical, work.due.replays, outcome)
        conn.execute("DELETE FROM commitment_failures WHERE source=? AND canonical_id=?",
                     (work.source, work.canonical))
    return True
