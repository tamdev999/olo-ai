"""olo/clock/firings.py — the record of what the clock fired (Fable's W8, A48).

**One mechanism.**  A firing is known by its kind, the thing concerned and the instant it was due,
however that instant is written.  The database refuses a second.  Neither whether it was late nor
the policy or version it fired under is part of that, so neither can fire it again.  A thread's
last message is fired for once, ever, whatever its due time.

**With its signal.**  ``store`` writes the due signal, whom it concerns and the firing record; its
caller holds the transaction in which eligibility was read, so a crash leaves all or nothing.

``commitment_id`` and ``contact_id`` name a commitment's; a thread's participants are its last
message's, read from that message (olo.clock.scan.stands_for).
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Optional

__all__ = ["COMMITMENT", "KIND", "THREAD", "Firing", "adopt", "concerns", "fired", "instant",
           "store", "summary"]

#: The stored kind of every due signal.
KIND = "clock.due"
#: What a firing is of.
COMMITMENT, THREAD = "commitment", "thread"

_DDL = (
    f"""CREATE TABLE IF NOT EXISTS clock_firings (
    kind          TEXT NOT NULL CHECK (kind IN ('{COMMITMENT}','{THREAD}')),
    thing         TEXT NOT NULL,
    due_at        TEXT NOT NULL,
    version       INTEGER NOT NULL,
    contact_id    TEXT,
    source        TEXT NOT NULL,
    canonical_id  TEXT NOT NULL,
    late          INTEGER NOT NULL CHECK (late IN (0, 1)),
    fired_at      TEXT NOT NULL,
    PRIMARY KEY (kind, thing, due_at),
    UNIQUE (source, canonical_id),
    CHECK ((kind = '{COMMITMENT}') = (contact_id IS NOT NULL))
)""",
    f"""CREATE UNIQUE INDEX IF NOT EXISTS uk_clock_firings_thread ON clock_firings (thing)
    WHERE kind = '{THREAD}'""",
    *(f"CREATE TRIGGER IF NOT EXISTS clock_firings_no_{op.lower()} BEFORE {op} ON clock_firings"
      " BEGIN SELECT RAISE(ABORT, 'clock_firings is append-only'); END"
      for op in ("UPDATE", "DELETE")),
)


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    from olo.clock.policy import adopt as adopt_policy
    for ddl in _DDL:
        conn.execute(ddl)
    adopt_policy(conn)


@dataclass(frozen=True)
class Firing:
    kind: str
    #: The commitment, or the thread's last message (its signal handle).
    thing: str
    #: The due instant, in UTC.
    due_at: str
    #: The commitment's version when it fired, or that of the timing policy it fired under.
    version: int
    #: The commitment's counterparty; None for a thread.
    contact_id: Optional[str]
    source: str
    canonical_id: str
    late: bool
    fired_at: str

    @property
    def commitment_id(self) -> str:
        return self.thing if self.kind == COMMITMENT else ""

    @property
    def message(self) -> Optional[tuple[str, str]]:
        """A thread's last message, ``(source, canonical id)``; None for a commitment."""
        return tuple(self.thing.split(":", 2)[1:]) if self.kind == THREAD else None


_COLUMNS = "kind, thing, due_at, version, contact_id, source, canonical_id, late, fired_at"


def _firing(row: Optional[sqlite3.Row]) -> Optional[Firing]:
    return Firing(*tuple(row)[:7], bool(row[7]), row[8]) if row else None


def instant(value: str) -> str:
    """One instant, one text, whatever offset it was stated with."""
    from olo.signals import format_utc
    return format_utc(datetime.fromisoformat(value).astimezone(UTC))


def fired(conn: sqlite3.Connection, kind: str, thing: str,
          due_at: Optional[str] = None) -> Optional[Firing]:
    """The firing of this thing at this due time (None: at any), or None."""
    return _firing(conn.execute(
        f"SELECT {_COLUMNS} FROM clock_firings WHERE kind=? AND thing=? AND ? IN (due_at, '')"
        " ORDER BY due_at LIMIT 1", (kind, thing, instant(due_at) if due_at else "")).fetchone())


def concerns(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[Firing]:
    """The firing a due signal records (None: another signal).  A database read before its upgrade
    has none."""
    from olo.participants import _has_table
    if not _has_table(conn, "clock_firings"):
        return None
    return _firing(conn.execute(
        f"SELECT {_COLUMNS} FROM clock_firings WHERE source=? AND canonical_id=?",
        (source, canonical)).fetchone())


def store(conn: sqlite3.Connection, f: Firing, participants: dict[str, str], run_id: str) -> None:
    """The due signal, its settled identity, and the firing record."""
    from olo.participants import record_participants
    from olo.signals import NormalizedSignal, canonical_json
    signal = NormalizedSignal(f.source, f.canonical_id, KIND, datetime.fromisoformat(f.due_at),
                              None, {"kind": f.kind, "thing": f.thing, "due_at": f.due_at})
    conn.execute(
        "INSERT INTO signals (source, external_id, kind, occurred_at, subject, payload,"
        " content_sha256, schema_version, ingested_at, run_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (f.source, f.canonical_id, KIND, f.due_at, None, canonical_json(dict(signal.payload)),
         signal.content_sha256(), signal.schema_version, f.fired_at, run_id))
    conn.execute(
        "INSERT INTO signal_resolution (signal_id, source, identity_status, commitment_status,"
        " created_at, updated_at) VALUES (?,?,'resolved','skipped',?,?)",
        (f.canonical_id, f.source, f.fired_at, f.fired_at))
    record_participants(conn, f.source, f.canonical_id, participants)
    conn.execute(f"INSERT INTO clock_firings ({_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?)",
                 (f.kind, f.thing, f.due_at, f.version, f.contact_id, f.source, f.canonical_id,
                  int(f.late), f.fired_at))


def summary(conn: sqlite3.Connection) -> dict[str, int]:
    """Due signals fired, and at most how many of them late (A20: an upper bound)."""
    (total, late) = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(late), 0) FROM clock_firings").fetchone()
    return {"fired": total, "late_at_most": late}
