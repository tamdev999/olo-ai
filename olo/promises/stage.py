"""olo/promises/stage.py — run one signal's commitment writer, and every owed one in message-time
order (Fable's C12, C14, C19, C19.5).

``write_commitments`` runs what one signal owes.  ``settle_owed`` takes every owed signal in
message-time order, again and again until a pass settles nothing: one run of a signal settles
every replay it owes, and whatever failed or must wait stays owed.  Nothing schedules either
yet (scheduled discovery is a later increment).
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from olo.canonical import CONTENT, direction
from olo.memory.schema import write_transaction
from olo.promises.effects import apply, participants, ready
from olo.promises.order import (
    SENT,
    blocked,
    decided_signals,
    due,
    latest_decision,
    not_required,
)
from olo.promises.passes import NoAnswer, gather, judge
from olo.promises.records import DECISION, NOT_REQUIRED, fail, write_outcome
from olo.promises.requests import PromiseWriter

__all__ = ["Outcome", "owed_signals", "settle_owed", "write_commitments"]


@dataclass(frozen=True)
class Outcome:
    """``written``, ``nothing`` (settled, no version needed), ``not_owed``, ``waiting`` (an earlier
    message is unsettled), ``undecided`` (a failed or invalid answer: retried) or ``stale``
    (what it was judged on moved: run it again)."""
    status: str
    why: str = ""

    @property
    def settled(self) -> bool:
        return self.status in ("written", "nothing")


def _note_not_required(conn: sqlite3.Connection, source: str, canonical: str, now: str) -> None:
    """Record that nothing called for this decision's writer (C11), once nothing earlier could
    still change that."""
    with write_transaction(conn, "commitment_not_required"):
        seq = not_required(conn, source, canonical)
        if seq is None or direction(conn, source, canonical)[0] != SENT:
            return
        if latest_decision(conn, source, canonical).representation != CONTENT:
            return
        if blocked(conn, source, canonical, participants(conn, source, canonical)) is None:
            write_outcome(conn, source, canonical, seq, DECISION, NOT_REQUIRED, now)


def write_commitments(conn: sqlite3.Connection, source: str, canonical: str,
                      writer: PromiseWriter, now: str) -> Outcome:
    """Run what this signal's writer owes now and write its effect atomically."""
    owed = due(conn, source, canonical)
    if owed is None:
        _note_not_required(conn, source, canonical, now)
        return Outcome("not_owed")
    run = ready(conn, source, canonical, owed)
    if isinstance(run, str):
        return Outcome("waiting", run)
    work = gather(conn, source, canonical, run)
    if work is None:
        return Outcome("stale")
    try:
        plan = judge(conn, work, writer)
    except NoAnswer as exc:
        fail(conn, source, canonical, str(exc), now)
        return Outcome("undecided", str(exc))
    if not apply(conn, work, plan, now):
        return Outcome("stale")
    return Outcome("written" if plan.writes else "nothing")


def owed_signals(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """Every signal whose writer owes a run, in message-time order."""
    return [at.signal for at in decided_signals(conn) if due(conn, *at.signal) is not None]


def settle_owed(conn: sqlite3.Connection, writer: PromiseWriter,
                now: str) -> list[tuple[str, str, Outcome]]:
    """Run every owed signal in message-time order until a pass settles nothing; returns what
    was run."""
    done: list[tuple[str, str, Outcome]] = []
    failed: set[tuple[str, str]] = set()
    progress = True
    while progress:
        progress = False
        for signal in owed_signals(conn):
            if signal in failed:
                continue                             # retried by the next call, not this one
            outcome = write_commitments(conn, *signal, writer, now)
            if outcome.status == "undecided":
                failed.add(signal)
            if outcome.status != "waiting":
                done.append((*signal, outcome))
            progress = progress or outcome.settled
    return done
