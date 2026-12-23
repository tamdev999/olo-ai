"""olo/clock/policy.py — how long a conversation may be silent, by source, as a versioned record the
owner approved (Fable's A45).

A policy has two optional periods of elapsed time: one for when the counterparty wrote last, one
for when the business did.  A period that is not set fires nothing, and neither does a source with
no record.  It counts messages from its effective-from instant: the approval, unless the owner
chose an earlier one, and never before the source's boundary.  The newest version is in force.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Optional

__all__ = ["Timing", "TimingRefused", "adopt", "approve_timing", "timing", "timings"]

#: No conversation is waited on for longer.
MAX_SECONDS = 366 * 86400

_DDL = (
    """CREATE TABLE IF NOT EXISTS thread_timings (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    source             TEXT NOT NULL,
    version            INTEGER NOT NULL,
    counterparty_last  INTEGER,
    business_last      INTEGER,
    effective_from     TEXT NOT NULL,
    approved_by        TEXT NOT NULL CHECK (trim(approved_by) <> ''),
    approval           TEXT NOT NULL CHECK (trim(approval) <> ''),
    approved_at        TEXT NOT NULL,
    UNIQUE (source, version)
)""",
    *(f"CREATE TRIGGER IF NOT EXISTS thread_timings_no_{op.lower()} BEFORE {op} ON thread_timings"
      " BEGIN SELECT RAISE(ABORT, 'thread_timings is append-only'); END"
      for op in ("UPDATE", "DELETE")),
)


def adopt(conn: sqlite3.Connection) -> None:
    for ddl in _DDL:
        conn.execute(ddl)


class TimingRefused(ValueError):
    """A timing policy was refused; nothing was written."""


@dataclass(frozen=True)
class Timing:
    source: str
    version: int
    #: Seconds of silence after which a last message fires, by who wrote it; None: never.
    counterparty_last: Optional[int]
    business_last: Optional[int]
    effective_from: str
    approved_by: str
    approval: str
    approved_at: str

    def period(self, direction: Optional[str]) -> Optional[timedelta]:
        """For a last message the business ``sent`` or ``received``."""
        seconds = {"sent": self.business_last, "received": self.counterparty_last}.get(direction)
        return None if seconds is None else timedelta(seconds=seconds)


_COLUMNS = ("source, version, counterparty_last, business_last, effective_from, approved_by,"
            " approval, approved_at")


def timings(conn: sqlite3.Connection, source: str) -> list[Timing]:
    """Every approved version of *source*'s, oldest first."""
    return [Timing(*tuple(r)) for r in conn.execute(
        f"SELECT {_COLUMNS} FROM thread_timings WHERE source=? ORDER BY version", (source,))]


def timing(conn: sqlite3.Connection, source: str) -> Optional[Timing]:
    """The policy in force for *source*, or None."""
    found = timings(conn, source)
    return found[-1] if found else None


def _checked(seconds: Optional[int]) -> None:
    if seconds is not None and not (isinstance(seconds, int) and not isinstance(seconds, bool)
                                    and 0 < seconds <= MAX_SECONDS):
        raise TimingRefused(f"a period is 1 to {MAX_SECONDS} whole seconds")


def _begins(conn: sqlite3.Connection, source: str, stated: Optional[str], now: str) -> str:
    from olo.boundary import boundary
    from olo.memory.schema import checked_instant
    limit = boundary(conn, source)
    if limit is None:
        raise TimingRefused("the source is not activated: approve its boundary first")
    if not checked_instant(now) or (stated is not None and not checked_instant(stated)):
        raise TimingRefused("a policy is approved, and takes effect, at an ISO-8601 instant with"
                            " its offset")
    if stated is None:
        return max(datetime.fromisoformat(now).astimezone(UTC), limit).isoformat()
    at = datetime.fromisoformat(stated).astimezone(UTC)
    if at < limit:
        raise TimingRefused("a policy takes effect no earlier than its source's boundary")
    return at.isoformat()


def approve_timing(conn: sqlite3.Connection, source: str, *, counterparty_last: Optional[int],
                   business_last: Optional[int], approved_by: str, approval: str, now: str,
                   effective_from: Optional[str] = None) -> Timing:
    """Put a policy in force for *source* as the owner approved it, as a new version.  With
    neither period the source fires nothing from then on."""
    from olo.memory.schema import write_transaction
    from olo.memory.vault import VaultRefused, owner_approval
    for seconds in (counterparty_last, business_last):
        _checked(seconds)
    with write_transaction(conn, "thread_timing"):
        begins = _begins(conn, source, effective_from, now)
        try:
            owner = owner_approval(conn, approved_by, approval, "a timing policy")
        except VaultRefused as exc:
            raise TimingRefused(str(exc)) from None
        current = timing(conn, source)
        conn.execute(f"INSERT INTO thread_timings ({_COLUMNS}) VALUES (?,?,?,?,?,?,?,?)",
                     (source, current.version + 1 if current else 1, counterparty_last,
                      business_last, begins, owner, approval.strip(), now))
    return timing(conn, source)
