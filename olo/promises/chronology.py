"""olo/promises/chronology.py — message-time order, and a commitment as of a message (Fable's C16,
C18, C19.1).

A message's position is its provider's message time; messages of one instant are ordered by
mailbox and canonical id, so the order is total and the same on every run.  Versions are written
in the order the writer runs, which is not message order when a message arrives late.  So a
commitment's state is read by position: as of a message, it is what the latest *standing*
version from an earlier message says.  A version its source no longer supports is set aside and
stands for nothing (olo.promises.records).
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Optional

from olo.memory.business_commitments import (
    RETRACTED,
    CommitmentState,
    CommitmentVersion,
    commitment_history,
)

__all__ = [
    "Chronicle",
    "Position",
    "chronicles",
    "position",
    "source_signal",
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


#: A source that names no stored signal (a legacy reference): before every message.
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


def source_signal(conn: sqlite3.Connection, handle: str) -> Optional[tuple[str, str]]:
    """The canonical signal a version's source handle names."""
    from olo.canonical import canonical_id
    from olo.store import signal_by_handle
    row = signal_by_handle(conn, handle)
    return (row[1], canonical_id(row[3], row[2])) if row else None


@dataclass(frozen=True)
class _Standing:
    """A version that counts, placed by its source message."""
    at: Position
    version: int
    state: CommitmentState
    source_handle: str


@dataclass(frozen=True)
class Chronicle:
    """One commitment's versions by message time."""
    current: CommitmentVersion
    #: Where the current version's source stands.
    current_at: Position
    standing: tuple[_Standing, ...]

    @property
    def retracted(self) -> bool:
        return self.current.status == RETRACTED

    def before(self, at: Position) -> Optional[CommitmentState]:
        """The state as of *at*: the latest standing version from an earlier message."""
        earlier = [s for s in self.standing if s.at < at]
        return earlier[-1].state if earlier else None

    def own(self, at: Position) -> Optional[CommitmentState]:
        """What the message at *at* last made of it, while that stands."""
        mine = [s for s in self.standing if s.at == at]
        return mine[-1].state if mine else None

    def versions_of(self, at: Position) -> tuple[int, ...]:
        return tuple(s.version for s in self.standing if s.at == at)

    def remaining(self, at: Position) -> Optional[_Standing]:
        """The latest standing version once the message at *at* counts for nothing (C16)."""
        others = [s for s in self.standing if s.at != at]
        return others[-1] if others else None


def _chronicle(conn: sqlite3.Connection, commitment_id: str) -> Chronicle:
    aside = {r[0] for r in conn.execute(
        "SELECT version FROM commitment_set_aside WHERE commitment_id=?", (commitment_id,))}
    places: dict[str, Position] = {}
    history = commitment_history(conn, commitment_id)
    for v in history:
        if v.source_handle not in places:
            found = source_signal(conn, v.source_handle)
            places[v.source_handle] = position(conn, *found) if found else _UNPLACED
    standing = sorted((_Standing(places[v.source_handle], v.version, v.state, v.source_handle)
                       for v in history if v.version not in aside and v.status != RETRACTED),
                      key=lambda s: (s.at, s.version))
    return Chronicle(history[-1], places[history[-1].source_handle], tuple(standing))


def chronicles(conn: sqlite3.Connection, contact_id: str) -> dict[str, Chronicle]:
    """Every commitment to *contact_id*, by its id."""
    return {cid: _chronicle(conn, cid) for (cid,) in conn.execute(
        "SELECT id FROM business_commitments WHERE contact_id=? ORDER BY id",
        (contact_id,)).fetchall()}


def _handles(source: str, canonical: str) -> tuple[str, str]:
    from olo.canonical import CONTENT_PREFIX
    from olo.signals import signal_handle
    return signal_handle(source, canonical), signal_handle(source, CONTENT_PREFIX + canonical)


def sourced_contacts(conn: sqlite3.Connection, source: str, canonical: str, *,
                     standing: bool = True) -> frozenset[str]:
    """Counterparties with a commitment version from this signal (*standing*: one not set
    aside, of a commitment not retracted)."""
    handles = _handles(source, canonical)
    rows = conn.execute(
        "SELECT DISTINCT c.contact_id, c.id FROM business_commitment_versions v JOIN"
        " business_commitments c ON c.id=v.commitment_id WHERE v.source_handle IN (?,?)",
        handles).fetchall()
    if not standing:
        return frozenset(r[0] for r in rows)
    at = position(conn, source, canonical)
    return frozenset(contact for contact, cid in rows
                     if not (found := _chronicle(conn, cid)).retracted and found.versions_of(at))
