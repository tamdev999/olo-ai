"""olo/clock/unread.py — what Olo has not finished reading, which holds the clock (Fable's A44,
A44.1).

To fire says that nothing has changed.  Olo does not know that while a message of the counterparty
is unread: it may show the promise kept.  So while an *observed* signal of theirs is owed a
decision or a commitment outcome, or still waits for what a decision needs, nothing concerning
them fires and no due signal is decided.

* **Observed.**  One that records what a source reported.  A due signal records nothing new, so it
  never holds anything (A44.1).
* **Released** when the outcome is recorded, when the signal's wait has ended unresolved (A8), or
  when the owner purged it.  Holding loses nothing: what is held is found again by a later scan.
* **Whatever source it is of.**  One the owner has not activated is unread too: nothing on it is
  decided until they do, and health names the source.
"""
from __future__ import annotations

import sqlite3
from typing import Optional

__all__ = ["across", "holders", "later", "unread", "unread_across"]

Signal = tuple[str, str]
_CONTACT = "contact:"


def _waits(conn: sqlite3.Connection, source: str, canonical: str) -> bool:
    from olo.canonical import Waiting, basis, direction
    from olo.promises.order import SENT
    from olo.waits.missing import content_missing
    if isinstance(basis(conn, source, canonical), Waiting):
        return True
    # What the business wrote is still to be read for its commitments, whatever was decided on
    # its metadata (C14); a received message asserts none.
    return (direction(conn, source, canonical)[0] == SENT
            and content_missing(conn, source, canonical))


def unread(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[str]:
    """Why Olo has not finished reading this signal, or None: it has, it never will (A8, A23), or
    it is a due signal."""
    from olo.canonical import identity_status
    from olo.clock.firings import concerns
    from olo.discovery.passes import decision_owed
    from olo.promises.order import due
    from olo.purges import purged
    from olo.waits.missing import content_missing
    from olo.waits.records import AUDIENCE, CONTENT, unresolved
    if concerns(conn, source, canonical) or purged(conn, source, canonical):
        return None
    if content_missing(conn, source, canonical) and unresolved(conn, source, canonical, CONTENT):
        return None
    status = identity_status(conn, source, canonical)
    if status == "ambiguous" and unresolved(conn, source, canonical, AUDIENCE):
        return None
    if status in ("pending", "failed") or _waits(conn, source, canonical):
        return "waits for what a decision needs"
    if decision_owed(conn, source, canonical):
        return "is owed a decision"
    if due(conn, source, canonical) is not None:
        return "is owed its commitment outcome"
    return None


def _signals_of(conn: sqlite3.Connection, member: str) -> list[Signal]:
    """Every signal Olo holds for *member* (``contact:<id>`` or ``address:<email>``): one whose
    addresses name them, settled or not, or that asserts something of a commitment to them."""
    from olo.promises.order import signals_with
    from olo.waits.gaps import messages_of
    found = set(messages_of(conn, member))
    if member.startswith(_CONTACT):
        found |= {at.signal for at in signals_with(conn, frozenset({member[len(_CONTACT):]}))}
    return sorted(found)


def holders(conn: sqlite3.Connection, member: str) -> list[Signal]:
    """The unread signals that hold the clock for *member*."""
    return [s for s in _signals_of(conn, member) if unread(conn, *s)]


# ── Attribution (A20) ────────────────────────────────────────────────────────

def _read_after(conn: sqlite3.Connection, signal: Signal, at: str) -> bool:
    """Whether some step that finishes reading *signal* was recorded after *at*."""
    from olo.purges import purged
    steps = [r[0] for r in conn.execute(
        "SELECT MAX(decided_at) FROM processed_signals WHERE source=? AND canonical_id=? UNION ALL"
        " SELECT MAX(written_at) FROM commitment_outcomes WHERE source=? AND canonical_id=?"
        " UNION ALL SELECT MAX(e.at) FROM information_wait_events e JOIN information_waits w ON"
        " w.id=e.wait_id WHERE w.source=? AND w.canonical_id=?",
        (*signal, *signal, *signal))]
    if purged(conn, *signal):
        steps += [r[0] for r in conn.execute(
            "SELECT MAX(at) FROM audit_events WHERE action='content.purged'")]
    return any(step and later(step, at) for step in steps)


def later(a: str, b: str) -> bool:
    from olo.clock.firings import instant
    return instant(a) > instant(b)


def across(conn: sqlite3.Connection, signal: Signal, at: str) -> bool:
    """Whether this signal may have been unread at the instant *at*: held before it, and read,
    given up or purged only after it.  It may overstate and never understates."""
    from olo.canonical import records
    from olo.clock.firings import KIND
    ids = [r[0] for r in records(conn, *signal).values()]
    (since,) = conn.execute(
        "SELECT MIN(ingested_at) FROM signals WHERE source=? AND kind<>? AND external_id IN"
        f" ({','.join('?' * len(ids))})", (signal[0], KIND, *ids)).fetchone()
    return bool(since) and not later(since, at) and _read_after(conn, signal, at)


def unread_across(conn: sqlite3.Connection, member: str, at: str) -> bool:
    """``across`` for some signal of *member*'s."""
    return any(across(conn, signal, at) for signal in _signals_of(conn, member))
