"""The context-first run store (``olo/context_first.db`` in the business agent's Olo home).

A **run** is one triggered turn of the business agent, bound when the trigger starts it to one
verified customer, the commitment their request is recorded on, and their email (its text, as
the only record of what they said).  The model never names a customer: the tools read the run.

A **handle** is a name a tool issued in this run for a fact it read (``appt_h1``: an
appointment at a ledger version; ``slot_h7``: a slot Olo listed free; ``thread_h1``: the
customer's email thread; ``mem_h2``: a memory).  A proposal may refer to facts only by the
handles issued in its own run, so the model never types an id, a timestamp or a recipient.

Every submission is kept with its verdict (audit evidence).  A clarification the agent
proposed is indexed (``offer_index``: which executor request, for which customer and
appointment version), so the run the customer's answer starts can find it; what was offered
is the executor's record of that request (its approved body and the note beside it), read
back through the executor, never copied here.

Additive: nothing here is the ledger or a commitment to a customer, and nothing in the ledger
or the executor reads it.  Tables (docs/olo/m4/CONTEXT_FIRST.md, "The run store"):

- ``meta``         the schema version.
- ``runs``         one row per run: its customer, commitment, email, counts and outcome.
- ``handles``      the facts each run's tools issued, by handle.
- ``submissions``  every envelope submitted and its verdict (audit evidence only).
- ``offer_index``  request ids of the clarifications proposed (schema 2).
- ``offers``       schema 1's copy of offered slots: no longer written or read (kept, not
                   dropped, so a schema-1 store migrates without losing audit rows).
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

__all__ = [
    "PREFIX",
    "Run",
    "connect",
    "get_run",
    "index_offer",
    "issue",
    "offers_for",
    "open_run",
    "record_submission",
    "resolve",
    "settle",
    "store_path",
    "tally",
]

SCHEMA_VERSION = 2

#: Handle kinds and the prefix their handles carry.
PREFIX = {"appointment": "appt", "slot": "slot", "thread": "thread", "memory": "mem"}

_DDL = """
CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
    run_id        TEXT PRIMARY KEY,
    contact_id    TEXT NOT NULL,
    commitment_id TEXT NOT NULL,
    source_doc_id TEXT NOT NULL,
    message       TEXT NOT NULL,
    sent_at       TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    rejections    INTEGER NOT NULL DEFAULT 0,
    objections    INTEGER NOT NULL DEFAULT 0,
    outcome       TEXT,
    request_id    TEXT
);
CREATE TABLE IF NOT EXISTS handles (
    run_id    TEXT NOT NULL REFERENCES runs(run_id),
    handle    TEXT NOT NULL,
    kind      TEXT NOT NULL,
    ref       TEXT NOT NULL,
    issued_at TEXT NOT NULL,
    PRIMARY KEY (run_id, handle)
);
CREATE TABLE IF NOT EXISTS submissions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     TEXT NOT NULL REFERENCES runs(run_id),
    at         TEXT NOT NULL,
    envelope   TEXT NOT NULL,
    verdict    TEXT NOT NULL,
    request_id TEXT
);
CREATE TABLE IF NOT EXISTS offers (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id        TEXT NOT NULL REFERENCES runs(run_id),
    contact_id    TEXT NOT NULL,
    commitment_id TEXT NOT NULL,
    request_id    TEXT NOT NULL,
    slots         TEXT NOT NULL,
    offered_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS offer_index (
    request_id    TEXT PRIMARY KEY,
    run_id        TEXT NOT NULL REFERENCES runs(run_id),
    contact_id    TEXT NOT NULL,
    commitment_id TEXT NOT NULL,
    version       INTEGER,
    offered_at    TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class Run:
    run_id: str
    contact_id: str
    commitment_id: str
    source_doc_id: str
    message: str
    sent_at: str
    started_at: str
    rejections: int
    objections: int
    outcome: Optional[str]
    request_id: Optional[str] = None  # the proposal it ended with, if any


def store_path() -> Path:
    from olo.paths import olo_home

    return olo_home() / "context_first.db"


def connect(path: Path) -> sqlite3.Connection:
    """The store at *path* (created private to this OS user), its schema in place."""
    if not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    conn = sqlite3.connect(path, isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(_DDL)
    conn.execute("INSERT INTO meta VALUES ('schema_version', ?) ON CONFLICT(name) DO UPDATE"
                 " SET value=excluded.value", (str(SCHEMA_VERSION),))
    return conn


def _iso(at: datetime) -> str:
    return at.isoformat()


def open_run(conn: sqlite3.Connection, *, contact_id: str, commitment_id: str,
             source_doc_id: str, message: str, sent_at: str, now: datetime) -> Run:
    """A new run, its customer's email thread issued as ``thread_h1``."""
    run_id = "run_" + secrets.token_hex(12)
    conn.execute(
        "INSERT INTO runs (run_id, contact_id, commitment_id, source_doc_id, message, sent_at,"
        " started_at) VALUES (?,?,?,?,?,?,?)",
        (run_id, contact_id, commitment_id, source_doc_id, message, sent_at, _iso(now)))
    issue(conn, run_id, "thread", {"commitment_id": commitment_id,
                                   "source_doc_id": source_doc_id}, now)
    run = get_run(conn, run_id)
    assert run is not None
    return run


def get_run(conn: sqlite3.Connection, run_id: str) -> Optional[Run]:
    row = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if row is None:
        return None
    return Run(**{k: row[k] for k in Run.__dataclass_fields__})


def issue(conn: sqlite3.Connection, run_id: str, kind: str, ref: dict[str, Any],
          now: datetime) -> str:
    """The handle for *ref* in this run: the one already issued for the same fact, or a new
    one (``appt_h1``, ``appt_h2``, ...)."""
    prefix = PREFIX[kind]
    text = json.dumps(ref, sort_keys=True)
    same = conn.execute("SELECT handle FROM handles WHERE run_id=? AND kind=? AND ref=?",
                        (run_id, kind, text)).fetchone()
    if same is not None:
        return str(same[0])
    count = conn.execute("SELECT count(*) FROM handles WHERE run_id=? AND kind=?",
                         (run_id, kind)).fetchone()[0]
    handle = f"{prefix}_h{count + 1}"
    conn.execute("INSERT INTO handles VALUES (?,?,?,?,?)",
                 (run_id, handle, kind, text, _iso(now)))
    return handle


def resolve(conn: sqlite3.Connection, run_id: str, handle: Any, kind: str
            ) -> Optional[dict[str, Any]]:
    """What *handle* names, when this run issued it for a fact of *kind*; else None."""
    if not isinstance(handle, str):
        return None
    row = conn.execute("SELECT ref FROM handles WHERE run_id=? AND handle=? AND kind=?",
                       (run_id, handle, kind)).fetchone()
    return json.loads(row[0]) if row is not None else None


_TALLY = {
    "rejection": ("UPDATE runs SET rejections = rejections + 1 WHERE run_id=?",
                  "SELECT rejections FROM runs WHERE run_id=?"),
    "objection": ("UPDATE runs SET objections = objections + 1 WHERE run_id=?",
                  "SELECT objections FROM runs WHERE run_id=?"),
}


def tally(conn: sqlite3.Connection, run_id: str, what: str) -> int:
    """Count one more rejection or critic objection for the run; the new count."""
    bump, read = _TALLY[what]
    conn.execute(bump, (run_id,))
    return int(conn.execute(read, (run_id,)).fetchone()[0])


def record_submission(conn: sqlite3.Connection, run_id: str, envelope: Any,
                      verdict: dict[str, Any], request_id: Optional[str],
                      now: datetime) -> None:
    conn.execute("INSERT INTO submissions (run_id, at, envelope, verdict, request_id)"
                 " VALUES (?,?,?,?,?)",
                 (run_id, _iso(now), json.dumps(envelope, default=str)[:20000],
                  json.dumps(verdict, default=str), request_id))


def settle(conn: sqlite3.Connection, run_id: str, outcome: str,
           request_id: Optional[str]) -> None:
    conn.execute("UPDATE runs SET outcome=?, request_id=? WHERE run_id=? AND outcome IS NULL",
                 (outcome, request_id, run_id))


def index_offer(conn: sqlite3.Connection, run: Run, request_id: str, version: Optional[int],
                now: datetime) -> None:
    """Index the clarification *request_id* the run proposed (once: a retry adds nothing)."""
    conn.execute("INSERT OR IGNORE INTO offer_index VALUES (?,?,?,?,?,?)",
                 (request_id, run.run_id, run.contact_id, run.commitment_id, version,
                  _iso(now)))


def offers_for(conn: sqlite3.Connection, contact_id: str, since: datetime,
               most: int = 5) -> list[dict[str, Any]]:
    """The clarifications proposed for this customer since *since*, newest first: where to
    read each (its request id), the appointment and its version when it was proposed."""
    rows = conn.execute("SELECT request_id, commitment_id, version, offered_at FROM offer_index"
                        " WHERE contact_id=? AND offered_at >= ? ORDER BY offered_at DESC"
                        " LIMIT ?", (contact_id, _iso(since), most))
    return [dict(r) for r in rows]
