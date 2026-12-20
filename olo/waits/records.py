"""olo/waits/records.py — the durable record of each wait (A7–A9, A15, A18).

* ``information_waits`` — one row for each thing a signal was found to lack: which signal, what
  is missing, and when the wait began.
* ``information_wait_events`` — what happened to it, in order, each a new row:

  ==============  ===========================================================================
  ``absent``      its source answered, and the information is not there: a counted attempt,
                  with the earliest time of the next one
  ``unanswered``  its source could not answer.  Counts for nothing; recorded once per outage
  ``changed``     the records the wait depends on changed and did not settle it (A18)
  ``suspended``   the quiet period stopped running; ``resumed`` when it ran again
  ``unresolved``  the wait ended without the information: its schedule, its quiet period, or
                  the owner's declaration that the source is lost.  Nothing waits for it now
  ``reopened``    an unresolved wait waits again: a relevant record arrived (A9, A18)
  ``arrived``     the information is here: the wait, unresolved or not, is closed (A9)
  ``settled``     what it changed has been decided, written and replayed: the gap is over
  ==============  ===========================================================================

* ``source_losses`` — the owner's declarations that a source is lost, or is back (A15).

Every table is append-only: an unresolved record is closed by a later row, never removed.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Optional

__all__ = [
    "ABSENT",
    "ARRIVED",
    "AUDIENCE",
    "CHANGED",
    "CONTENT",
    "PROMISEE",
    "REOPENED",
    "RESUMED",
    "SETTLED",
    "SUSPENDED",
    "UNANSWERED",
    "UNRESOLVED",
    "WAITING",
    "Event",
    "LossRefused",
    "Wait",
    "adopt",
    "declare_lost",
    "declare_restored",
    "instant",
    "lost",
    "note",
    "open_wait",
    "unresolved",
    "waits",
]

#: What may be missing.
CONTENT, AUDIENCE, PROMISEE = "content", "audience", "promisee"
WAITING = "waiting"
ABSENT, UNANSWERED, CHANGED = "absent", "unanswered", "changed"
SUSPENDED, RESUMED = "suspended", "resumed"
UNRESOLVED, REOPENED, ARRIVED, SETTLED = "unresolved", "reopened", "arrived", "settled"
_EVENTS = (ABSENT, UNANSWERED, CHANGED, SUSPENDED, RESUMED, UNRESOLVED, REOPENED, ARRIVED,
           SETTLED)
_IN = ",".join(f"'{e}'" for e in _EVENTS)

_DDL = (
    """CREATE TABLE IF NOT EXISTS wait_policies (
    version          INTEGER PRIMARY KEY AUTOINCREMENT,
    steps            TEXT NOT NULL,
    minimum_elapsed  INTEGER NOT NULL,
    quiet_period     INTEGER NOT NULL,
    approved_by      TEXT NOT NULL CHECK (trim(approved_by) <> ''),
    approval         TEXT NOT NULL CHECK (trim(approval) <> ''),
    approved_at      TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS information_waits (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT NOT NULL,
    canonical_id  TEXT NOT NULL,
    missing       TEXT NOT NULL CHECK (missing IN ('content','audience','promisee')),
    subject       TEXT NOT NULL,
    opened_at     TEXT NOT NULL,
    facts         TEXT NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS idx_information_waits_signal ON information_waits"
    " (source, canonical_id)",
    f"""CREATE TABLE IF NOT EXISTS information_wait_events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    wait_id  INTEGER NOT NULL REFERENCES information_waits (id),
    event    TEXT NOT NULL CHECK (event IN ({_IN})),
    at       TEXT NOT NULL,
    next_at  TEXT,
    detail   TEXT NOT NULL,
    policy   INTEGER REFERENCES wait_policies (version)
)""",
    "CREATE INDEX IF NOT EXISTS idx_information_wait_events_wait ON information_wait_events"
    " (wait_id)",
    """CREATE TABLE IF NOT EXISTS source_losses (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    source       TEXT NOT NULL,
    lost         INTEGER NOT NULL CHECK (lost IN (0,1)),
    approved_by  TEXT NOT NULL CHECK (trim(approved_by) <> ''),
    approval     TEXT NOT NULL CHECK (trim(approval) <> ''),
    approved_at  TEXT NOT NULL
)""",
)
_APPEND_ONLY = ("wait_policies", "information_waits", "information_wait_events", "source_losses")


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    for ddl in _DDL:
        conn.execute(ddl)
    for table in _APPEND_ONLY:
        for op in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table}"
                f" BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END")


def instant(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(UTC)


@dataclass(frozen=True)
class Event:
    event: str
    at: str
    next_at: Optional[str]
    detail: str


@dataclass(frozen=True)
class Wait:
    """One wait and everything recorded of it."""
    id: int
    source: str
    canonical: str
    missing: str
    subject: str
    opened_at: str
    #: The records it depends on, as a digest, when it began; ``changed`` events carry later ones.
    opened_facts: str
    events: tuple[Event, ...] = field(default=())

    @property
    def state(self) -> str:
        """``waiting``, ``unresolved``, ``arrived`` or ``settled``."""
        for e in reversed(self.events):
            if e.event in (UNRESOLVED, ARRIVED, SETTLED):
                return e.event
            if e.event == REOPENED:
                return WAITING
        return WAITING

    @property
    def closed(self) -> bool:
        return self.state in (ARRIVED, SETTLED)

    @property
    def ended_by(self) -> str:
        """Why it is unresolved ('' while it is not)."""
        if self.state != UNRESOLVED:
            return ""
        return next(e.detail for e in reversed(self.events) if e.event == UNRESOLVED)

    @property
    def _round(self) -> tuple[Event, ...]:
        """The events since it last began to wait."""
        last = max((i for i, e in enumerate(self.events) if e.event == REOPENED), default=-1)
        return self.events[last + 1:]

    @property
    def reopened_at(self) -> Optional[str]:
        return next((e.at for e in reversed(self.events) if e.event == REOPENED), None)

    @property
    def arrived_at(self) -> Optional[str]:
        return next((e.at for e in reversed(self.events) if e.event == ARRIVED), None)

    @property
    def absences(self) -> tuple[Event, ...]:
        return tuple(e for e in self._round if e.event == ABSENT)

    @property
    def unanswered_since(self) -> Optional[str]:
        """When its source stopped answering; None while it answers."""
        last = next((e for e in reversed(self._round) if e.event in (ABSENT, UNANSWERED)), None)
        return last.at if last is not None and last.event == UNANSWERED else None

    @property
    def facts(self) -> str:
        return next((e.detail for e in reversed(self.events) if e.event in (CHANGED, REOPENED)),
                    self.opened_facts)

    @property
    def suspended(self) -> bool:
        last = next((e for e in reversed(self.events) if e.event in (SUSPENDED, RESUMED)), None)
        return last is not None and last.event == SUSPENDED

    def quiet_for(self, now: datetime) -> timedelta:
        """How long nothing relevant has changed, less the time the quiet period did not run
        (A18).  Nothing while it is suspended."""
        if self.suspended:
            return timedelta(0)
        start = max([instant(self.opened_at)] + [
            instant(e.at) for e in self.events if e.event in (CHANGED, REOPENED)])
        quiet, since = now - start, None
        for e in self.events:
            if e.event == SUSPENDED:
                since = instant(e.at)
            elif e.event == RESUMED and since is not None:
                stopped = min(instant(e.at), now) - max(since, start)
                quiet -= max(stopped, timedelta(0))
                since = None
        return quiet


# ── Reading ──────────────────────────────────────────────────────────────────

def waits(conn: sqlite3.Connection, source: Optional[str] = None,
          canonical: Optional[str] = None) -> list[Wait]:
    """Every wait recorded (of one signal), oldest first."""
    only = " WHERE source=? AND canonical_id=?" if source is not None else ""
    rows = conn.execute("SELECT id, source, canonical_id, missing, subject, opened_at, facts FROM"
                        f" information_waits{only} ORDER BY id",
                        (source, canonical) if only else ()).fetchall()
    return [Wait(*tuple(r), tuple(Event(*tuple(e)) for e in conn.execute(
        "SELECT event, at, next_at, detail FROM information_wait_events WHERE wait_id=?"
        " ORDER BY id", (r[0],)))) for r in rows]


def unresolved(conn: sqlite3.Connection, source: str, canonical: str, what: str,
               subject: str = "") -> bool:
    """Whether the signal's wait for this ended without it (A8)."""
    from olo.participants import _has_table
    return _has_table(conn, "information_waits") and any(
        w.state == UNRESOLVED for w in waits(conn, source, canonical)
        if (w.missing, w.subject) == (what, subject))


# ── Writing (inside the caller's transaction) ────────────────────────────────

def open_wait(conn: sqlite3.Connection, source: str, canonical: str, what: str, subject: str,
              facts: str, at: str) -> int:
    return conn.execute(
        "INSERT INTO information_waits (source, canonical_id, missing, subject, opened_at, facts)"
        " VALUES (?,?,?,?,?,?)", (source, canonical, what, subject, at, facts)).lastrowid


def note(conn: sqlite3.Connection, wait_id: int, event: str, at: str, *, detail: str = "",
         next_at: Optional[str] = None, policy: Optional[int] = None) -> None:
    conn.execute("INSERT INTO information_wait_events (wait_id, event, at, next_at, detail,"
                 " policy) VALUES (?,?,?,?,?,?)",
                 (wait_id, event, at, next_at, detail[:200], policy))


# ── Lost sources (A15) ───────────────────────────────────────────────────────

class LossRefused(ValueError):
    """A declaration about a source was refused; nothing was written."""


def _declare(conn: sqlite3.Connection, source: str, is_lost: bool, approved_by: str,
             approval: str, now: str) -> None:
    from olo.memory.schema import checked_instant, write_transaction
    from olo.memory.vault import VaultRefused, owner_approval
    if not source.strip():
        raise LossRefused("name the source")
    if not checked_instant(now):
        raise LossRefused("a declaration is recorded at an instant with its offset")
    with write_transaction(conn, "source_loss"):
        try:
            owner = owner_approval(conn, approved_by, approval, "a source's loss")
        except VaultRefused as exc:
            raise LossRefused(str(exc)) from None
        if lost(conn, source) != is_lost:
            conn.execute("INSERT INTO source_losses (source, lost, approved_by, approval,"
                         " approved_at) VALUES (?,?,?,?,?)",
                         (source, int(is_lost), owner, approval.strip(), now))


def declare_lost(conn: sqlite3.Connection, source: str, *, approved_by: str, approval: str,
                 now: str) -> None:
    """The owner declares *source* lost: what it still owes will not come.  Code never infers
    this (A15).  ``LossRefused`` without the owner's approval."""
    _declare(conn, source, True, approved_by, approval, now)


def declare_restored(conn: sqlite3.Connection, source: str, *, approved_by: str, approval: str,
                     now: str) -> None:
    """The owner declares *source* back: its waits wait again."""
    _declare(conn, source, False, approved_by, approval, now)


def lost(conn: sqlite3.Connection, source: str) -> bool:
    from olo.participants import _has_table
    if not _has_table(conn, "source_losses"):
        return False
    row = conn.execute("SELECT lost FROM source_losses WHERE source=? ORDER BY id DESC LIMIT 1",
                       (source,)).fetchone()
    return bool(row and row[0])
