"""olo/models/usage.py — what every model attempt may have cost, and the budgets that stop new
ones.

**Admitted, then settled.**  Before an attempt is sent its worst case is admitted: one row
(``admitted``) charging one call, the bytes to be sent as input tokens (an upper bound), the
output limit as output tokens, and their price.  The admission and the budget check are one
statement, so two attempts cannot both pass the same remainder.  When the attempt ends, one
row settles it (``settled``), naming how it ended and correcting the admission by the
difference to what the service reported:

* ``answered``, ``refused``, ``malformed`` or ``truncated`` — a reply came; with usage
  reported, the charge becomes what was reported; without, the worst case stands;
* ``temporary`` (a status the service names as temporary, retried) and ``no_reply`` (sent,
  then a timeout or a dropped connection) — the service may bill it: the worst case stands;
* ``not_sent`` — the connection failed before any byte of the request left: the call and its
  charge are returned.

An attempt never settled — the process stopped or was interrupted mid-attempt — keeps its
admission: accounting fails towards spending more, never less.  A settlement is dated as its
admission, so an attempt that crosses midnight stays in one day.  Both rows are append-only;
the ``model_attempts`` view shows each attempt as settled (``unsettled`` when it never was).

Budgets are per calendar day (UTC) and bound what is admitted: calls, input tokens and
dollars, each optional.  Only a provider-side spending limit is a hard ceiling.

Each row says whether it was spent on work that had failed before (``Ledger.again``), so that a
part of the day's budget can be kept from it (``on_repeats``; Fable's A57.7).
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Optional

from olo.models.transport import Attempt, ModelError

__all__ = [
    "OUTCOMES",
    "Charge",
    "Ledger",
    "Limits",
    "OverBudget",
    "Spent",
    "Ticket",
    "adopt",
    "utc_now",
]

#: How a settled attempt ended.
OUTCOMES = ("answered", "refused", "malformed", "truncated", "temporary", "no_reply",
            "not_sent")

_DDL = (
    """CREATE TABLE IF NOT EXISTS model_usage (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    at             TEXT NOT NULL,
    day            TEXT NOT NULL,
    service        TEXT NOT NULL CHECK (service IN ('generative','jev')),
    model          TEXT NOT NULL,
    purpose        TEXT NOT NULL,
    entry          TEXT NOT NULL CHECK (entry IN ('admitted','settled')),
    admission      INTEGER UNIQUE REFERENCES model_usage (id),
    outcome        TEXT NOT NULL,
    status         INTEGER,
    calls          INTEGER NOT NULL CHECK (calls IN (-1, 0, 1)),
    input_tokens   INTEGER NOT NULL,
    output_tokens  INTEGER NOT NULL,
    estimated      INTEGER NOT NULL CHECK (estimated IN (0,1)),
    cost_usd       REAL NOT NULL,
    again          INTEGER NOT NULL DEFAULT 0 CHECK (again IN (0,1)),
    CHECK ((entry = 'admitted') = (admission IS NULL))
)""",
    "CREATE INDEX IF NOT EXISTS model_usage_day ON model_usage (service, day)",
    """CREATE VIEW IF NOT EXISTS model_attempts AS
SELECT a.id, a.at, a.day, a.service, a.model, a.purpose,
       COALESCE(s.outcome, 'unsettled') AS outcome, s.status,
       a.calls + COALESCE(s.calls, 0) AS calls,
       a.input_tokens + COALESCE(s.input_tokens, 0) AS input_tokens,
       a.output_tokens + COALESCE(s.output_tokens, 0) AS output_tokens,
       COALESCE(s.estimated, 1) AS estimated,
       a.cost_usd + COALESCE(s.cost_usd, 0) AS cost_usd
FROM model_usage a LEFT JOIN model_usage s ON s.admission = a.id
WHERE a.entry = 'admitted'""",
)


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    for ddl in _DDL:
        conn.execute(ddl)
    if "again" not in {r[1] for r in conn.execute("PRAGMA table_info(model_usage)")}:
        conn.execute("ALTER TABLE model_usage ADD COLUMN again INTEGER NOT NULL DEFAULT 0"
                     " CHECK (again IN (0,1))")
    for op in ("UPDATE", "DELETE"):
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS model_usage_no_{op.lower()} BEFORE {op} ON"
                     f" model_usage BEGIN SELECT RAISE(ABORT, 'model_usage is append-only'); END")


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class OverBudget(ModelError):
    """The day's budget does not cover this attempt's worst case; it was not sent.  *ever*: some
    later day's would; False where one attempt needs more than a whole day's budget."""

    def __init__(self, message: str, ever: bool = True) -> None:
        super().__init__(message)
        self.ever = ever


@dataclass(frozen=True)
class Charge:
    calls: int
    input_tokens: int
    output_tokens: int
    usd: float


@dataclass(frozen=True)
class Limits:
    """A day's budget for one service; None is no limit on that measure."""
    calls: Optional[int] = None
    input_tokens: Optional[int] = None
    usd: Optional[float] = None


@dataclass(frozen=True)
class Spent:
    calls: int
    input_tokens: int
    output_tokens: int
    usd: float


@dataclass(frozen=True)
class Ticket:
    """An admitted attempt, to be settled once."""
    id: int
    day: str
    service: str
    model: str
    purpose: str
    worst: Charge


_SUMS = ("SELECT COALESCE(SUM(calls),0), COALESCE(SUM(input_tokens),0),"
         " COALESCE(SUM(output_tokens),0), COALESCE(SUM(cost_usd),0) FROM model_usage"
         " WHERE service=? AND day=?")
_MEASURES = (("calls", "calls"), ("input_tokens", "input_tokens"), ("usd", "cost_usd"))


class Ledger:
    """Usage rows on the worker's database connection (autocommit, outside any decision's
    transaction)."""

    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], str] = utc_now) -> None:
        self.conn, self.clock = conn, clock
        #: What is asked now has been asked before, on the same basis, and failed.
        self.again = False

    def today(self) -> str:
        return self.clock()[:10]

    def spent(self, service: str) -> Spent:
        row = self.conn.execute(_SUMS, (service, self.today())).fetchone()
        return Spent(int(row[0]), int(row[1]), int(row[2]), float(row[3]))

    def on_repeats(self, service: str) -> float:
        """What today's attempts at work that had failed before have cost, in dollars."""
        return float(self.conn.execute(
            "SELECT COALESCE(SUM(cost_usd),0) FROM model_usage WHERE service=? AND day=? AND"
            " again=1", (service, self.today())).fetchone()[0])

    def admit(self, service: str, model: str, purpose: str, worst: Charge,
              limits: Limits) -> Ticket:
        """Charge *worst* if it fits in what is left of today's *limits*; ``OverBudget``
        otherwise, and nothing is written."""
        at = self.clock()
        day = at[:10]
        conds, args = [], []
        for limit, column in _MEASURES:
            cap = getattr(limits, limit)
            if cap is not None:
                conds.append(f"(SELECT COALESCE(SUM({column}),0) FROM model_usage WHERE"
                             f" service=? AND day=?) + ? <= ?")
                args += [service, day, getattr(worst, limit), cap]
        cur = self.conn.execute(
            "INSERT INTO model_usage (at, day, service, model, purpose, entry, outcome, calls,"
            " input_tokens, output_tokens, estimated, cost_usd, again) SELECT ?,?,?,?,?,'admitted',"
            "'admitted',?,?,?,1,?,? WHERE " + (" AND ".join(conds) or "1"),
            (at, day, service, model, purpose, worst.calls, worst.input_tokens,
             worst.output_tokens, worst.usd, int(self.again), *args))
        if cur.rowcount != 1:
            ever = all(getattr(worst, limit) <= cap for limit, _ in _MEASURES
                       if (cap := getattr(limits, limit)) is not None)
            raise OverBudget(f"{'the' if ever else 'a whole'} day's {service} budget does not"
                             " cover this attempt", ever)
        return Ticket(int(cur.lastrowid), day, service, model, purpose, worst)

    def settle(self, ticket: Ticket, outcome: str, status: Optional[int],
               actual: Optional[Charge]) -> None:
        """How *ticket*'s attempt ended, and what it cost: *actual*, or the worst case when
        the cost is not known (None)."""
        if outcome not in OUTCOMES:
            raise ValueError(f"unknown outcome {outcome!r}")
        w = ticket.worst
        a = w if actual is None else actual
        self.conn.execute(
            "INSERT INTO model_usage (at, day, service, model, purpose, entry, admission,"
            " outcome, status, calls, input_tokens, output_tokens, estimated, cost_usd, again)"
            " SELECT ?,?,?,?,?,'settled',?,?,?,?,?,?,?,?,again FROM model_usage WHERE id=?",
            (self.clock(), ticket.day, ticket.service, ticket.model, ticket.purpose,
             ticket.id, outcome, status, a.calls - w.calls,
             a.input_tokens - w.input_tokens, a.output_tokens - w.output_tokens,
             int(actual is None), a.usd - w.usd, ticket.id))

    def unanswered(self, ticket: Ticket, attempt: Attempt) -> None:
        """Settle an attempt that got no final reply: not sent (charge returned), no reply,
        or a temporary status (the worst case stands)."""
        if not attempt.sent:
            self.settle(ticket, "not_sent", None, Charge(0, 0, 0, 0.0))
        else:
            self.settle(ticket, "no_reply" if attempt.status is None else "temporary",
                        attempt.status, None)
