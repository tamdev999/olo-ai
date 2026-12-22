"""olo/work/run.py — one scheduled pass over everything the business's records leave owed
(Fable's C20.4, A1, A7, A31, E3; specification §6).

**Order.**

1. What code alone settles (``settle_by_rule``): before anything that can fail or be refused.
2. Waits (``tend``): each source is asked again for what it still owes.
3. Then, until nothing moves: statements owed (E3, A31), every signal whose decision is owed in
   message-time order, the commitment writer over what those decisions call for
   (``settle_owed``, which orders and replays it), and the clock.  The clock comes last because
   what it fires for is what the messages already here leave open; what it fires is decided in
   the next round of the same pass.

**What needs no model never waits for one.**  The rules, the waits, the clock, and the "not asked"
decision on a historical signal run in every pass.  A step that fails is reported, and the
others still run.

**What a model did not settle stays owed.**  A failed, refused or over-budget request writes
nothing.  Its signal is not asked about again in the same pass, holds up no other, and is owed to
the next: ``decision_owed`` and the writer's ``due`` say what is owed, never a list kept here.

**One pass at a time.**  A pass is the business's, not a source's, and holds a lease of its own
while each source's collection keeps its own.  The lease saves asking a model twice; what keeps
the records right is that every write reads its basis again in its own transaction.  A pass
that finds the lease taken does nothing and says so.  It is renewed before every signal; one
that has lost it stops, reports no failure of the work it was doing, and never reports success.

**Bounded.**  A pass starts nothing new after ``BOUND``, so it ends well inside the scheduler's
limit; what is left is the next one's.
"""
from __future__ import annotations

import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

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
from olo.work.settings import Models

__all__ = ["BOUND", "PREFIX", "Worked", "active_sources", "owed", "retrievers", "run_pass",
           "work_key"]

PREFIX = "work:"
BOUND = timedelta(minutes=20)

#: Why a signal is left owed without a judge being asked.
NO_MODEL = "no decision model is configured"


class _TimeUp(Exception):
    """The pass has run its bound: what it has not begun is the next one's."""


@dataclass
class Worked:
    """What one pass did.  *status*: ``succeeded``, ``partial`` (its time ran out), ``busy``
    (another pass is running: nothing was done) or ``failed`` (a step did, and the others ran)."""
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
    #: The model sections in use, and those there but refused, with why.
    models: dict[str, bool] = field(default_factory=dict)
    refused: tuple[str, ...] = ()
    errors: dict[str, str] = field(default_factory=dict)

    @property
    def degraded(self) -> tuple[str, ...]:
        """What stopped short, as the operator should read it; empty when nothing did."""
        out = [f"{step} failed: {why[:160]}" for step, why in self.errors.items()]
        out += list(self.refused)
        if self.undecided:
            out.append(f"{sum(self.undecided.values())} signal(s) left undecided"
                       f" ({', '.join(sorted(self.undecided))})")
        if self.written["undecided"]:
            out.append(f"{self.written['undecided']} message(s) whose commitments were not written")
        if self.unrestated:
            out.append(f"{self.unrestated} work item(s) still owed a statement")
        unanswered = {k: n for k, n in self.jev.items() if k != "answered"}
        if unanswered:
            out.append("Jev unavailable, triage decided: "
                       + ", ".join(f"{n} {k}" for k, n in sorted(unanswered.items())))
        return tuple(out)

    def detail(self) -> dict:
        """For olo.health's record: counts and causes alone."""
        return {"run_status": self.status, "settled_by_rule": self.settled_by_rule,
                "fired": self.fired, "decided": dict(self.decided),
                "undecided": dict(self.undecided), "waiting": dict(self.waiting),
                "written": dict(self.written), "restated": self.restated,
                "unrestated": self.unrestated, "unreadable": self.unreadable, "jev": self.jev,
                "models": self.models, "refused": list(self.refused),
                **({"error": "; ".join(self.degraded)[:300]} if self.degraded else {})}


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


class _Pass:
    def __init__(self, conn: sqlite3.Connection, run_id: str, key: str, models: Models,
                 own: Mapping[str, Retriever], clock: Callable[[], datetime], ttl: int,
                 bound: timedelta) -> None:
        self.conn, self.run_id, self.key, self.models = conn, run_id, key, models
        self.own, self.clock, self.ttl = own, clock, ttl
        self.ends = time.monotonic() + bound.total_seconds()
        self.out = Worked(refused=models.refused, models={
            "generative": models.judge is not None, "jev": models.jev is not None})
        #: Not asked about again in this pass: signals undecided, writers and statements failed.
        self.undecided: set[tuple[str, str]] = set()
        #: Judged on what changed meanwhile: judged again once at once, then by the next pass.
        self.stale: set[tuple[str, str]] = set()
        self.unwritten: set[tuple[str, str]] = set()
        self.unstated: set[str] = set()

    def now(self) -> str:
        from olo.signals import format_utc
        return format_utc(self.clock())

    def renew(self) -> None:
        renew_lease(self.key, self.run_id, self.conn, clock=self.clock, ttl=self.ttl)

    def hold(self) -> None:
        """Before each piece of work: there is time for it, and the pass is still ours."""
        if time.monotonic() >= self.ends:
            raise _TimeUp
        self.renew()

    def step(self, name: str, work: Callable[[], bool]) -> bool:
        """Run one step; whether it moved anything.  Its failure stops no other."""
        self.renew()
        try:
            return work()
        except LeaseLost:
            raise
        except _TimeUp:
            self.out.status = "partial"
        except Exception as exc:  # health: allow BLE001 -- recorded, reported; the other steps run
            self.out.errors[name] = f"{type(exc).__name__}: {exc}"
        if self.conn.in_transaction:
            self.conn.execute("ROLLBACK")
        return False

    # ── The steps ────────────────────────────────────────────────────────────

    def rules(self) -> bool:
        from olo.promises import settle_by_rule
        self.out.settled_by_rule += len(settle_by_rule(self.conn, self.now()))
        return True

    def waits(self) -> bool:
        from olo.waits import tend
        tend(self.conn, self.now(), {**retrievers(self.conn), **self.own}, clock=self.clock,
             hold=self.hold)
        return True

    def statements(self) -> bool:
        from olo.discovery.items import blocked, current
        from olo.discovery.passes import restatable, restate
        before, self.out.unreadable = self.out.restated, 0
        for item in _unstated(self.conn):
            if item in self.unstated:
                continue
            self.hold()
            now = self.now()
            # An expanded item has no wording to fall back on, and holds up what needs it (E3).
            if not blocked(current(self.conn, item)) and not restatable(self.conn, item, now):
                self.out.unreadable += 1
            elif self.models.statements is not None and restate(
                    self.conn, item, self.models.statements, now):
                self.out.restated += 1
            else:
                self.unstated.add(item)
                self.out.unrestated += 1
        return self.out.restated > before

    def decisions(self) -> bool:
        from olo.boundary import historical
        from olo.discovery import discover
        moved = False
        self.out.waiting = Counter()
        for signal in owed(self.conn):
            if signal in self.undecided:
                continue
            self.hold()
            if self.models.judge is None and not historical(self.conn, *signal):
                self._undecided(signal, NO_MODEL)
                continue
            try:
                out = discover(self.conn, *signal, self.models.judge, self.now())
            except sqlite3.OperationalError:
                raise                                  # the database, not this signal
            except Exception as exc:  # health: allow BLE001 -- this signal's alone: still owed
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                self._undecided(signal, type(exc).__name__)
                continue
            if out.status == "decided":
                moved = True
                self.out.decided[out.decision] += 1
            elif out.status == "stale" and signal not in self.stale:
                moved = True
                self.stale.add(signal)
            elif out.status == "undecided":
                self._undecided(signal, out.why)
            elif out.status == "waiting":
                self.out.waiting[out.why] += 1
        return moved

    def _undecided(self, signal: tuple[str, str], why: str) -> None:
        self.undecided.add(signal)
        self.out.undecided[why] += 1

    def commitments(self) -> bool:
        from olo.promises import settle_owed
        if self.models.promises is None:
            return False                               # what code settles ran first (C20.4)
        done = settle_owed(self.conn, self.models.promises, self.now(), self.unwritten, self.hold)
        self.out.written.update(outcome.status for *_, outcome in done)
        return any(outcome.settled for *_, outcome in done)

    def due(self) -> bool:
        from olo.clock import fire
        fired = fire(self.conn, self.now(), self.run_id)
        self.out.fired += len(fired)
        return bool(fired)

    def run(self) -> Worked:
        self.step("rules", self.rules)
        self.step("information", self.waits)
        moved = True
        while moved:
            moved = False
            for name, work in (("statements", self.statements), ("discovery", self.decisions),
                               ("commitments", self.commitments), ("clock", self.due)):
                moved = self.step(name, work) or moved
        if self.models.jev is not None:
            self.out.jev = dict(self.models.jev.ended)
        if self.out.errors:
            self.out.status = "failed"
        return self.out


def active_sources(conn: sqlite3.Connection) -> set[str]:
    """Sources with signals that the owner has activated (A1)."""
    from olo.boundary import activated
    return {source for (source,) in conn.execute("SELECT DISTINCT source FROM signals")
            if activated(conn, source) is not None}


def owed(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """Every signal of an activated source whose decision is owed, in message-time order (A1: an
    unactivated source's are the owner's to begin)."""
    from olo.canonical import canonical_signals
    from olo.discovery import decision_owed
    from olo.promises.chronology import position
    active = active_sources(conn)
    return sorted((s for s in canonical_signals(conn)
                   if s[0] in active and decision_owed(conn, *s)),
                  key=lambda s: position(conn, *s))


def _unstated(conn: sqlite3.Connection) -> list[str]:
    """Every item owed a statement (E3, A31), earliest opened first."""
    from olo.discovery.items import current, unstated
    return [item for (item,) in conn.execute(
        "SELECT w.id FROM work_items w JOIN work_item_versions v ON v.item_id=w.id AND v.version="
        "(SELECT MAX(version) FROM work_item_versions WHERE item_id=w.id) WHERE v.statement IS NULL"
        " OR w.id IN (SELECT item_id FROM work_restatements_owed) ORDER BY w.opened_at, w.id"
        ).fetchall() if unstated(conn, current(conn, item))]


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
        done = _Pass(conn, run_id, key, models, own or {}, clock, ttl, bound).run()
    except BaseException as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        finish_run(key, run_id, "failed", conn, clock=clock, error=type(exc).__name__)
        raise
    if not finish_run(key, run_id, done.status, conn, clock=clock,
                      error="; ".join(done.errors) or None):
        raise LeaseLost(f"the pass {run_id} was taken over before it finished")
    record_work(conn, key, format_utc(clock()), done.status, bool(done.degraded), done.detail())
    return done
