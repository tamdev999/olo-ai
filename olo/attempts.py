"""olo/attempts.py — what the scheduled pass attempted, on what basis, and how it ended (Fable's
A57.1–A57.8).

An attempt is one question to a model or a source for one piece of work: a signal's decision, its
commitments, an item's statement, or a message's missing content.  It is begun before anything is
asked and ended once, so an attempt whose process died is there without an end.

**Fresh or retry.**  Work is a retry once an attempt on its present basis failed for a cause of its
own, or never ended; a new basis is fresh work.  An attempt no budget covered moves nothing.

**Whose failure it was (A57.6).**  A first attempt that got no usable answer, whatever came back, is
the work's own failure only if the service gave a usable answer to another piece of the same kind
in the same pass, before it or after.  Decisions, commitments and statements are each a kind
(A57.6.6): each has its own request and shape of answer, so one says nothing of another.  That is
read from the record of the pass whenever it matters and never written, so neither the order of the
two nor a process that dies between them can change it.

**Order.**  Who was attempted last is read from the order of these records, never from a time: a
clock that steps back changes no one's turn.  An attempt says whether it took the turn of work that
had failed before (``repeat``; A57.8), so that the next such turn is due across passes.

Append-only.  It holds identities, digests and causes; no content.
"""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass, replace

__all__ = ["ANSWERED", "COMMITMENTS", "CONTENT", "DECISION", "FAILED", "FRESH", "RETRIEVAL",
           "RETRY", "STATEMENT", "UNANSWERED", "UNASKED", "Record", "Work", "adopt", "begin",
           "digest", "end", "fresh_since_repeat", "last", "record"]

DECISION, COMMITMENTS, STATEMENT, CONTENT = "decision", "commitments", "statement", "content"
FRESH, RETRY, RETRIEVAL = "fresh", "retry", "retrieval"
#: Settled or used; failed, whoever else is answered; no usable answer; no budget covered it.
ANSWERED, FAILED, UNANSWERED, UNASKED = "answered", "failed", "unanswered", "unasked"

_DDL = (
    f"""CREATE TABLE IF NOT EXISTS work_attempts (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    task     TEXT NOT NULL CHECK (task IN ('{DECISION}','{COMMITMENTS}','{STATEMENT}','{CONTENT}')),
    source   TEXT NOT NULL,
    subject  TEXT NOT NULL,
    basis    TEXT NOT NULL,
    share    TEXT NOT NULL CHECK (share IN ('{FRESH}','{RETRY}','{RETRIEVAL}')),
    at       TEXT NOT NULL,
    run      TEXT NOT NULL DEFAULT '',
    repeat   INTEGER NOT NULL DEFAULT 0 CHECK (repeat IN (0, 1))
)""",
    "CREATE INDEX IF NOT EXISTS idx_work_attempts_of ON work_attempts (task, source, subject)",
    f"""CREATE TABLE IF NOT EXISTS work_attempt_ends (
    attempt  INTEGER PRIMARY KEY REFERENCES work_attempts (id),
    outcome  TEXT NOT NULL CHECK (outcome IN
             ('{ANSWERED}','{FAILED}','{UNANSWERED}','{UNASKED}')),
    cause    TEXT NOT NULL DEFAULT '',
    at       TEXT NOT NULL,
    usable   INTEGER NOT NULL DEFAULT 0 CHECK (usable IN (0, 1))
)""",
)
#: Columns added since the tables were first made.
_ADDED = (("work_attempts", "run", "TEXT NOT NULL DEFAULT ''"),
          ("work_attempts", "repeat", "INTEGER NOT NULL DEFAULT 0 CHECK (repeat IN (0, 1))"),
          ("work_attempt_ends", "usable", "INTEGER NOT NULL DEFAULT 0 CHECK (usable IN (0, 1))"))


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    for ddl in _DDL:
        conn.execute(ddl)
    for table, column, kind in _ADDED:
        if column not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_work_attempts_run ON work_attempts (run)")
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
    #: Attempts that got no usable answer, or never ended.
    attempts: int = 0
    #: The last attempt's place in the record; 0: none.
    last: int = 0
    #: Some attempt failed for the work's own cause, or never ended: it is a retry.
    failed: bool = False
    #: What came back of the last that failed.
    cause: str = ""

    @property
    def unattributed(self) -> bool:
        """It has failed, and nothing says yet that the cause was its own (A57.6)."""
        return self.attempts > 0 and not self.failed


def digest(*parts: object) -> str:
    return hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()[:32]


def begin(conn: sqlite3.Connection, work: Work, share: str, now: str, run: str = "",
          repeat: bool = False) -> int:
    """Outside any transaction, before anything is asked.  *run*: the pass that asks.  *repeat*:
    this is the turn of work that had failed before."""
    return int(conn.execute(
        "INSERT INTO work_attempts (task, source, subject, basis, share, at, run, repeat) VALUES"
        " (?,?,?,?,?,?,?,?)", (work.task, work.source, work.subject, work.basis, share, now, run,
                               int(repeat))).lastrowid)


def end(conn: sqlite3.Connection, attempt: int, outcome: str, cause: str, now: str,
        usable: bool = False) -> None:
    """*usable*: the service gave an answer Olo accepted for the piece."""
    conn.execute("INSERT INTO work_attempt_ends (attempt, outcome, cause, at, usable) VALUES"
                 " (?,?,?,?,?)", (attempt, outcome, cause[:200], now, int(usable)))


#: Whether the service gave a usable answer to another piece of the same kind in the pass of attempt
#: *a* (A57.6.1, A57.6.6).
_WITNESSED = ("a.run<>'' AND EXISTS (SELECT 1 FROM work_attempts o JOIN work_attempt_ends x ON"
              " x.attempt=o.id WHERE o.run=a.run AND x.usable=1 AND o.task=a.task AND"
              " (o.source, o.subject) <> (a.source, a.subject))")


def record(conn: sqlite3.Connection, work: Work) -> Record:
    out = Record()
    for number, outcome, cause, witnessed in conn.execute(
            f"SELECT a.id, e.outcome, e.cause, e.outcome='{UNANSWERED}' AND {_WITNESSED} FROM"
            " work_attempts a LEFT JOIN work_attempt_ends e ON e.attempt=a.id WHERE a.task=? AND"
            " a.source=? AND a.subject=? AND a.basis=? ORDER BY a.id",
            (work.task, work.source, work.subject, work.basis)):
        if outcome == ANSWERED:                        # used, and owed again on what changed
            out = replace(out, last=number)
        elif outcome != UNASKED:
            out = Record(out.attempts + 1, number,
                         out.failed or outcome in (None, FAILED) or bool(witnessed),
                         cause or "its process ended")
    return out


def last(conn: sqlite3.Connection, task: str, source: str, subject: str) -> int:
    """The place in the record of the last attempt, on any basis; 0: none."""
    return conn.execute("SELECT COALESCE(MAX(id), 0) FROM work_attempts WHERE task=? AND source=?"
                        " AND subject=?", (task, source, subject)).fetchone()[0]


def fresh_since_repeat(conn: sqlite3.Connection) -> int:
    """Attempts at fresh work since the last turn of work that had failed before: whose turn is
    next, across passes."""
    asked = ("NOT EXISTS (SELECT 1 FROM work_attempt_ends e WHERE e.attempt=a.id AND"
             f" e.outcome='{UNASKED}')")
    return conn.execute(
        f"SELECT COUNT(*) FROM work_attempts a WHERE a.share='{FRESH}' AND {asked} AND a.id >"
        f" COALESCE((SELECT MAX(a.id) FROM work_attempts a WHERE (a.share='{RETRY}' OR a.repeat=1)"
        f" AND {asked}), 0)"
    ).fetchone()[0]
