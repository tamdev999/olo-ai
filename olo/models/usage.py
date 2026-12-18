"""olo/models/usage.py — what every model call cost, and the budgets that stop new calls.

One append-only row per call (``model_usage``): when, which service and model, why, how it
ended, the tokens the service reported and their price.  A call refused before it was sent
writes nothing.  When the service reports no usage for a reply, or a reply was an error, the
row carries a conservative estimate instead (the bytes sent, as an upper bound on input
tokens; for a generative answer with no usage, the output limit) and is marked estimated:
accounting fails towards spending more, never less.

Budgets are per calendar day (UTC).  A call is refused before it is sent when its worst case
would pass the day's budget, so a budget bounds what is started.  Only a provider-side
spending limit is a hard ceiling.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from olo.models.transport import ModelError

__all__ = [
    "Ledger",
    "OverBudget",
    "Spent",
    "adopt",
    "utc_now",
]

_DDL = (
    """CREATE TABLE IF NOT EXISTS model_usage (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    at             TEXT NOT NULL,
    day            TEXT NOT NULL,
    service        TEXT NOT NULL CHECK (service IN ('generative','jev')),
    model          TEXT NOT NULL,
    purpose        TEXT NOT NULL,
    outcome        TEXT NOT NULL,
    input_tokens   INTEGER NOT NULL,
    output_tokens  INTEGER NOT NULL,
    estimated      INTEGER NOT NULL CHECK (estimated IN (0,1)),
    cost_usd       REAL NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS model_usage_day ON model_usage (service, day)",
)


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    for ddl in _DDL:
        conn.execute(ddl)
    for op in ("UPDATE", "DELETE"):
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS model_usage_no_{op.lower()} BEFORE {op} ON"
                     f" model_usage BEGIN SELECT RAISE(ABORT, 'model_usage is append-only'); END")


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class OverBudget(ModelError):
    """The day's budget does not cover this call's worst case; nothing was sent."""


@dataclass(frozen=True)
class Spent:
    calls: int
    input_tokens: int
    output_tokens: int
    usd: float


class Ledger:
    """Usage rows on the worker's database connection (autocommit, outside any decision's
    transaction)."""

    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], str] = utc_now) -> None:
        self.conn, self.clock = conn, clock

    def today(self) -> str:
        return self.clock()[:10]

    def spent(self, service: str) -> Spent:
        row = self.conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0),"
            " COALESCE(SUM(cost_usd),0) FROM model_usage WHERE service=? AND day=?",
            (service, self.today())).fetchone()
        return Spent(int(row[0]), int(row[1]), int(row[2]), float(row[3]))

    def record(self, service: str, model: str, purpose: str, outcome: str, input_tokens: int,
               output_tokens: int, cost_usd: float, estimated: bool) -> None:
        at = self.clock()
        self.conn.execute(
            "INSERT INTO model_usage (at, day, service, model, purpose, outcome, input_tokens,"
            " output_tokens, estimated, cost_usd) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (at, at[:10], service, model, purpose, outcome, int(input_tokens),
             int(output_tokens), int(estimated), float(cost_usd)))
