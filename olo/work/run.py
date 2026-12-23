"""olo/work/run.py — one scheduled pass over everything the business's records leave owed
(Fable's C20.4, A1, A7, A31, A56–A59, E3; specification §6).

**Order.**

1. What code alone settles (``settle_by_rule``): before anything that can fail or be refused.
2. Retrieval (``tend``): each source is asked again for what it still owes.
3. Then, until nothing moves: everything owed — statements (E3, A31, A59), decisions and
   commitments — one piece at a time as ``olo.work.turns`` says whose turn it is, then the clock.
   The clock comes last because what it fires for is what the messages already here leave open;
   what it fires is decided in the next round of the same pass.

**Shares (A57.1, A57.5, A57.7).**  Retrieval and retries each have a fixed ceiling of the pass's time,
which nothing raises.  What they leave is fresh work's; what fresh work leaves is not used, and the
pass ends.  What has failed before also has a ceiling of the day's budget: past it a retry waits for
the next day, and what failed for a cause no one knows is asked again one piece of a kind at a time
until the service answers.  A ceiling is checked before a piece, and a piece begun is finished, so
each can be passed by one piece.  The day's budget itself is checked before every request.

**What needs no model never waits for one.**  The rules, the clock, and the "not asked" decision on
a historical signal run in every pass, also when its time ran out in retrieval.  A step that
fails is reported, and the others still run.

**What a model did not settle stays owed.**  A failed, refused or over-budget request writes
nothing but its attempt (``olo.attempts``).  Its piece is not asked about again in the same pass,
holds up no other, and is owed to the next.  Two things end the asking for the pass: the time and
the day's budget.  ``CONSECUTIVE`` pieces of one kind in a row with no usable answer end it for that
kind alone (A57.4, A57.6.6).

**Whose failure it was (A57.6).**  Only a usable answer, one Olo accepted for its piece, shows that
the service and Olo's configuration work, and only for its own kind of work: decisions,
commitments or statements.  A first attempt that got none, whatever came back, is the piece's own
failure if another piece of its kind has a usable answer in the same pass; otherwise it is no one's,
and the job fails.  A retry's failure is the piece's own already.  It counts towards the three, and
can fail the job, only where the service did not reply.

**The result says what happened (A56).**  A pass failed when a step raised, no model may be asked
because its section is refused or missing, or work was left owed by failures that are no piece's
own.  Work left because the time or the budget ran out, or for a cause of its own, is no failure:
health lists it.  A pass that left work unasked at one of its own limits is partial, and health says
which: the pass's time, retrieval's share or the retries' share of it, the day's ceiling for what
failed before, or the day's budget (A56.1).

**One pass at a time.**  A pass is the business's, not a source's, and holds a lease of its own
while each source's collection keeps its own.  The lease saves asking a model twice; what keeps
the records right is that every write reads its basis again in its own transaction.  A pass
that finds the lease taken does nothing and says so.  It is renewed before every piece; one
that has lost it stops, reports no failure of the work it was doing, and never reports success.
"""
from __future__ import annotations

import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from olo import attempts
from olo.attempts import COMMITMENTS, DECISION, RETRY, STATEMENT
from olo.store import (
    DEFAULT_LEASE_TTL,
    LeaseLost,
    SourceBusy,
    acquire_run,
    finish_run,
    renew_lease,
    utc_now,
)
from olo.waits.retrieval import Retriever
from olo.work.owed import active_sources
from olo.work.settings import BUDGET, SERVICE, Models
from olo.work.turns import Kinds, Piece, Turn, Turns, commitments_of, pieces

__all__ = ["BOUND", "PREFIX", "RETRIEVAL_SHARE", "RETRY_SHARE", "Worked", "retrievers", "run_pass",
           "work_key"]

PREFIX = "work:"
BOUND = timedelta(minutes=20)
#: The most of a pass's time that retrieval, and work that failed before, may each take (A57.1).
RETRIEVAL_SHARE = RETRY_SHARE = 0.25

#: Why a signal is left owed without a judge being asked.
NO_MODEL = "no decision model is configured"
#: Why a pass stopped asking.
TIME, SPENT, SILENT = ("its time ran out", "the day's budget is spent",
                       "the generative service gave no usable answer")
#: Why what failed before was not asked again.
REPEATS_SPENT = ("the day's budget for work that failed before is spent: what fails for a cause of its"
                 " own is asked again tomorrow, and the rest a piece at a time until the service"
                 " answers")
_LEFT = "work is left for the next pass: "
#: The limits within a pass that leave work unasked (A56.1), by what ``Worked`` records of each.
LIMITS = {
    "retrieval_cut": _LEFT + "retrieval was left at its share of the pass's time",
    "retries_cut": _LEFT + "retries were left at their share of the pass's time",
    "repeats_cut": REPEATS_SPENT}
#: What a judge or a writer is asked; the first of these begins an attempt.
_QUESTIONS = ("shared", "participant", "select", "extract", "match", "restate")


def _silent(task: str) -> str:
    return f"{SILENT} ({task})"


class _TimeUp(Exception):
    """The pass has run its bound: what it has not begun is the next one's."""


class _ShareUp(Exception):
    """Retrieval has used its share: the pass goes on without it."""


@dataclass
class Worked:
    """What one pass did.  *status*: ``succeeded``, ``partial`` (work is left for the next pass
    without any fault), ``busy`` (another pass is running: nothing was done) or ``failed``
    (A56)."""
    status: str = "succeeded"
    settled_by_rule: int = 0
    fired: int = 0
    decided: Counter[str] = field(default_factory=Counter)
    #: Signals no decision was reached on, by why, and signals that wait, by what for.
    undecided: Counter[str] = field(default_factory=Counter)
    waiting: Counter[str] = field(default_factory=Counter)
    #: Commitment writer runs by outcome.
    written: Counter[str] = field(default_factory=Counter)
    restated: int = 0
    #: Statements still owed because the request failed, or no model is configured.
    unrestated: int = 0
    #: Withheld statements for which no message can be read any more (A31).
    unreadable: int = 0
    #: How Jev's requests ended; empty when it was not asked.
    jev: dict[str, int] = field(default_factory=dict)
    #: Since when Jev has not answered, across passes; None: it does, or was never asked.
    jev_silent_since: Optional[str] = None
    #: The model sections in use, and those there but refused, with why.
    models: dict[str, bool] = field(default_factory=dict)
    refused: tuple[str, ...] = ()
    errors: dict[str, str] = field(default_factory=dict)
    #: Why the pass stopped asking before everything was attempted.
    stopped: list[str] = field(default_factory=list)
    #: Pieces left owed by failures that are no piece's own, by kind and what came back (A57.6).
    unanswered: Counter[str] = field(default_factory=Counter)
    #: Attempts by share; whether retrieval ended at its ceiling, and whether work that failed
    #: before was left at its ceiling of the pass's time (A57.5) or of the day's budget (A57.7).
    attempts: Counter[str] = field(default_factory=Counter)
    retrieval_cut: bool = False
    retries_cut: bool = False
    repeats_cut: bool = False
    #: The owner has activated a source: something is meant to be decided.
    begun: bool = True
    #: What the operator is told once.
    told: tuple[str, ...] = ()

    @property
    def failures(self) -> tuple[str, ...]:
        """Why the pass failed (A56); empty when it did not."""
        out = [f"{step} failed: {why[:160]}" for step, why in self.errors.items()]
        out += list(self.refused)
        if self.begun and not self.models.get("generative") and not self.refused:
            out.append(NO_MODEL)
        if self.unanswered:
            out.append(f"{SILENT}: {sum(self.unanswered.values())} piece(s) of work left owed ("
                       + "; ".join(sorted(self.unanswered)) + ")")
        return tuple(out)

    @property
    def limits(self) -> tuple[str, ...]:
        """The limits within the pass that left work unasked (A56.1)."""
        return tuple(said for name, said in LIMITS.items() if getattr(self, name))

    @property
    def left(self) -> tuple[str, ...]:
        """What stopped short, whatever the cause."""
        failed = {_silent(said.partition(":")[0]) for said in self.unanswered}
        out = [_LEFT + why for why in self.stopped if why not in failed]
        out += self.limits
        if self.undecided:
            out.append(f"{sum(self.undecided.values())} signal(s) left undecided"
                       f" ({', '.join(sorted(self.undecided))})")
        if self.written["undecided"]:
            out.append(f"{self.written['undecided']} message(s) whose commitments were not written")
        if self.unrestated:
            out.append(f"{self.unrestated} work item(s) still owed a statement")
        return tuple(out)

    def detail(self) -> dict:
        """For olo.health's record: counts and causes alone."""
        said = (*self.failures, *self.left)
        return {"run_status": self.status, "settled_by_rule": self.settled_by_rule,
                "fired": self.fired, "decided": dict(self.decided),
                "undecided": dict(self.undecided), "waiting": dict(self.waiting),
                "written": dict(self.written), "restated": self.restated,
                "unrestated": self.unrestated, "unreadable": self.unreadable, "jev": self.jev,
                "jev_silent_since": self.jev_silent_since,
                "models": self.models, "refused": list(self.refused), "stopped": self.stopped,
                "attempts": dict(self.attempts), "retrieval_cut": self.retrieval_cut,
                "retries_cut": self.retries_cut, "repeats_cut": self.repeats_cut,
                **({"error": "; ".join(said)[:300]} if said else {})}


def work_key(conn: sqlite3.Connection) -> str:
    """The business's pass lease (one olo.db holds one business)."""
    row = conn.execute("SELECT value FROM olo_bindings WHERE name='business_id'").fetchone()
    return PREFIX + (row[0] if row else "unbound")


def retrievers(conn: sqlite3.Connection) -> dict[str, Retriever]:
    """What asks each source again, for every source content is waited for from."""
    from olo.adapters import retriever_for
    from olo.waits.records import CONTENT, WAITING, waits
    sources = {w.source for w in waits(conn) if w.missing == CONTENT and w.state == WAITING}
    found = {source: retriever_for(source) for source in sorted(sources)}
    return {source: r for source, r in found.items() if r is not None}


class _Asking:
    """A judge or a writer whose first question begins the attempt."""

    def __init__(self, inner: object, begin: Callable[[], None]) -> None:
        self._inner, self._begin = inner, begin

    def __getattr__(self, name: str) -> object:
        found = getattr(self._inner, name)
        if name not in _QUESTIONS:
            return found

        def ask(request: object) -> object:
            self._begin()
            return found(request)
        return ask


@dataclass
class _Attempt:
    """The turn in hand."""
    turn: Turn
    #: Its record; None until something is asked.
    number: Optional[int] = None
    #: What was asked for was written, and Olo's own code failed on it.
    accepted: bool = False
    raised: bool = False


class _Pass:
    def __init__(self, conn: sqlite3.Connection, run_id: str, key: str, models: Models,
                 own: Mapping[str, Retriever], clock: Callable[[], datetime], ttl: int,
                 bound: timedelta) -> None:
        self.conn, self.run_id, self.key, self.models = conn, run_id, key, models
        self.own, self.clock, self.ttl = own, clock, ttl
        self.began, self.bound = time.monotonic(), bound.total_seconds()
        self.out = Worked(refused=models.refused, begun=bool(active_sources(conn)), models={
            "generative": models.judge is not None, "jev": models.jev is not None})
        #: Not attempted again in this pass.
        self.tried: set[tuple[str, str, str]] = set()
        #: Judged on what changed meanwhile: judged again once at once, then by the next pass.
        self.stale: set[tuple[str, str, str]] = set()
        #: Tasks the database failed.
        self.broken: set[str] = set()
        #: Pieces with a usable answer, and failures that may be no piece's own, with what came
        #: back; what they say of the service, by kind (A57.6).
        self.answered: set[tuple[str, str, str]] = set()
        self.failed: list[tuple[tuple[str, str, str], str]] = []
        self.kinds = Kinds()
        self.retried = 0.0
        self.hand: Optional[_Attempt] = None

        def asking(inner: Optional[object]) -> Optional[object]:
            return None if inner is None else _Asking(inner, self.begin)
        self.judge, self.promises, self.writer = map(asking, (
            models.judge, models.promises, models.statements))

    def now(self) -> str:
        from olo.signals import format_utc
        return format_utc(self.clock())

    def elapsed(self) -> float:
        return time.monotonic() - self.began

    def renew(self) -> None:
        renew_lease(self.key, self.run_id, self.conn, clock=self.clock, ttl=self.ttl)

    def hold(self) -> None:
        """Before each piece of work: there is time for it, and the pass is still ours."""
        if self.elapsed() >= self.bound:
            raise _TimeUp
        self.renew()

    def stop(self, why: str) -> None:
        if why not in self.out.stopped:
            self.out.stopped.append(why)

    def step(self, name: str, work: Callable[[], bool]) -> bool:
        """Run one step; whether it moved anything.  Its failure stops no other."""
        self.renew()
        try:
            return work()
        except LeaseLost:
            raise
        except _TimeUp:
            self.stop(TIME)
        except _ShareUp:
            self.out.retrieval_cut = True
        except Exception as exc:  # health: allow BLE001 -- recorded, reported; the other steps run
            self.out.errors[name] = f"{type(exc).__name__}: {exc}"
        self.rollback()
        return False

    def rollback(self) -> None:
        if self.conn.in_transaction:
            self.conn.execute("ROLLBACK")

    # ── The steps ────────────────────────────────────────────────────────────

    def rules(self) -> bool:
        from olo.promises import settle_by_rule
        done = settle_by_rule(self.conn, self.now())
        self.out.settled_by_rule += len(done)
        return any(outcome.settled for *_, outcome in done)

    def waits(self) -> bool:
        from olo.waits import tend

        def hold() -> None:
            if self.elapsed() >= self.bound * RETRIEVAL_SHARE:
                raise _ShareUp
            self.hold()
        tend(self.conn, self.now(), {**retrievers(self.conn), **self.own}, clock=self.clock,
             hold=hold)
        return True

    def due(self) -> bool:
        from olo.clock import fire
        fired = fire(self.conn, self.now(), self.run_id)
        self.out.fired += len(fired)
        return bool(fired)

    def work(self) -> bool:
        """One round over everything owed; whether it moved anything."""
        moved, self.out.waiting, self.out.unreadable = False, Counter(), 0
        turns = Turns.of(self.conn, [p for p in pieces(self.conn, self.now()) if
                                     p.key not in self.tried], self.kinds)
        service = self.models.generative
        while True:
            covered = service is None or service.repeats_covered
            may_ask = self.models.judge is not None and SPENT not in self.out.stopped
            may_retry = self.retried < self.bound * RETRY_SHARE
            turn = turns.next(may_ask, may_retry, covered)
            # At every turn, since the pass's time may end the round at any of them.
            self.out.retries_cut = may_ask and covered and not may_retry and turns.retries
            self.out.repeats_cut = not covered and turns.repeats
            if turn is None:
                break
            if turn.piece.work.task in self.broken:
                continue
            self.hold()
            moved = self.attempt(turn, turns) or moved
        if self.models.judge is None:
            self.unasked(turns)
        return moved

    def unasked(self, turns: Turns) -> None:
        """With no model: what stays owed for the want of one."""
        for piece in turns.left:
            self.tried.add(piece.key)
            if piece.work.task == DECISION:
                self.out.undecided[NO_MODEL] += 1
            elif piece.work.task == STATEMENT:
                self.out.unrestated += 1

    # ── One piece ────────────────────────────────────────────────────────────

    def begin(self) -> None:
        """The piece in hand is being asked about."""
        if self.hand.number is None:
            turn = self.hand.turn
            self.hand.number = attempts.begin(self.conn, turn.piece.work, turn.share, self.now(),
                                              self.run_id, turn.repeat)

    def attempt(self, turn: Turn, turns: Turns) -> bool:
        """Do one piece, and record how the attempt ended; whether anything moved."""
        piece, service = turn.piece, self.models.generative
        answers, began = service.answered if service else 0, time.monotonic()
        if service:
            service.asking(piece.seen.attempts > 0)
        self.hand, why, moved = _Attempt(turn), "", False
        do = {DECISION: self.decide, COMMITMENTS: self.commit, STATEMENT: self.state}
        try:
            moved, why = do[piece.work.task](piece, turns)
        except sqlite3.OperationalError as exc:        # the database, not this piece
            self.rollback()
            self.broken.add(piece.work.task)
            self.out.errors[piece.work.task] = f"{type(exc).__name__}: {exc}"
        except LeaseLost:
            raise
        except Exception as exc:  # health: allow BLE001 -- this piece's alone: still owed, reported
            self.rollback()
            why, self.hand.raised = type(exc).__name__, True
            self.out.errors[piece.work.task] = f"{why}: {exc}"
            self.left(piece, why)
        if why:
            self.tried.add(piece.key)
        if turn.share == RETRY:
            self.retried += time.monotonic() - began
        if self.hand.number is not None:
            self.ended(why, service is None or service.answered > answers, turns)
        return moved

    def left(self, piece: Piece, why: str) -> None:
        if piece.work.task == DECISION:
            self.out.undecided[why] += 1
        elif piece.work.task == COMMITMENTS:
            self.out.written["undecided"] += 1
        else:
            self.out.unrestated += 1

    def ended(self, why: str, answered: bool, turns: Turns) -> None:
        """Record how the attempt in hand ended.  *answered*: the service gave an answer in it."""
        hand, turn, service = self.hand, self.hand.turn, self.models.generative
        task = turn.piece.work.task
        fault, said = (service.fault, service.said) if service and why else ("", "")

        def end(outcome: str, cause: str = "", usable: bool = False) -> None:
            attempts.end(self.conn, hand.number, outcome, cause, self.now(), usable)
        if fault == BUDGET:
            self.stop(SPENT)
            return end(attempts.UNASKED, why)
        turns.attempted(turn)
        self.out.attempts[turn.share] += 1
        self.kinds.asked.add(task)
        if not why:
            usable = hand.accepted and answered
            if usable:
                self.answered.add(turn.piece.key)
                self.kinds.usable(task)
            return end(attempts.ANSWERED, usable=usable)
        own = hand.raised or turn.share == RETRY
        if not hand.raised and (turn.share != RETRY or fault == SERVICE):
            self.failed.append((turn.piece.key, said or why))
            self.kinds.unusable(task)
            if task in self.kinds.silent:
                self.stop(_silent(task))
        end(attempts.FAILED if own else attempts.UNANSWERED, said or why)

    def unattributed(self) -> Counter[str]:
        """What came back of the failures that are no piece's own, by kind: in this pass no other
        piece of the kind had a usable answer (A57.6.1, A57.6.6)."""
        return Counter(f"{key[0]}: {said}" for key, said in self.failed if not any(
            other[0] == key[0] and other != key for other in self.answered))

    def decide(self, piece: Piece, turns: Turns) -> tuple[bool, str]:
        from olo.discovery import discover
        out = discover(self.conn, *piece.signal, self.judge, self.now())
        if out.status == "decided":
            self.hand.accepted = True
            self.out.decided[out.decision] += 1
            owed = commitments_of(self.conn, piece.signal)
            if owed is not None and self.promises is not None:
                turns.then(owed)
            return True, ""
        if out.status == "undecided":
            self.left(piece, out.why)
            return False, out.why
        if out.status == "waiting":
            self.out.waiting[out.why] += 1
        return out.status == "stale" and self.again(piece), ""

    def again(self, piece: Piece) -> bool:
        """Judged on what has changed since: once more in this pass."""
        if piece.key in self.stale:
            self.tried.add(piece.key)
            return False
        self.stale.add(piece.key)
        return True

    def commit(self, piece: Piece, turns: Turns) -> tuple[bool, str]:
        from olo.promises import write_commitments
        if self.promises is None and not piece.by_rule:
            return False, ""
        out = write_commitments(self.conn, *piece.signal, self.promises, self.now())
        if out.status != "waiting":
            self.out.written[out.status] += 1
        if out.status == "stale":
            return self.again(piece), ""
        self.hand.accepted = out.settled
        return out.settled, out.why if out.status == "undecided" else ""

    def state(self, piece: Piece, turns: Turns) -> tuple[bool, str]:
        from olo.discovery.passes import neutralise, restate
        if piece.by_rule:
            # Nothing to write a statement from: the neutral wording stands (A31, A59).
            self.out.unreadable += 1
            return neutralise(self.conn, piece.work.subject, self.now()), ""
        if self.writer is not None and restate(self.conn, piece.work.subject, self.writer,
                                               self.now()):
            self.hand.accepted = True
            self.out.restated += 1
            return True, ""
        self.out.unrestated += 1
        return False, "no statement was written"

    # ── The pass ─────────────────────────────────────────────────────────────

    def run(self) -> Worked:
        self.step("rules", self.rules)
        self.step("information", self.waits)
        moved = True
        while moved:
            moved = self.step("work", self.work)
            moved = self.step("clock", self.due) or moved
            moved = self.step("rules", self.rules) or moved
        self.out.unanswered = self.unattributed()
        if self.out.failures:
            self.out.status = "failed"
        elif self.out.stopped or self.out.limits:
            self.out.status = "partial"
        return self.out

    def tell(self) -> None:
        """Whether Jev answers, across passes; the operator is told once when it stops (A56)."""
        from olo.health import last_work
        jev, before = self.models.jev, last_work(self.conn, self.key).get("jev_silent_since")
        self.out.jev = dict(jev.ended) if jev else {}
        self.out.jev_silent_since = before if jev and not (jev.ended and not jev.silent) else None
        if self.out.jev and jev.silent and before is None:
            self.out.jev_silent_since = self.now()
            self.out.told = ("Jev has stopped answering (" + ", ".join(sorted(
                k for k in jev.ended if k != "answered")) + "): triage decides everything until it"
                " answers again.",)


def run_pass(conn: sqlite3.Connection, owner: str, models: Models,
             own: Optional[Mapping[str, Retriever]] = None, *,
             clock: Callable[[], datetime] = utc_now, ttl: int = DEFAULT_LEASE_TTL,
             bound: timedelta = BOUND) -> Worked:
    """One pass, on a migrated *conn*, recorded in olo.health.  *own*: retrievers to use for their
    sources instead of the adapters'.  Raises ``LeaseLost`` when another pass took over."""
    from olo.health import record_work
    from olo.signals import format_utc
    key = work_key(conn)
    try:
        run_id = acquire_run(key, owner, conn, clock=clock, ttl=ttl)
    except SourceBusy:
        return Worked("busy")
    try:
        the_pass = _Pass(conn, run_id, key, models, own or {}, clock, ttl, bound)
        done = the_pass.run()
        the_pass.tell()
    except BaseException as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        finish_run(key, run_id, "failed", conn, clock=clock, error=type(exc).__name__)
        raise
    if not finish_run(key, run_id, done.status, conn, clock=clock,
                      error="; ".join(done.errors) or None):
        raise LeaseLost(f"the pass {run_id} was taken over before it finished")
    record_work(conn, key, format_utc(clock()), bool(done.failures),
                done.detail())
    return done
