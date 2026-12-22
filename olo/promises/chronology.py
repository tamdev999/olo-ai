"""olo/promises/chronology.py — message-time order, and a commitment's state as its messages
support it (Fable's C16, C18, C19.1, C19.6, C20.6).

A message's position is its provider's message time; messages of one instant are ordered by
mailbox and canonical id, so the order is total and the same on every run.

**State is derived (C19.6c).**  Each message's outcome records what it asserts of a commitment:
that it made it, changed it, kept it or took it back.  A commitment's state is its standing
assertions applied in message order, whatever order they were recorded in.  With nothing
standing that made it, there is no state: it is retracted.  As of a message (C19.1, C19.6e) the
state is the same computation over the assertions of earlier messages alone.  Versions are
written from this and never read for it.

**Only what is supported counts (C20.6).**  An assertion whose message is no longer the
business's, or no longer addressed to the counterparty, is left out of both from the moment the
records say so, before any outcome takes it back.
"""
from __future__ import annotations

import dataclasses
import functools
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Optional

from olo.memory.business_commitments import (
    RETRACTED,
    CommitmentState,
    CommitmentVersion,
    current_commitment,
    supports,
)
from olo.promises.records import (
    CREATE,
    FULFIL,
    UPDATE,
    WITHDRAW,
    Assertion,
    asserted_by,
    standing_on,
)

__all__ = [
    "Chronicle",
    "Position",
    "Standing",
    "chronicles",
    "content_handle",
    "position",
    "sourced_contacts",
]


@dataclass(frozen=True, order=True)
class Position:
    at: str
    source: str
    canonical: str

    @property
    def signal(self) -> tuple[str, str]:
        return self.source, self.canonical


#: A signal with no stored record: before every message.
_UNPLACED = Position("", "", "")


def position(conn: sqlite3.Connection, source: str, canonical: str) -> Position:
    from olo.canonical import representation
    rep = representation(conn, source, canonical)
    if rep is None:
        return _UNPLACED
    (occurred,) = conn.execute("SELECT occurred_at FROM signals WHERE source=? AND"
                               " external_id=?", (source, rep[1])).fetchone()
    moment = datetime.fromisoformat(occurred)
    moment = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    return Position(moment.astimezone(UTC).isoformat(timespec="microseconds"), source, canonical)


def content_handle(at: Position) -> str:
    """The handle of the message's content: the only representation the writer runs on (C6)."""
    from olo.canonical import CONTENT_PREFIX
    from olo.signals import signal_handle
    return signal_handle(at.source, CONTENT_PREFIX + at.canonical)


@dataclass(frozen=True)
class Standing:
    """A standing assertion, placed by its message."""
    at: Position
    assertion: Assertion
    #: A reader may be given its words: no purge withholds them (A35).
    readable: bool = True


_STATUS = {FULFIL: "fulfilled", WITHDRAW: "withdrawn"}


def _state(assertions: Iterable[Standing]) -> Optional[CommitmentState]:
    """The assertions applied in order; None while none of them made the commitment."""
    state: Optional[CommitmentState] = None
    for s in assertions:
        a = s.assertion
        if a.effect == CREATE or (a.effect == UPDATE and state is not None):
            state = CommitmentState(a.promise, a.due_at, "open")
        elif state is not None:
            state = dataclasses.replace(state, status=_STATUS[a.effect])
    return state


@dataclass(frozen=True)
class Chronicle:
    """One commitment: its current version, and what stands for it, in message order."""
    current: CommitmentVersion
    standing: tuple[Standing, ...]

    @property
    def retracted(self) -> bool:
        return self.current.status == RETRACTED

    @property
    def state(self) -> Optional[CommitmentState]:
        """What the standing assertions make of it; None: nothing made it (retracted)."""
        return _state(self.standing)

    def before(self, at: Position) -> Optional[CommitmentState]:
        """The state as of *at*: from earlier messages only."""
        return _state(s for s in self.standing if s.at < at)

    def through(self, at: Position) -> Optional[CommitmentState]:
        """The state the message at *at* leaves: what the next message finds."""
        return _state(s for s in self.standing if s.at <= at)

    def wording(self, at: Position, through: bool = False) -> str:
        """A35: the promise as the message at *at* finds it (*through*: leaves it), in the words of
        the standing assertion that set it, or the fixed form when a purge withholds those: never
        an earlier one's."""
        from olo.purges import WITHHELD_COMMITMENT
        setting = [s for s in self.standing if s.assertion.promise is not None
                   and (s.at < at or (through and s.at == at))][-1]
        return setting.assertion.promise if setting.readable else WITHHELD_COMMITMENT

    def own(self, at: Position) -> Optional[Assertion]:
        """What the message at *at* asserts of it."""
        return next((s.assertion for s in self.standing if s.at == at), None)

    def asserting(self, at: Position, assertion: Optional[Assertion]) -> Chronicle:
        """The same commitment once the message at *at* asserts *assertion* (None: nothing)
        instead of what it asserted before."""
        others = [s for s in self.standing if s.at != at]
        mine = [] if assertion is None else [Standing(at, assertion)]
        return dataclasses.replace(self, standing=_ordered(others + mine))


def _ordered(standing: list[Standing]) -> tuple[Standing, ...]:
    return tuple(sorted(standing, key=lambda s: s.at))


def chronicles(conn: sqlite3.Connection, contact_id: str,
               of: Optional[tuple[str, str]] = None) -> dict[str, Chronicle]:
    """Every commitment to *contact_id*, by its id, with the assertions on it that are supported
    now.  *of*: the signal being run, whose own are kept either way, so that taking them back
    shows what that changes."""
    from olo.purges import PROMISES, Text, withheld

    @functools.cache
    def readable(worded_by: Optional[int]) -> bool:
        return worded_by is None or not withheld(conn, (Text(PROMISES, (worded_by,)),))

    @functools.cache
    def placed(source: str, canonical: str) -> Optional[Position]:
        counts = (source, canonical) == of or supports(conn, source, canonical, contact_id)
        return position(conn, source, canonical) if counts else None

    return {cid: Chronicle(current_commitment(conn, cid), _ordered(
        [Standing(at, a, readable(a.worded_by)) for source, canonical, a in standing_on(conn, cid)
         if (at := placed(source, canonical)) is not None]))
        for (cid,) in conn.execute("SELECT id FROM business_commitments WHERE contact_id=?"
                                   " ORDER BY id", (contact_id,)).fetchall()}


def sourced_contacts(conn: sqlite3.Connection, source: str, canonical: str) -> frozenset[str]:
    """The counterparties with a commitment, not retracted, among this signal's standing
    assertions (C7, C17)."""
    return frozenset(contact for contact, cid in asserted_by(conn, source, canonical)
                     if current_commitment(conn, cid).status != RETRACTED)
