"""olo/boundary.py — where the history of a source ends and its work begins (Fable's A1–A3, A5, A6;
specification §6, The activation boundary).

* **A record (A1).**  ``source_activations`` holds, per source, the instant from which its
  signals may become work, with the owner who approved it.  It is append-only: moving a
  boundary is a new approved version, and the newest is in force.  Only the bound owner
  identity approves one (olo.memory.vault); any other approval is refused.  No source's
  boundary is earlier than that of the source the business activated first.
* **Not activated.**  A source with no approved boundary has no activation: discovery decides
  nothing on its signals, with or without a model, until the owner approves one (``activated``).
* **Historical (A2).**  A signal is historical while its message time — the time its place in
  the order of messages is taken from (C14), never its arrival — precedes its source's boundary.
  One whose message time the provider did not state is never historical (I3): it is asked.
  This is computed whenever it matters and stored nowhere, so a moved boundary needs no update
  of any signal.
* **The work question is not asked of history (A3).**  Discovery records ``NOT_ASKED`` for a
  historical signal (olo.discovery.passes); this module only says which signals those are.
* **Due before activation (A6).**  ``reached`` says whether an instant is at or after a source's
  boundary: what the clock's eligibility rule asks of the assertion that states a due time
  (olo.memory.business_commitments.due_commitments).
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Optional

__all__ = [
    "NOT_ASKED",
    "PRECEDES",
    "Activation",
    "ActivationRefused",
    "activated",
    "adopt",
    "approve",
    "boundary",
    "historical",
    "history",
    "in_business",
    "message_time",
    "reached",
]

#: The decision recorded for a historical signal, and its reason (A3).
NOT_ASKED = "not_asked"
PRECEDES = "not asked: precedes the boundary"

_DDL = """CREATE TABLE IF NOT EXISTS source_activations (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    source       TEXT NOT NULL,
    version      INTEGER NOT NULL,
    boundary     TEXT NOT NULL,
    approved_by  TEXT NOT NULL CHECK (trim(approved_by) <> ''),
    approval     TEXT NOT NULL CHECK (trim(approval) <> ''),
    approved_at  TEXT NOT NULL,
    UNIQUE (source, version)
)"""


class ActivationRefused(ValueError):
    """A boundary was refused; nothing was written."""


@dataclass(frozen=True)
class Activation:
    source: str
    version: int
    boundary: str
    approved_by: str
    approval: str
    approved_at: str


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    conn.execute(_DDL)
    for op in ("UPDATE", "DELETE"):
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS source_activations_no_{op.lower()} BEFORE {op} ON"
            " source_activations BEGIN SELECT RAISE(ABORT, 'source_activations is append-only');"
            " END")


def _utc(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(UTC)


# ── The record ───────────────────────────────────────────────────────────────

def history(conn: sqlite3.Connection, source: str) -> list[Activation]:
    """Every approved version of *source*'s boundary, oldest first."""
    return [Activation(*tuple(r)) for r in conn.execute(
        "SELECT source, version, boundary, approved_by, approval, approved_at FROM"
        " source_activations WHERE source=? ORDER BY version", (source,))]


def activated(conn: sqlite3.Connection, source: str) -> Optional[Activation]:
    """*source*'s boundary in force, or None: the owner has not activated it."""
    found = history(conn, source)
    return found[-1] if found else None


def in_business(conn: sqlite3.Connection) -> bool:
    """The owner has activated some source.  Until then nothing is meant to be decided or asked for
    again, neither is worth anyone's attention, and what is unread is no gap."""
    return conn.execute("SELECT 1 FROM source_activations LIMIT 1").fetchone() is not None


def boundary(conn: sqlite3.Connection, source: str) -> Optional[datetime]:
    now = activated(conn, source)
    return _utc(now.boundary) if now else None


def _order(conn: sqlite3.Connection, source: str, at: datetime) -> None:
    """A1: no source's boundary precedes that of the business's first source."""
    row = conn.execute("SELECT source FROM source_activations ORDER BY id LIMIT 1").fetchone()
    first = row[0] if row else source
    if source != first:
        if at < boundary(conn, first):
            raise ActivationRefused("a source's boundary is never earlier than the business's"
                                    f" first ({first})")
        return
    others = [r[0] for r in conn.execute(
        "SELECT DISTINCT source FROM source_activations WHERE source<>?", (source,))]
    early = sorted(s for s in others if boundary(conn, s) < at)
    if early:
        raise ActivationRefused("the business's first boundary would be later than that of "
                                + ", ".join(early) + ": move those first")


def approve(conn: sqlite3.Connection, source: str, at: str, *, approved_by: str, approval: str,
            now: str) -> Activation:
    """Record *at* as *source*'s boundary, as the owner approved it: the first version activates
    the source, a later one moves its boundary.  Moving it closes no work, and opens none by
    itself: signals that now fall after it owe the work question in the ordinary way.
    ``ActivationRefused``, writing nothing, without the owner's approval."""
    from olo.memory.schema import checked_instant, write_transaction
    from olo.memory.vault import VaultRefused, owner_approval
    if not source.strip() or not checked_instant(at) or not checked_instant(now):
        raise ActivationRefused("a boundary names its source and an ISO-8601 instant with its"
                                " offset")
    moment = _utc(at).isoformat()
    with write_transaction(conn, "source_activation"):
        try:
            owner = owner_approval(conn, approved_by, approval)
        except VaultRefused as exc:
            raise ActivationRefused(str(exc)) from None
        current = activated(conn, source)
        if current is not None and current.boundary == moment:
            return current
        _order(conn, source, _utc(at))
        conn.execute("INSERT INTO source_activations (source, version, boundary, approved_by,"
                     " approval, approved_at) VALUES (?,?,?,?,?,?)",
                     (source, current.version + 1 if current else 1, moment, owner,
                      approval.strip(), now))
    return activated(conn, source)


# ── Historical signals ───────────────────────────────────────────────────────

_EPOCH = datetime.fromtimestamp(0, UTC)


def _stated(kind: str, payload: dict, at: datetime) -> bool:
    """Whether the provider stated the record's time.  Without one the adapter stores the time
    it read the record (marked ``time_stated``; a Calendar revision's is its ``updated``), or,
    in records from before that mark, the epoch."""
    from olo.participants import CALENDAR_KINDS
    if payload.get("time_stated") is False or at <= _EPOCH:
        return False
    return kind not in CALENDAR_KINDS or bool(payload.get("updated"))


def message_time(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[datetime]:
    """The signal's message time (its representation's, as C14 orders by), or None: the
    provider stated none, or nothing is stored."""
    from olo.canonical import representation
    rep = representation(conn, source, canonical)
    if rep is None:
        return None
    kind, occurred, raw = conn.execute(
        "SELECT kind, occurred_at, payload FROM signals WHERE source=? AND external_id=?",
        (source, rep[1])).fetchone()
    payload = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
    at = _utc(occurred)
    return at if _stated(kind, payload, at) else None


def historical(conn: sqlite3.Connection, source: str, canonical: str) -> bool:
    """A2: the signal's message time precedes its source's boundary."""
    limit = boundary(conn, source)
    if limit is None:
        return False
    at = message_time(conn, source, canonical)
    return at is not None and at < limit


def reached(conn: sqlite3.Connection, source: str, at: str) -> bool:
    """Whether *at* is at or after *source*'s boundary (A6); False while it has none."""
    limit = boundary(conn, source)
    return limit is not None and _utc(at) >= limit
