"""olo/promises/effects.py — a writer run's whole effect, in one transaction (Fable's C9, C12, C13,
C16, C19, C19.3, C19.4, C19.6, C20.3).

Inside the transaction the run is gathered again.  If its decision is no longer the latest or a
new one is owed, if an earlier message now holds it back, or if any commitment, audience or
text it was judged on moved, nothing is written and the run is tried again.  Then, together:

* the outcome — a second one for the same signal, decision and cause is refused by the database;
* what the message asserts of each commitment, and a version of each commitment whose state
  that changed;
* the replays this run settles, and the ones it causes: one for each later message to each
  counterparty for whom this message now leaves a commitment in another state.  They commit
  with the change, so there is no moment at which a changed commitment looks settled (C19.3).
  A later message whose own run was never called for is recorded so, and is replayed like the
  others.

A replay causes none: every later message to that counterparty is already owed (C19.4).  An
invalidation causes them like any other outcome (C20.3), so the counterparty is unsettled from
the record that took the support away until the last of them is done.
"""
from __future__ import annotations

import sqlite3

from olo.memory.business_commitments import append_version
from olo.memory.schema import write_transaction
from olo.promises.order import REPLAY, Due, blocked, due, later_signals
from olo.promises.passes import Plan, Work, gather
from olo.promises.records import (
    DECISION,
    NOT_REQUIRED,
    NOTHING,
    WRITTEN,
    note_unknown,
    owe_replay,
    settle_replays,
    write_assertion,
    write_outcome,
)

from olo.purges import PROMISES, Shown, Text, record, signals_shown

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


def _support(conn: sqlite3.Connection, plan: Plan, work: Work, outcome: int, now: str) -> None:
    """The versions, then the assertions they follow from (a new commitment's first version
    creates it)."""
    if not {e.contact_id for e in (*plan.writes, *plan.asserted)} <= work.due.contacts:
        raise ValueError("a write to a counterparty outside the run")           # C19.2
    for w in plan.writes:
        append_version(conn, w.commitment_id, w.contact_id, w.state,
                       source_handle=w.source_handle, derived_by=w.derived_by, recorded_at=now,
                       outcome_id=outcome)
    for a in plan.asserted:
        write_assertion(conn, outcome, a.commitment_id, a.contact_id, a.assertion, work.handle)


def apply(conn: sqlite3.Connection, work: Work, plan: Plan, now: str) -> bool:
    """Write *plan*.  False: nothing written — what it was judged on moved.  Any failure rolls
    everything back and is raised."""
    with write_transaction(conn, "commitment_outcome"):
        if not _still(conn, work):
            return False
        # Read before anything is written: the change itself would call for their writers.
        later = (later_signals(conn, work.source, work.canonical, plan.changed)
                 if plan.changed and work.due.kind != REPLAY else [])
        outcome = write_outcome(
            conn, work.source, work.canonical, work.due.seq, work.due.cause,
            WRITTEN if plan.writes else NOTHING, now, contacts=tuple(work.due.contacts),
            unresolved=plan.unresolved, evidence=plan.evidence)
        _support(conn, plan, work, outcome, now)
        if any(a.assertion.promise is not None and a.assertion.worded_by is None
               for a in plan.asserted):                # what its extraction was shown (C4, A34)
            record(conn, Text(PROMISES, (outcome,)), Shown(signals_shown(
                v.handle for v in (work.shared.signal, *work.shared.thread))))
        for contact in plan.unknown:
            note_unknown(conn, outcome, contact)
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
