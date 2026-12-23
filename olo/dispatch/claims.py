"""olo/dispatch/claims.py — the dispatcher's own store: which turns were started (Fable's A51,
A51.1–A51.3, A53).

**A claim is for one item, version and attempt**, made once: whatever became of the turn, nothing
starts that item, version and attempt again.  Its three records are written in order, and never
changed:

1. ``claims`` — written before anything is launched.  It reserves the turn.
2. ``started``, once the turn's process exists and is identified; or ``not_started``, only when
   the launch failed before any process was created.  Never both.
3. ``settled`` — how a started turn ended, and whether an outcome of it was accepted.

**A claim alone never says a turn started.**  One with neither second record is *unknown*: its
dispatcher died in between, and the turn may be running.  It counts as started everywhere until
it is proven ended, which is X3's to show.

**Accounting.**  The day's turns and an item version's attempts are the started and the unknown
ones.  One not started counts toward neither, but its number is spent.  Budget, attempts and the
item itself are read in the transaction that writes the claim, so two dispatchers at the last
unit of either make one claim.
"""
from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Optional

from olo.agent_trigger import Settings

__all__ = ["ACCEPTED", "BUDGET", "ENDED", "Claim", "Refused", "attempts", "claim", "connect_store",
           "not_started", "settle", "spent", "started", "store_path"]

#: How a started turn ended: with an outcome the worker accepted, or with none.
ACCEPTED, ENDED = "accepted", "ended"
#: The refusal that stops a whole run, and not one item.
BUDGET = "the day's turns are spent"
_DAY = timedelta(days=1)

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS claims (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    item     TEXT NOT NULL,
    version  INTEGER NOT NULL,
    attempt  INTEGER NOT NULL CHECK (attempt > 0),
    at       TEXT NOT NULL,
    UNIQUE (item, version, attempt)
);
CREATE TABLE IF NOT EXISTS claim_records (
    claim    INTEGER NOT NULL REFERENCES claims (id),
    record   TEXT NOT NULL CHECK (record IN ('started', 'not_started', 'settled')),
    at       TEXT NOT NULL,
    outcome  TEXT NOT NULL DEFAULT '' CHECK (
        (record = 'settled') = (outcome IN ('{ACCEPTED}', '{ENDED}'))),
    detail   TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (claim, record)
);
CREATE TRIGGER IF NOT EXISTS claim_records_in_order BEFORE INSERT ON claim_records
WHEN (NEW.record = 'settled') != EXISTS (
         SELECT 1 FROM claim_records WHERE claim = NEW.claim AND record = 'started')
     OR EXISTS (SELECT 1 FROM claim_records WHERE claim = NEW.claim AND record = 'not_started')
BEGIN SELECT RAISE(ABORT, 'a claim is started or not started, and settled only when started'); END;
""" + "".join(
    f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table}"
    f" BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END;\n"
    for table in ("claims", "claim_records") for op in ("UPDATE", "DELETE"))


class Refused(Exception):
    """No claim was made; nothing was written."""


@dataclass(frozen=True)
class Claim:
    id: int
    item: str
    version: int
    attempt: int


def store_path() -> Path:
    from olo.paths import olo_home
    return olo_home() / "dispatcher.db"


def connect_store(path: Path) -> sqlite3.Connection:
    """The dispatcher's store at *path* (created 0600), with its schema."""
    if not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    conn = sqlite3.connect(path, isolation_level=None, timeout=30)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = FULL")          # a claim outlives a crash of the machine
    conn.executescript(_SCHEMA)
    return conn


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


_COUNTED = ("NOT EXISTS (SELECT 1 FROM claim_records r WHERE r.claim = c.id AND"
            " r.record = 'not_started')")


def spent(store: sqlite3.Connection, now: datetime) -> int:
    """Turns started, or that may have been, in the day before *now* (A51.3)."""
    return store.execute(f"SELECT COUNT(*) FROM claims c WHERE c.at > ? AND {_COUNTED}",
                         (_iso(now - _DAY),)).fetchone()[0]


def attempts(store: sqlite3.Connection, item: str, version: int) -> int:
    """Attempts at this version that started, or may have (A51.3)."""
    return store.execute(f"SELECT COUNT(*) FROM claims c WHERE c.item = ? AND c.version = ? AND"
                         f" {_COUNTED}", (item, version)).fetchone()[0]


def _standing(store: sqlite3.Connection, item: str, version: int) -> tuple[int, str]:
    """``(the last attempt's number, why no further one may start)`` (A53): every earlier one was
    never started, or is proven ended with no accepted outcome."""
    last, why = 0, ""
    for number, record, outcome in store.execute(
            "SELECT c.attempt, (SELECT record FROM claim_records WHERE claim = c.id AND record <>"
            " 'settled'), (SELECT outcome FROM claim_records WHERE claim = c.id AND record ="
            " 'settled') FROM claims c WHERE c.item = ? AND c.version = ? ORDER BY c.attempt",
            (item, version)):
        last = number
        if outcome == ACCEPTED:
            why = f"attempt {number} has an accepted outcome"
        elif record is None:
            why = why or f"attempt {number} may be running: its start was never recorded"
        elif record == "started" and outcome is None:
            why = why or f"attempt {number} is running"
    return last, why


def claim(store: sqlite3.Connection, item: str, version: int, settings: Settings, now: datetime,
          current: Callable[[], str], attempt: Optional[int] = None) -> Claim:
    """Reserve the next attempt at *item*'s *version*, or ``Refused``.  *current* reads the ledger
    inside this transaction and says why the item may not be claimed at that version, or ''.
    *attempt*: that attempt and no other."""
    store.execute("BEGIN IMMEDIATE")
    try:
        moved = current()
        if moved:
            raise Refused(moved)
        last, why = _standing(store, item, version)
        number = last + 1 if attempt is None else attempt
        if number <= last:
            raise Refused(f"attempt {number} was claimed already")
        if number != last + 1:
            raise Refused(f"the next attempt is {last + 1}")
        if why:
            raise Refused(why)
        if settings.attempts is None:
            raise Refused("no ceiling on attempts is configured (olo.dispatch.attempts)")
        if attempts(store, item, version) >= settings.attempts:
            raise Refused(f"its {settings.attempts} attempt(s) are spent: it waits for a person")
        if spent(store, now) >= settings.runs_per_day:
            raise Refused(BUDGET)
        made = store.execute("INSERT INTO claims (item, version, attempt, at) VALUES (?,?,?,?)",
                             (item, version, number, _iso(now))).lastrowid
        store.execute("COMMIT")
    finally:
        if store.in_transaction:
            store.execute("ROLLBACK")
    return Claim(made, item, version, number)


def _record(store: sqlite3.Connection, c: Claim, record: str, now: datetime, detail: str,
            outcome: str = "") -> None:
    store.execute("INSERT INTO claim_records (claim, record, at, outcome, detail) VALUES"
                  " (?,?,?,?,?)", (c.id, record, _iso(now), outcome, detail[:500]))


def started(store: sqlite3.Connection, c: Claim, process: str, now: datetime) -> None:
    """The turn's process exists: *process* identifies it."""
    if not process.strip():
        raise ValueError("a turn is started once its process is identified")
    _record(store, c, "started", now, process)


def not_started(store: sqlite3.Connection, c: Claim, why: str, now: datetime) -> None:
    """The launch failed before any process was created."""
    _record(store, c, "not_started", now, why)


def settle(store: sqlite3.Connection, c: Claim, outcome: str, detail: str, now: datetime) -> None:
    """How a started turn ended: ``ACCEPTED`` or ``ENDED``, proven by the caller."""
    _record(store, c, "settled", now, detail, outcome)
