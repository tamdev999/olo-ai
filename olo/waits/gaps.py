"""olo/waits/gaps.py — the gap in a counterparty's record (A10–A13, A17, A44.2).

While a message that involves someone waits for information, or never got it, their record has a
**gap** at that message's position.  It is a current fact, read from the records and stored
nowhere: it begins when the information is found missing and ends only under A9, when it has
arrived and what it changed has been decided, written and replayed.

* **What an unactivated source holds is one too (A44.2).**  Nothing on such a source is read until
  the owner activates it, so its messages hold no one's clock.  Those with a counterparty are one
  gap in their record for each such source, at the latest of them, with how many there are.  It
  begins once the owner has activated some source, before which nothing is decided at all, and ends
  when its own is activated: what is then owed holds the clock like any other.
* **It is not "unsettled" (A11).**  Their commitments stay visible, replays run, and a due
  commitment stays due.
* **Each reader of their record is told (A12)**: their own matching pass and discovery pass (its
  triage request alone: Jev is never shown a gap, A21), their timeline, their recall, and
  health.  A model is given a typed fact (``GapFact``) — an opaque
  reference, when the message was sent, and what kind of information is missing — and nothing
  of the message itself.
* **No one concludes absence across it (A13).**  Discovery enforces that when it combines the
  passes' answers (olo.discovery.passes), and the commitment writer records a reference to a
  promise it has no record of as just that (olo.promises).
* **It is private (A17).**  A gap is given only to the pass of a party it concerns
  (olo.waits.missing.involved).  The shared pass and everyone else's are told nothing, not even
  that there is one.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Optional

from olo.waits.missing import Missing, involved, missing, reference
from olo.waits.records import (
    ARRIVED,
    AUDIENCE,
    CONTENT,
    PROMISEE,
    UNRESOLVED,
    WAITING,
    waits,
)

if TYPE_CHECKING:
    from olo.promises.chronology import Position

__all__ = ["Gap", "GapFact", "find", "finished", "gap_facts", "gaps_of", "standing"]

#: Not missing, but not read: its source is not activated.  It is waited for by no wait.
READING, UNREAD = "reading", "unread"
#: What is missing, as a reader is told it.
WORDS = {CONTENT: "what it says", AUDIENCE: "who it was from or to",
         PROMISEE: "who a promise in it was made to", READING: "what it says: it has not been read"}


@dataclass(frozen=True, order=True)
class Gap:
    #: The message's time, as messages are ordered (olo.promises.chronology).
    at: str
    ref: str
    missing: Missing
    #: ``waiting``, ``unresolved``, ``arrived`` (here, and not yet settled) or ``unread``.
    state: str
    #: Earlier messages of the same source that are unread with it.
    more: int = 0

    @property
    def words(self) -> str:
        said = WORDS[self.missing.what]
        return f"{said}, like {self.more} before it" if self.more else said


@dataclass(frozen=True)
class GapFact:
    """What a model is told: an earlier message with this person could not be read in full."""
    ref: str
    sent: str
    missing: str


def finished(conn: sqlite3.Connection, source: str, canonical: str) -> bool:
    """A9: the message is decided as it now is, its own writer owes nothing, and every replay it
    caused has run."""
    from olo.discovery.passes import decision_owed
    from olo.promises.order import due, latest_decision
    if (latest_decision(conn, source, canonical) is None
            or decision_owed(conn, source, canonical)
            or due(conn, source, canonical) is not None):
        return False
    return conn.execute(
        "SELECT 1 FROM commitment_replays r JOIN commitment_outcomes o ON o.id=r.trigger_outcome"
        " WHERE o.source=? AND o.canonical_id=? AND NOT EXISTS (SELECT 1 FROM"
        " commitment_replays_settled s WHERE s.trigger_outcome=r.trigger_outcome AND"
        " s.source=r.source AND s.canonical_id=r.canonical_id AND s.contact_id=r.contact_id)"
        " LIMIT 1", (source, canonical)).fetchone() is None


def standing(conn: sqlite3.Connection, source: str, canonical: str) -> tuple[Gap, ...]:
    """The gaps this message leaves now, whoever they concern."""
    from olo.participants import _has_table
    from olo.promises.chronology import position
    recorded = waits(conn, source, canonical) if _has_table(conn, "information_waits") else []
    states = {m: WAITING for m in missing(conn, source, canonical)}
    for w in recorded:
        m = Missing(w.source, w.canonical, w.missing, w.subject)
        if m in states and w.state == UNRESOLVED:
            states[m] = UNRESOLVED
        elif m not in states and w.state in (WAITING, UNRESOLVED, ARRIVED) and not finished(
                conn, source, canonical):
            states[m] = ARRIVED
    if not states:
        return ()
    at = position(conn, source, canonical).at
    return tuple(sorted(Gap(at, reference(m), m, s) for m, s in states.items()))


def messages_of(conn: sqlite3.Connection, member: str) -> list[tuple[str, str]]:
    """Every canonical signal whose recorded addresses name *member*."""
    from olo.canonical import canonical_of
    kind, _, who = member.partition(":")
    where = "email=?" if kind == "address" else "contact_id=? OR decided_contact_id=?"
    found = {(source, canonical) for source, sid in conn.execute(
        f"SELECT DISTINCT source, signal_id FROM signal_addresses WHERE {where}",
        (who,) if kind == "address" else (who, who)).fetchall()
        if (canonical := canonical_of(conn, source, sid)) is not None}
    return sorted(found)


def _unactivated(conn: sqlite3.Connection) -> frozenset[str]:
    """Sources the owner has left unactivated; none until they have activated one, since nothing is
    decided before that and no one could rest on what is unread."""
    from olo.boundary import activated, in_business
    if not in_business(conn):
        return frozenset()
    return frozenset(source for (source,) in conn.execute("SELECT DISTINCT source FROM signals")
                     if activated(conn, source) is None)


def _not_read(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[Gap]:
    """A44.2: the gap a message of an unactivated source is while no one has read it.  One whose
    content is missing is a gap already."""
    from olo.clock.unread import unfinished
    from olo.promises.chronology import position
    m = Missing(source, canonical, READING)
    if (unfinished(conn, source, canonical) is None
            or any(x.what == CONTENT for x in missing(conn, source, canonical))):
        return None
    return Gap(position(conn, source, canonical).at, reference(m), m, UNREAD)


def _unread_gaps(conn: sqlite3.Connection, member: str,
                 messages: list[tuple[str, str]]) -> list[Gap]:
    """One for each unactivated source with unread *messages* that concern *member*."""
    closed = _unactivated(conn)
    unread: dict[str, list[Gap]] = {}
    for source, canonical in messages:
        g = _not_read(conn, source, canonical) if source in closed else None
        if g is not None and member in involved(conn, g.missing):
            unread.setdefault(source, []).append(g)
    return [replace(max(found), more=len(found) - 1) for found in unread.values()]


def gaps_of(conn: sqlite3.Connection, member: str,
            before: Optional[Position] = None) -> tuple[Gap, ...]:
    """Every gap in *member*'s record (``contact:<id>`` or ``address:<email>``), in message
    order; *before*: as of that place in the order of messages (C19.1)."""
    from olo.promises.chronology import position
    messages = [m for m in messages_of(conn, member)
                if before is None or position(conn, *m) < before]
    found = [g for signal in messages for g in standing(conn, *signal)
             if member in involved(conn, g.missing)]
    return tuple(sorted(found + _unread_gaps(conn, member, messages)))


def gap_facts(conn: sqlite3.Connection, gaps: tuple[Gap, ...], now: str) -> tuple[GapFact, ...]:
    """*gaps* as a model is told them, their times in words."""
    from olo.discovery.candidates import words
    return tuple(GapFact(g.ref, words(conn, g.at, now), g.words) for g in gaps)


def find(conn: sqlite3.Connection, ref: str) -> Optional[Gap]:
    """The standing gap *ref* names (the operator's and the privileged reader's way back to the
    message), or None."""
    from olo.canonical import canonical_signals
    closed = _unactivated(conn)
    for signal in canonical_signals(conn):
        unread = _not_read(conn, *signal) if signal[0] in closed else None
        for g in (*standing(conn, *signal), *((unread,) if unread else ())):
            if g.ref == ref:
                return g
    return None
