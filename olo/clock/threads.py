"""olo/clock/threads.py — a conversation whose last message nothing has followed (Fable's A46–A49,
A44.1, A47.1).

**Structure only.**  A thread is the provider's thread within one source.  Code finds its last
message, who wrote it, and how long nothing has followed; any later message in the thread is an
answer.  No wording is read, and nothing here decides that a message needed one: whether silence is
work is the model's, through the candidates and questions of any signal.

**When it fires (A47).**  Once for each last message, ever, when the owner's period for whoever
wrote it has passed (olo.clock.policy) and all of this holds: the message states its time, at or
after the source's boundary and the policy's effective-from; it can be read; its audience is
settled and determined; it is decided, and nothing in the thread is owed a decision or waits;
nothing has been recorded on the item answering it since it was decided; and that item is not
already in hand.  "Since" is Olo's own order of records (``work_decisions``), never a time.  A44
holds it as it holds a commitment's.

**An earlier message that arrives late (A47.1)** holds it only while that message is owed a decision.
The last message is still the last word, so once the earlier one is decided, joining the same item
or not, the silence counts again.

**The due signal** is of the message's source, at its due time, for the message's audience, with no
author.  Its words are code's, made when read: who wrote last and when, and that nothing followed.
They hold nothing of the message, which a request shows only as the earlier message it is, to
whoever may see it.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any, Optional

from olo.clock.firings import KIND, THREAD, Firing, fired, instant
from olo.clock.policy import Timing, timing
from olo.clock.unread import across, holders, later, unread, unread_across

__all__ = ["basis", "due", "participants", "parties", "says", "still"]

#: What is being worked on needs no reminder of its silence.
IN_HAND = ("open", "preparing", "awaiting_approval", "handed_off")


def _handle(source: str, canonical: str) -> str:
    return f"sig:{source}:{canonical}"


# ── The provider's threads ───────────────────────────────────────────────────

def _threads(conn: sqlite3.Connection, source: str, since: str) -> dict[str, list[str]]:
    """Each thread of *source* with a message recorded at or after *since*, and its signals."""
    from olo.canonical import canonical_id
    from olo.store import AUXILIARY_KINDS
    marks = ",".join("?" * len(AUXILIARY_KINDS))
    mail = f"source=? AND kind NOT IN ({marks}) AND json_extract(payload,'$.thread_id')<>''"
    args = (source, *sorted(AUXILIARY_KINDS))
    out: dict[str, dict[str, None]] = {}
    for thread, ext, kind in conn.execute(
            f"SELECT json_extract(payload,'$.thread_id'), external_id, kind FROM signals WHERE {mail}"
            f" AND json_extract(payload,'$.thread_id') IN (SELECT json_extract(payload,"
            f"'$.thread_id') FROM signals WHERE {mail} AND occurred_at>=?) ORDER BY id",
            (*args, *args, since)):
        out.setdefault(str(thread), {})[canonical_id(kind, ext)] = None
    return {thread: list(members) for thread, members in out.items()}


def _thread_of(conn: sqlite3.Connection, source: str, canonical: str) -> list[str]:
    from olo.discovery.candidates import thread_id
    return _threads(conn, source, "").get(thread_id(conn, source, canonical), [])


def _last(conn: sqlite3.Connection, source: str, members: list[str]) -> str:
    from olo.promises.chronology import position
    return max(position(conn, source, c) for c in members).canonical


# ── Eligibility (A47) ────────────────────────────────────────────────────────

def _readable(conn: sqlite3.Connection, source: str, canonical: str) -> bool:
    """Not purged, and lacking nothing: neither waiting nor given up as unresolved (A49)."""
    from olo.discovery.audience import Kind, signal_audience
    from olo.purges import purged
    from olo.waits.missing import missing
    audience = signal_audience(conn, source, canonical)
    return (audience is not None and audience.kind is not Kind.UNDETERMINED
            and not purged(conn, source, canonical) and not missing(conn, source, canonical))


def _waits(conn: sqlite3.Connection, source: str, canonical: str) -> bool:
    """Whether this signal of the thread is owed a decision or still waits for something."""
    from olo.purges import purged
    from olo.waits.missing import missing
    from olo.waits.records import unresolved
    if unread(conn, source, canonical):
        return True
    return not purged(conn, source, canonical) and any(
        not unresolved(conn, source, canonical, m.what, m.subject)
        for m in missing(conn, source, canonical))


def _quiet_since_decided(conn: sqlite3.Connection, source: str, canonical: str,
                         members: list[str]) -> bool:
    """Whether the message, the last of its thread's *members*, is decided, and nothing has been
    recorded on the item answering it since but that thread's earlier messages (A47.1), nor is the
    item in hand.  A decision that recorded no place in the order says nothing about what followed
    it."""
    from olo.discovery.items import answering_item, current, moved_since
    row = conn.execute(
        "SELECT signals_through, item_id, item_version FROM work_decisions WHERE source=? AND"
        " canonical_id=? ORDER BY seq DESC LIMIT 1", (source, canonical)).fetchone()
    if row is None or row[0] is None:
        return False
    item = answering_item(conn, source, canonical)
    earlier = frozenset((source, c) for c in members if c != canonical)
    return item == row[1] and (item is None or not (
        moved_since(conn, item, row[2], earlier) or current(conn, item).status in IN_HAND))


def _due_at(conn: sqlite3.Connection, source: str, canonical: str, policy: Timing,
            now: str) -> Optional[str]:
    """When the message's silence is due, if it is by *now*; None: not, or never."""
    from olo.boundary import message_time, reached
    from olo.canonical import direction
    period = policy.period(direction(conn, source, canonical)[0])
    at = message_time(conn, source, canonical)
    if (period is None or at is None or at < datetime.fromisoformat(policy.effective_from)
            or not reached(conn, source, at.isoformat())
            or at + period > datetime.fromisoformat(now)):
        return None
    return instant((at + period).isoformat())


def _late(conn: sqlite3.Connection, source: str, canonical: str, members: list[str],
          policy: Timing, due_at: str) -> bool:
    """Attribution only (A20): whether any of what makes it eligible may have been established
    after its due time."""
    from olo.boundary import activated
    from olo.canonical import records
    ids = [r[0] for r in records(conn, source, canonical).values()]
    marks = ",".join("?" * len(ids))
    known = [r[0] for r in conn.execute(
        f"SELECT MIN(ingested_at) FROM signals WHERE source=? AND external_id IN ({marks})"
        f" UNION ALL SELECT MAX(updated_at) FROM signal_resolution WHERE source=? AND signal_id IN"
        f" ({marks})", (source, *ids, source, *ids))]
    known += [r[0] for c in members for r in conn.execute(        # each holds it until decided
        "SELECT MAX(decided_at) FROM processed_signals WHERE source=? AND canonical_id=?",
        (source, c))]
    known += [policy.approved_at, activated(conn, source).approved_at]
    return (any(later(at, due_at) for at in known if at)
            or any(across(conn, (source, c), due_at) for c in members)
            or any(unread_across(conn, m, due_at) for m in _everyone(conn, source, canonical)))


def _everyone(conn: sqlite3.Connection, source: str, canonical: str) -> list[str]:
    from olo.discovery.audience import signal_audience
    audience = signal_audience(conn, source, canonical)
    return sorted(audience.everyone) if audience else []


def _firing(conn: sqlite3.Connection, source: str, members: list[str], policy: Timing,
            now: str) -> Optional[Firing]:
    """The firing this thread is due at *now*, or None."""
    canonical = _last(conn, source, members)
    due_at = _due_at(conn, source, canonical, policy, now)
    if (due_at is None or fired(conn, THREAD, _handle(source, canonical))
            or not _readable(conn, source, canonical)
            or any(_waits(conn, source, c) for c in members)
            or not _quiet_since_decided(conn, source, canonical, members)
            or any(holders(conn, m) for m in _everyone(conn, source, canonical))):
        return None
    return Firing(THREAD, _handle(source, canonical), due_at, policy.version, None, source,
                  f"due:thread:{canonical}",
                  _late(conn, source, canonical, members, policy, due_at), now)


def due(conn: sqlite3.Connection, now: str) -> list[Firing]:
    """What is due at *now* and has not fired."""
    out = []
    for (source,) in conn.execute("SELECT DISTINCT source FROM thread_timings ORDER BY source"
                                  ).fetchall():
        policy = timing(conn, source)
        since = instant(policy.effective_from)
        out += [f for members in _threads(conn, source, since).values()
                if (f := _firing(conn, source, members, policy, now)) is not None]
    return out


def still(conn: sqlite3.Connection, now: str, f: Firing) -> Optional[Firing]:
    """*f* as it stands now, or None: it moved on, or another run fired it."""
    source, canonical = f.message
    again = _firing(conn, source, _thread_of(conn, source, canonical), timing(conn, source), now)
    return again if again is not None and again.thing == f.thing else None


# ── The due signal ───────────────────────────────────────────────────────────

def participants(conn: sqlite3.Connection, f: Firing) -> dict[str, str]:
    from olo.canonical import records
    from olo.participants import participants_of
    source, canonical = f.message
    return participants_of(conn, source, next(iter(records(conn, source, canonical).values()))[0])


def parties(conn: sqlite3.Connection, f: Firing) -> frozenset[str]:
    return frozenset(_everyone(conn, *f.message))


def _followed(conn: sqlite3.Connection, f: Firing) -> bool:
    source, canonical = f.message
    return _last(conn, source, _thread_of(conn, source, canonical)) != canonical


def basis(conn: sqlite3.Connection, f: Firing) -> dict[str, Any]:
    return {"message": f.thing, "policy": f.version, "followed": _followed(conn, f)}


def _author(conn: sqlite3.Connection, source: str, canonical: str) -> str:
    """Who wrote the message, as everyone on it saw: never what else Olo knows of them."""
    from olo.canonical import direction
    from olo.discovery.audience import author_address
    if direction(conn, source, canonical)[0] == "sent":
        return "The business"
    return author_address(conn, source, canonical) or "Someone outside the business"


def says(conn: sqlite3.Connection, f: Firing, now: str) -> str:
    from olo.discovery.candidates import words
    from olo.promises.chronology import position
    source, canonical = f.message
    said = (f"{_author(conn, source, canonical)} wrote last in this conversation:"
            f" {words(conn, position(conn, source, canonical).at, now)}.")
    if _followed(conn, f):
        return f"{said} Another message has since been recorded in it."
    return f"{said} Nothing has followed it in the conversation."
