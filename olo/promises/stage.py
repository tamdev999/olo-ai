"""olo/promises/stage.py — run one signal's commitment writer, and every owed one in message-time
order (Fable's C12, C14, C19, C19.5, C20.3, C20.4).

``write_commitments`` runs what one signal owes.  ``settle_owed`` takes every owed signal in
message-time order, again and again until a pass settles nothing: one run of a signal settles
every replay it owes, and whatever failed or must wait stays owed.  ``settle_by_rule`` runs
what code alone settles: it takes no writer, so neither discovery nor a model nor a budget can
hold it back.  It opens every pass of ``settle_owed``.  The scheduled pass (olo.work) runs both.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Optional

from olo.canonical import CONTENT, direction
from olo.memory.schema import write_transaction
from olo.promises.chronology import position
from olo.promises.effects import apply, participants, ready
from olo.promises.order import (
    SENT,
    blocked,
    decided_signals,
    due,
    due_by_rule,
    latest_decision,
    not_required,
)
from olo.promises.passes import NoAnswer, Plan, Work, gather, judge, take_back
from olo.promises.records import (
    DECISION,
    NOT_REQUIRED,
    accountable_signals,
    fail,
    write_outcome,
)
from olo.promises.requests import PromiseWriter

__all__ = ["Outcome", "owed_signals", "settle_by_rule", "settle_owed", "write_commitments"]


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


def _apply(conn: sqlite3.Connection, work: Work, plan: Plan, now: str) -> Outcome:
    if not apply(conn, work, plan, now):
        return Outcome("stale")
    return Outcome("written" if plan.writes else "nothing")


def settle_by_rule(conn: sqlite3.Connection, now: str) -> list[tuple[str, str, Outcome]]:
    """Every run code alone settles (C20.3, C20.4, C20.6), in message-time order: what a message
    asserts and no longer supports is taken back, and a replay it owes for someone it no longer
    supports is closed.  No discovery, model or budget is needed."""
    done = []
    for signal in sorted(accountable_signals(conn), key=lambda s: position(conn, *s)):
        owed = due_by_rule(conn, *signal)
        if owed is not None:
            work = gather(conn, *signal, owed)
            done.append((*signal, _apply(conn, work, take_back(work), now)))
    return done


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
    if run.by_rule:
        return _apply(conn, work, take_back(work), now)
    try:
        plan = judge(conn, work, writer)
    except NoAnswer as exc:
        fail(conn, source, canonical, str(exc), now)
        return Outcome("undecided", str(exc))
    return _apply(conn, work, plan, now)


def owed_signals(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """Every signal whose writer owes a run, in message-time order."""
    return [at.signal for at in decided_signals(conn) if due(conn, *at.signal) is not None]


def settle_owed(conn: sqlite3.Connection, writer: PromiseWriter, now: str,
                failed: Optional[set[tuple[str, str]]] = None,
                hold: Callable[[], None] = lambda: None) -> list[tuple[str, str, Outcome]]:
    """Run every owed signal in message-time order until a pass settles nothing, what code alone
    settles before any writer in each (C20.4); returns what was run.  *failed*: signals whose
    writer has failed already and is not asked again, added to here; *hold* is called before each
    signal, and stops the run by raising."""
    done: list[tuple[str, str, Outcome]] = []
    failed = set() if failed is None else failed
    progress = True
    while progress:
        by_rule = settle_by_rule(conn, now)
        done += by_rule
        progress = any(outcome.settled for *_, outcome in by_rule)
        for signal in owed_signals(conn):
            if signal in failed:
                continue                             # retried by a later call, not this one
            hold()
            outcome = write_commitments(conn, *signal, writer, now)
            if outcome.status == "undecided":
                failed.add(signal)
            if outcome.status != "waiting":
                done.append((*signal, outcome))
            progress = progress or outcome.settled
    return done
