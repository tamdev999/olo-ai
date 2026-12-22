"""olo.hindsight.lifecycle — which Hindsight process could still run an operation, by the order of
Olo's own records (Fable, A37 to A43; §5 "Unsettled operations").

The lifecycle record is the supervisor's append-only ``hindsight_service_events``; a position is a
row's id in it.  A start is recorded in three steps:

* ``begun``: before the process is created, once the process identified before it is verified gone;
* ``started`` or ``restarted``: identified, by its pid and birth;
* ``confirmed``: its first healthy answer that the operating system attributes to that process
  (olo.hindsight_service ``answering``).

An ``adopted`` row is a server that answered and that Olo did not identify; a start begun and never
identified counts as one.  When Olo records an operation cancelled, or failed by the worker, it
stamps it with the latest position and the host's boot identity, in the same transaction, read
after the server's reply.  Such an operation is settled by either of:

* a supervisor restart: the record in force at the stamp is an identified start, a start begun
  after the stamp was identified and confirmed, and no adoption is recorded from the first of
  these through that confirmation;
* a host restart: a lifecycle record after the stamp carries a different boot identity, so every
  process of the earlier boot is gone, identified or not.

No time settles anything: a clock may step, and a run records with the time it began.  An
operation recorded before positions existed is stamped once, at the upgrade, and marked legacy: it
cannot be ordered against an adoption, so any on record keeps it waiting, and its time is read only
to withhold.  Whatever cannot be shown leaves the operation unsettled.  Olo restarts nothing for it.
"""
from __future__ import annotations

import sqlite3
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple, Optional

__all__ = ["ADOPTED", "BEGUN", "CONFIRMED", "STAMP_COLUMNS", "STOPPED", "History", "Stamp", "adopt",
           "adopted", "boot_identity", "confirm", "note_adoption", "position", "record", "stamp",
           "started_since"]

BEGUN, CONFIRMED, STOPPED, ADOPTED = "begun", "confirmed", "stopped", "adopted"
IDENTIFIED = ("started", "restarted")
_UPGRADED = "upgraded"
_LIFECYCLE = (BEGUN, *IDENTIFIED, CONFIRMED, STOPPED, ADOPTED)

_DDL = """CREATE TABLE IF NOT EXISTS hindsight_service_events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at       TEXT NOT NULL,
    event    TEXT NOT NULL,   -- begun | started | restarted | confirmed | stopped | adopted |
                              -- unhealthy | crashloop | misconfigured | healthy | upgraded
    detail   TEXT NOT NULL DEFAULT '',
    start_id INTEGER,         -- the 'begun' row this start's later steps belong to
    boot     TEXT             -- the host's boot identity when it was recorded
)"""
_EVENT_COLUMNS = (("start_id", "INTEGER"), ("boot", "TEXT"))
_STAMP = (("lifecycle_position", "INTEGER"), ("lifecycle_boot", "TEXT"),
          ("lifecycle_legacy", "INTEGER NOT NULL DEFAULT 0"))
#: Read for a ``Stamp``, from ``hindsight_operations`` named ``o``.
STAMP_COLUMNS = ("o.lifecycle_position, o.lifecycle_boot, o.lifecycle_legacy,"
                 " COALESCE(o.settled_at, o.submitted_at)")


def boot_identity() -> Optional[str]:
    """The identity the operating system gave this boot, or None where it gives none.  A boot time
    is a clock reading and is not one."""
    if sys.platform != "linux":
        return None
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip() or None
    except OSError:
        return None


# ── The record ────────────────────────────────────────────────────────────────

def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def adopted(conn: sqlite3.Connection) -> bool:
    """Whether *conn*'s database already has what ``adopt`` adds."""
    operations = _columns(conn, "hindsight_operations")
    return "boot" in _columns(conn, "hindsight_service_events") and (
        not operations or "lifecycle_position" in operations)


def adopt(conn: sqlite3.Connection) -> None:
    """Migration, in the caller's transaction; idempotent.  Every operation an earlier build
    recorded cancelled or failed is stamped with the position at the upgrade and marked legacy:
    nothing that build concluded by comparing times is kept."""
    from olo.signals import format_utc
    from olo.store import utc_now
    conn.execute(_DDL)
    present = _columns(conn, "hindsight_service_events")
    for name, kind in _EVENT_COLUMNS:
        if name not in present:
            conn.execute(f"ALTER TABLE hindsight_service_events ADD COLUMN {name} {kind}")
    present = _columns(conn, "hindsight_operations")
    if not present or "lifecycle_position" in present:
        return
    for name, kind in _STAMP:
        conn.execute(f"ALTER TABLE hindsight_operations ADD COLUMN {name} {kind}")
    if not conn.execute("SELECT EXISTS (SELECT 1 FROM hindsight_operations)"
                        " OR EXISTS (SELECT 1 FROM hindsight_service_events)").fetchone()[0]:
        return                               # a new database: nothing came before
    at = record(conn, format_utc(utc_now()), _UPGRADED,
                "operations and starts are ordered by their records from here")
    conn.execute("UPDATE hindsight_operations SET lifecycle_position=?, lifecycle_boot=?,"
                 " lifecycle_legacy=1 WHERE status IN ('cancelled','failed')", (at, boot_identity()))


def record(conn: sqlite3.Connection, now: str, event: str, detail: str = "",
           start: Optional[int] = None) -> int:
    """Append one row to the supervisor's record; returns its position."""
    return conn.execute(
        "INSERT INTO hindsight_service_events (at, event, detail, start_id, boot)"
        " VALUES (?,?,?,?,?)", (now, event, detail[:500], start, boot_identity())).lastrowid


def position(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COALESCE(MAX(id), 0) FROM hindsight_service_events").fetchone()[0]


def stamp(conn: sqlite3.Connection, operation_id: str) -> None:
    """Stamp an operation being recorded cancelled or failed, in that transaction."""
    conn.execute("UPDATE hindsight_operations SET lifecycle_position=?, lifecycle_boot=?,"
                 " lifecycle_legacy=0 WHERE operation_id=?",
                 (position(conn), boot_identity(), operation_id))


def confirm(conn: sqlite3.Connection, now: str) -> None:
    """Record, once, that the process of the latest identified start answered healthy.  A start an
    earlier build recorded has no ``begun`` row: it can be in force, and it proves no restart."""
    row = conn.execute("SELECT start_id FROM hindsight_service_events WHERE event IN (?,?)"
                       " ORDER BY id DESC LIMIT 1", IDENTIFIED).fetchone()
    if row is None or row[0] is None or conn.execute(
            "SELECT 1 FROM hindsight_service_events WHERE event=? AND start_id=?",
            (CONFIRMED, row[0])).fetchone():
        return
    record(conn, now, CONFIRMED, "the process started answers healthy", row[0])


def note_adoption(conn: sqlite3.Connection, now: str, detail: str) -> None:
    """Record that a server Olo did not identify answered, unless the latest lifecycle record says
    so already for this boot."""
    row = conn.execute(f"SELECT event, boot FROM hindsight_service_events WHERE event IN"
                       f" ({','.join('?' * len(_LIFECYCLE))}) ORDER BY id DESC LIMIT 1",
                       _LIFECYCLE).fetchone()
    if row is None or tuple(row) != (ADOPTED, boot_identity()):
        record(conn, now, ADOPTED, detail)


def started_since(conn: sqlite3.Connection, since: Optional[int]) -> bool:
    """Whether Olo's supervisor started Hindsight after position *since* (None: ever)."""
    return conn.execute("SELECT 1 FROM hindsight_service_events WHERE event IN (?,?) AND id > ?",
                        (*IDENTIFIED, since or 0)).fetchone() is not None


# ── What it settles ───────────────────────────────────────────────────────────

class Stamp(NamedTuple):
    """Where an operation's cancellation or failure stands in the record (``STAMP_COLUMNS``)."""
    position: Optional[int]
    boot: Optional[str]
    legacy: int
    at: str


@dataclass(frozen=True)
class _Entry:
    """What served from *position* on: a process Olo identified, none, or one it cannot name."""
    position: int
    kind: str                                # BEGUN (an identified start) | STOPPED | ADOPTED
    at: str
    confirmed: Optional[int] = None


def _entries(rows: list[tuple]) -> Iterator[_Entry]:
    identified = {r[3] for r in rows if r[2] in IDENTIFIED}
    confirmed = {r[3]: r[0] for r in rows if r[2] == CONFIRMED}
    for at_position, at, event, start, _boot in rows:
        if event == BEGUN:
            known = at_position in identified
            yield _Entry(at_position, BEGUN if known else ADOPTED, at,
                         confirmed.get(at_position) if known else None)
        elif event in IDENTIFIED and start is None:
            yield _Entry(at_position, BEGUN, at)       # an earlier build's start
        elif event in (STOPPED, ADOPTED):
            yield _Entry(at_position, event, at)


def _instant(value: str) -> Optional[datetime]:
    try:
        found = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


_SUPERVISOR = ("a Hindsight restart by Olo's supervisor (`hermes olo hindsight stop`, then `start`)"
               " is confirmed")


class History:
    """The lifecycle record as it stands, read once; an unreadable one settles nothing."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        try:
            self._rows = [tuple(r) for r in conn.execute(
                "SELECT id, at, event, start_id, boot FROM hindsight_service_events WHERE event IN"
                f" ({','.join('?' * len(_LIFECYCLE))}) ORDER BY id", _LIFECYCLE)]
        except sqlite3.OperationalError:
            self._rows = []
        self._entries = list(_entries(self._rows))

    def settled(self, s: Stamp) -> bool:
        return self._host_restarted(s) or self._supervisor_restarted(s)

    def route(self, s: Stamp) -> str:
        """What an unsettled operation waits for, to follow "until": it names a supervisor restart
        only where one can release it."""
        why = self._unprovable(s) or self._adoption(s, None)
        if why is None:
            return _SUPERVISOR
        if s.boot is None or boot_identity() is None:
            return ("something other than a restart settles it: no Hindsight restart can, because"
                    f" {why}, and this host gives no boot identity to show its own restart by")
        return ("the host has restarted and Olo's supervisor has started Hindsight again: no"
                f" Hindsight restart alone can release it, because {why}")

    def _host_restarted(self, s: Stamp) -> bool:
        return s.position is not None and s.boot is not None and any(
            r[0] > s.position and r[4] is not None and r[4] != s.boot for r in self._rows)

    def _supervisor_restarted(self, s: Stamp) -> bool:
        if self._unprovable(s) is not None:
            return False
        proofs = [e.confirmed for e in self._entries
                  if e.position > s.position and e.confirmed is not None]
        return bool(proofs) and self._adoption(s, min(proofs)) is None

    def _in_force(self, s: Stamp) -> Optional[_Entry]:
        return next((e for e in reversed(self._entries) if e.position <= s.position), None)

    def _unprovable(self, s: Stamp) -> Optional[str]:
        """Why the process that may run the operation was never one Olo identified, or None."""
        if s.position is None:
            return "its place in the supervisor's record is unknown"
        force = self._in_force(s)
        if force is None:
            return "Olo's supervisor had started no server when it was recorded"
        if force.kind == STOPPED:
            return "Olo's supervisor had stopped its server when it was recorded"
        if force.kind == ADOPTED:
            return "a server Olo did not identify was the last on record when it was recorded"
        if s.legacy:
            first = next(_instant(e.at) for e in self._entries if e.kind == BEGUN)
            when = _instant(s.at)
            if first is None or when is None or when <= first:
                return ("it was recorded before Olo kept the order of its records, and not after"
                        " the first start on record")
        return None

    def _adoption(self, s: Stamp, until: Optional[int]) -> Optional[str]:
        """Why a server Olo did not identify may run the operation, up to position *until*."""
        since = 0 if s.legacy else self._in_force(s).position
        if not any(e.kind == ADOPTED and e.position >= since
                   and (until is None or e.position <= until) for e in self._entries):
            return None
        return ("it was recorded before Olo kept the order of its records, and a server Olo did"
                " not identify is on record" if s.legacy else
                "a server Olo did not identify has answered, or may have run, since the start it"
                " was recorded under")
