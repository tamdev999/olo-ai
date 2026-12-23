"""olo/work/turns.py — what a pass attempts next (Fable's A57.1–A57.8).

**Pieces.**  Everything owed that may be attempted, each on its present basis: a statement, a
signal's decision, a signal's commitments.  Fresh work goes by message time, a decision before the
commitments that rest on it.  C14, C18, A44 and T5 are kept where each is done: what they hold back
is not attempted, and is offered again once released.

**Turns (A57.8).**  What has failed before, whoever's doing that was, takes one turn after every
``FRESH_PER_RETRY`` attempts at fresh work, counted across passes in the attempts' own record, least
recently attempted first.  Where either has nothing to attempt the other takes every turn.  So
neither waits for the other to run out, even where the time or the day's budget covers one attempt
a pass, and a piece no one can answer never takes every pass.

**By kind (A57.6.6).**  Decisions, commitments and statements are asked for in different requests,
so what the service made of one says nothing of another.  Once a kind has a usable answer in the
pass, its pieces whose failure is no one's are fresh work again: that answer will say whose doing it
was.  A kind that got no usable answer ``CONSECUTIVE`` times in a row is not asked for again.

**Ceilings.**  A retry, whose failure was its own, is asked only within its part of the pass's time
and of the day's budget (A57.5, A57.7.1).  Once that part of the budget is spent, what failed for a
cause no one knows is slowed and never stopped (A57.7.2): one piece of a kind, where nothing else of
its kind was asked first, to see whether the service answers; and the rest once it does.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from typing import NamedTuple, Optional

from olo import attempts
from olo.attempts import COMMITMENTS, DECISION, FRESH, RETRY, STATEMENT, Record, Work
from olo.work.settings import CONSECUTIVE

__all__ = ["FRESH_PER_RETRY", "Kinds", "Piece", "Turn", "Turns", "commitments_of", "pieces"]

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


class Turn(NamedTuple):
    piece: Piece
    #: The share of the pass's time it is of.
    share: str
    #: It is the turn of what had failed before.
    repeat: bool


@dataclass
class Kinds:
    """What a pass has learned of the service, by kind of work (A57.6.6)."""
    #: Kinds asked about, those with a usable answer, and those not to be asked about again.
    asked: set[str] = field(default_factory=set)
    answered: set[str] = field(default_factory=set)
    silent: set[str] = field(default_factory=set)
    #: Attempts in a row without a usable answer.
    row: Counter[str] = field(default_factory=Counter)

    def usable(self, task: str) -> None:
        self.answered.add(task)
        self.row[task] = 0

    def unusable(self, task: str) -> None:
        self.row[task] += 1
        if self.row[task] >= CONSECUTIVE:
            self.silent.add(task)


@dataclass
class Turns:
    """One round's pieces, and whose turn it is."""
    #: In message order, after what this round has just made owed.
    left: list[Piece]
    #: Attempts at fresh work since the last turn of what had failed before, across passes.
    since: int
    kinds: Kinds

    @classmethod
    def of(cls, conn: sqlite3.Connection, found: list[Piece], kinds: Kinds) -> Turns:
        return cls(found, attempts.fresh_since_repeat(conn), kinds)

    def _repeats(self, piece: Piece, may_retry: bool, covered: bool) -> Optional[bool]:
        """Whether *piece*, which needs a model, takes the turn of what failed before; None: it is
        not asked now."""
        task, seen = piece.work.task, piece.seen
        if task in self.kinds.silent:
            return None
        if seen.failed:
            return True if may_retry and covered else None
        if not seen.attempts or task in self.kinds.answered:
            return False
        return True if covered or task not in self.kinds.asked else None

    def next(self, may_ask: bool, may_retry: bool, covered: bool) -> Optional[Turn]:
        """What to do next.  *may_ask*: a model may still be asked; *may_retry*: retries have time
        left; *covered*: what failed before has budget left."""
        fresh, repeats = [], []
        for piece in self.left:
            again = False if piece.by_rule else (
                self._repeats(piece, may_retry, covered) if may_ask else None)
            if again is not None:
                (repeats if again else fresh).append(piece)
        if not fresh and not repeats:
            return None
        repeat = bool(repeats) and (self.since >= FRESH_PER_RETRY or not fresh)
        piece = min(repeats, key=lambda p: p.seen.last) if repeat else fresh[0]
        self.left.remove(piece)
        return Turn(piece, RETRY if piece.seen.failed else FRESH, repeat)

    @property
    def retries(self) -> bool:
        """A retry is left, of a kind that may still be asked about."""
        return any(p.seen.failed and p.work.task not in self.kinds.silent for p in self.left)

    @property
    def repeats(self) -> bool:
        """Something left has failed before, and past the day's ceiling is not asked now."""
        return any(p.seen.attempts and self._repeats(p, True, False) is None for p in self.left)

    def then(self, piece: Piece) -> None:
        """What a piece just done has made owed, next."""
        self.left.insert(0, piece)

    def attempted(self, turn: Turn) -> None:
        self.since = 0 if turn.repeat else self.since + 1
