"""olo/work/turns.py — what a pass attempts next (Fable's A57.1–A57.7).

**Pieces.**  Everything owed that may be attempted, each on its present basis: a statement, a
signal's decision, a signal's commitments.  Fresh work goes by message time, a decision before the
commitments that rest on it.  C14, C18, A44 and T5 are kept where each is done: what they hold back
is not attempted, and is offered again once released.

**Turns.**  A retry follows every ``FRESH_PER_RETRY`` attempts at fresh work, counted across passes
in the attempts' own record.  So neither kind waits for the other to run out, even where the time
or the day's budget covers one attempt a pass.  Retries go least recently attempted first and stop
at their ceiling of the pass's time.

**Once something has failed in the pass,** fresh work that has never failed on its basis goes before
what has (A57.6.4), least recently attempted first.  So whatever can be answered is reached, by a
few pieces a pass, and its answer says whose failures the others were.

**What has failed before is asked again only while its part of the day's budget lasts** (A57.7),
whether the failure is known to be its own or not.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Optional

from olo import attempts
from olo.attempts import COMMITMENTS, DECISION, FRESH, RETRY, STATEMENT, Record, Work

__all__ = ["FRESH_PER_RETRY", "Piece", "Turns", "commitments_of", "pieces"]

FRESH_PER_RETRY = 3
_RANK = {STATEMENT: 0, DECISION: 1, COMMITMENTS: 2}


@dataclass(frozen=True)
class Piece:
    work: Work
    #: Its place among fresh work: the message's position, then the task's rank.
    order: tuple
    #: No model is needed: a rule settles it.
    by_rule: bool
    seen: Record

    @property
    def signal(self) -> tuple[str, str]:
        return self.work.source, self.work.subject

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.work.task, *self.signal)


def _piece(conn: sqlite3.Connection, work: Work, signal: tuple[str, str], by_rule: bool) -> Piece:
    from olo.promises.chronology import position
    at = position(conn, *signal)
    return Piece(work, (at.at, at.source, at.canonical, _RANK[work.task]), by_rule,
                 Record() if by_rule else attempts.record(conn, work))


def _decision(conn: sqlite3.Connection, signal: tuple[str, str]) -> Piece:
    from olo.boundary import historical
    from olo.canonical import basis
    from olo.discovery import decision_owed
    why = decision_owed(conn, *signal)
    return _piece(conn, Work(DECISION, *signal, attempts.digest(why, basis(conn, *signal))), signal,
                  historical(conn, *signal))


def commitments_of(conn: sqlite3.Connection, signal: tuple[str, str]) -> Optional[Piece]:
    """The run the signal's commitment writer owes, or None."""
    from olo.promises import due
    owed = due(conn, *signal)
    if owed is None:
        return None
    return _piece(conn, Work(COMMITMENTS, *signal, attempts.digest(owed.kind, owed.seq, owed.cause)),
                  signal, owed.by_rule)


def _statement(conn: sqlite3.Connection, item_id: str, now: str) -> Piece:
    from olo.discovery.items import current
    from olo.discovery.passes import restatable
    item = current(conn, item_id)
    return _piece(conn, Work(STATEMENT, "", item_id, attempts.digest(item.version)),
                  (item.opened_source, item.opened_canonical), not restatable(conn, item_id, now))


def pieces(conn: sqlite3.Connection, now: str) -> list[Piece]:
    """Everything owed, by message time."""
    from olo.promises import owed_signals
    from olo.work.owed import owed, unstated_items
    found = [_statement(conn, item, now) for item in unstated_items(conn)]
    found += [_decision(conn, signal) for signal in owed(conn)]
    found += [p for s in owed_signals(conn) if (p := commitments_of(conn, s)) is not None]
    return sorted(found, key=lambda p: p.order)


@dataclass
class Turns:
    """One round's pieces, and whose turn it is."""
    fresh: list[Piece]
    retries: list[Piece]
    #: Attempts at fresh work since the last retry, across passes.
    since: int
    #: Something has failed in this pass.
    stumbled: bool

    @classmethod
    def of(cls, conn: sqlite3.Connection, found: list[Piece], stumbled: bool) -> Turns:
        return cls([p for p in found if not p.seen.failed],
                   sorted((p for p in found if p.seen.failed), key=lambda p: p.seen.last),
                   attempts.fresh_since_retry(conn), stumbled)

    def next(self, may_ask: bool, may_retry: bool,
             may_repeat: bool) -> Optional[tuple[Piece, str]]:
        """The next piece and the share it is of.  *may_ask*: a model may still be asked;
        *may_retry*: retries have time left; *may_repeat*: what failed before has budget left."""
        fresh = [p for p in self.fresh if p.by_rule or (
            may_ask and (may_repeat or not p.seen.attempts))]
        if self.retries and may_ask and may_retry and may_repeat and (
                self.since >= FRESH_PER_RETRY or not fresh):
            return self.retries.pop(0), RETRY
        if not fresh:
            return None
        chosen = min(fresh, key=lambda p: p.seen.last if p.seen.unattributed else 0) \
            if self.stumbled else fresh[0]
        self.fresh.remove(chosen)
        return chosen, FRESH

    @property
    def repeats(self) -> bool:
        """Something left has failed before."""
        return any(p.seen.attempts for p in (*self.fresh, *self.retries))

    def then(self, piece: Piece) -> None:
        """What *piece* has just made owed, next."""
        self.fresh.insert(0, piece)

    def attempted(self, share: str) -> None:
        self.since = 0 if share == RETRY else self.since + 1
