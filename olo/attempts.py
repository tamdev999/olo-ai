"""olo/attempts.py — what the scheduled pass attempted, on what basis, and how it ended (Fable's
A57.1–A57.4).

An attempt is one question to a model or a source for one piece of work: a signal's decision, its
commitments, an item's statement, or a message's missing content.  It is begun before anything is
asked and ended once, so an attempt whose process died is there without an end.

**Fresh or retry.**  Work is a retry once an attempt on its present basis failed for a cause of its
own, or never ended; a new basis is fresh work.  An attempt the service left unanswered, or that
no budget covered, moves nothing.

**Order.**  Who was attempted last is read from the order of these records, never from a time: a
clock that steps back changes no one's turn.

Append-only.  It holds identities, digests and causes; no content.
"""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass

__all__ = ["ANSWERED", "COMMITMENTS", "CONTENT", "DECISION", "FAILED", "FRESH", "RETRIEVAL",
           "RETRY", "STATEMENT", "UNANSWERED", "UNASKED", "Record", "Work", "adopt", "begin",
           "digest", "end", "fresh_since_retry", "last", "record"]

DECISION, COMMITMENTS, STATEMENT, CONTENT = "decision", "commitments", "statement", "content"
FRESH, RETRY, RETRIEVAL = "fresh", "retry", "retrieval"
#: Settled or used; failed for its own cause; the service did not answer; no budget covered it.
ANSWERED, FAILED, UNANSWERED, UNASKED = "answered", "failed", "unanswered", "unasked"

_DDL = (
    f"""CREATE TABLE IF NOT EXISTS work_attempts (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    task     TEXT NOT NULL CHECK (task IN ('{DECISION}','{COMMITMENTS}','{STATEMENT}','{CONTENT}')),
    source   TEXT NOT NULL,
    subject  TEXT NOT NULL,
    basis    TEXT NOT NULL,
    share    TEXT NOT NULL CHECK (share IN ('{FRESH}','{RETRY}','{RETRIEVAL}')),
    at       TEXT NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS idx_work_attempts_of ON work_attempts (task, source, subject)",
    f"""CREATE TABLE IF NOT EXISTS work_attempt_ends (
    attempt  INTEGER PRIMARY KEY REFERENCES work_attempts (id),
    outcome  TEXT NOT NULL CHECK (outcome IN
             ('{ANSWERED}','{FAILED}','{UNANSWERED}','{UNASKED}')),
    cause    TEXT NOT NULL DEFAULT '',
    at       TEXT NOT NULL
)""",
)


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    for ddl in _DDL:
        conn.execute(ddl)
    for table in ("work_attempts", "work_attempt_ends"):
        for op in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table}"
                f" BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END")


@dataclass(frozen=True)
class Work:
    """One piece of work on its present basis.  *subject*: the signal, or the work item."""
    task: str
    source: str
    subject: str
    basis: str = ""


@dataclass(frozen=True)
class Record:
    """What is recorded of one piece of work on its present basis."""
    attempts: int = 0
    #: The last attempt's place in the record; 0: none.
    last: int = 0
    #: Some attempt failed for the work's own cause, or never ended.
    failed: bool = False
    #: The service left the last one unanswered.
    unanswered: bool = False
    cause: str = ""


def digest(*parts: object) -> str:
    return hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()[:32]


def begin(conn: sqlite3.Connection, work: Work, share: str, now: str) -> int:
    """Outside any transaction, before anything is asked."""
    return int(conn.execute(
        "INSERT INTO work_attempts (task, source, subject, basis, share, at) VALUES (?,?,?,?,?,?)",
        (work.task, work.source, work.subject, work.basis, share, now)).lastrowid)


def end(conn: sqlite3.Connection, attempt: int, outcome: str, cause: str, now: str) -> None:
    conn.execute("INSERT INTO work_attempt_ends (attempt, outcome, cause, at) VALUES (?,?,?,?)",
                 (attempt, outcome, cause[:200], now))


def record(conn: sqlite3.Connection, work: Work) -> Record:
    out = Record()
    for number, outcome, cause in conn.execute(
            "SELECT a.id, e.outcome, e.cause FROM work_attempts a LEFT JOIN work_attempt_ends e ON"
            " e.attempt=a.id WHERE a.task=? AND a.source=? AND a.subject=? AND a.basis=?"
            " ORDER BY a.id", (work.task, work.source, work.subject, work.basis)):
        if outcome == UNASKED:
            continue
        own = outcome in (None, FAILED)
        out = Record(out.attempts + 1, number, out.failed or own, outcome == UNANSWERED,
                     (cause or "its process ended") if own else out.cause)
    return out


def last(conn: sqlite3.Connection, task: str, source: str, subject: str) -> int:
    """The place in the record of the last attempt, on any basis; 0: none."""
    return conn.execute("SELECT COALESCE(MAX(id), 0) FROM work_attempts WHERE task=? AND source=?"
                        " AND subject=?", (task, source, subject)).fetchone()[0]


def fresh_since_retry(conn: sqlite3.Connection) -> int:
    """Attempts at fresh work since the last at a retry: whose turn is next, across passes."""
    asked = ("NOT EXISTS (SELECT 1 FROM work_attempt_ends e WHERE e.attempt=a.id AND"
             f" e.outcome='{UNASKED}')")
    return conn.execute(
        f"SELECT COUNT(*) FROM work_attempts a WHERE a.share='{FRESH}' AND {asked} AND a.id >"
        f" COALESCE((SELECT MAX(a.id) FROM work_attempts a WHERE a.share='{RETRY}' AND {asked}), 0)"
    ).fetchone()[0]
