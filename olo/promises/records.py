"""olo/promises/records.py — the commitment writer's durable record (Fable's C12, C15, C19).

* ``commitment_outcomes`` — one row for each run of a signal's writer that finished, unique per
  signal, decision and cause: ``decision`` (the decision's own run), ``replay:…`` (a late change
  replayed, named by the outcomes that caused it) or ``audience:…`` (a party who left the
  signal, C9).  ``result`` is ``written``, ``nothing`` (no version needed writing) or
  ``not_required`` (nothing called for the writer, C11).  It lists the promisees not recorded
  because their address is unsettled (C15), each by an opaque reference.
* ``commitment_set_aside`` — a version its source no longer supports.  It stays in history and
  counts in no state.
* ``commitment_replays`` / ``commitment_replays_settled`` — a later signal owed again for one
  counterparty because an outcome changed a commitment of theirs, and the outcome that settled
  it.  Unique per signal, counterparty and triggering outcome.
* ``commitment_failures`` — a signal whose last run failed, for health: when, how often, and the
  kind of failure, never content.  Cleared when the signal's writer finishes.

Every table but the last is append-only.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from typing import Optional

__all__ = [
    "DECISION",
    "NOTHING",
    "NOT_REQUIRED",
    "WRITTEN",
    "Replay",
    "adopt",
    "fail",
    "has_outcome",
    "owe_replay",
    "promisee_reference",
    "replays_owed",
    "set_aside",
    "settle_replays",
    "write_outcome",
]

DECISION = "decision"
WRITTEN, NOTHING, NOT_REQUIRED = "written", "nothing", "not_required"

_DDL = (
    """CREATE TABLE IF NOT EXISTS commitment_outcomes (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT NOT NULL,
    canonical_id  TEXT NOT NULL,
    seq           INTEGER NOT NULL,
    cause         TEXT NOT NULL,
    result        TEXT NOT NULL CHECK (result IN ('written','nothing','not_required')),
    contacts      TEXT NOT NULL,
    unresolved    TEXT NOT NULL,
    evidence      TEXT NOT NULL,
    written_at    TEXT NOT NULL,
    UNIQUE (source, canonical_id, seq, cause)
)""",
    """CREATE TABLE IF NOT EXISTS commitment_set_aside (
    commitment_id  TEXT NOT NULL,
    version        INTEGER NOT NULL,
    outcome_id     INTEGER NOT NULL REFERENCES commitment_outcomes (id),
    PRIMARY KEY (commitment_id, version)
)""",
    """CREATE TABLE IF NOT EXISTS commitment_replays (
    trigger_outcome  INTEGER NOT NULL REFERENCES commitment_outcomes (id),
    source           TEXT NOT NULL,
    canonical_id     TEXT NOT NULL,
    contact_id       TEXT NOT NULL,
    owed_at          TEXT NOT NULL,
    PRIMARY KEY (trigger_outcome, source, canonical_id, contact_id)
)""",
    "CREATE INDEX IF NOT EXISTS idx_commitment_replays_signal ON commitment_replays"
    " (source, canonical_id)",
    """CREATE TABLE IF NOT EXISTS commitment_replays_settled (
    trigger_outcome  INTEGER NOT NULL,
    source           TEXT NOT NULL,
    canonical_id     TEXT NOT NULL,
    contact_id       TEXT NOT NULL,
    outcome_id       INTEGER NOT NULL REFERENCES commitment_outcomes (id),
    PRIMARY KEY (trigger_outcome, source, canonical_id, contact_id),
    FOREIGN KEY (trigger_outcome, source, canonical_id, contact_id)
        REFERENCES commitment_replays (trigger_outcome, source, canonical_id, contact_id)
)""",
    """CREATE TABLE IF NOT EXISTS commitment_failures (
    source        TEXT NOT NULL,
    canonical_id  TEXT NOT NULL,
    failures      INTEGER NOT NULL,
    last_at       TEXT NOT NULL,
    reason        TEXT NOT NULL,
    PRIMARY KEY (source, canonical_id)
)""",
)
_APPEND_ONLY = ("commitment_outcomes", "commitment_set_aside", "commitment_replays",
                "commitment_replays_settled")


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    for ddl in _DDL:
        conn.execute(ddl)
    for table in _APPEND_ONLY:
        for op in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table}"
                f" BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END")


@dataclass(frozen=True, order=True)
class Replay:
    """One replay owed by a signal: the outcome that caused it and the counterparty."""
    trigger: int
    contact_id: str


def has_outcome(conn: sqlite3.Connection, source: str, canonical: str,
                seq: Optional[int] = None) -> bool:
    """Whether the signal's own writer finished for decision *seq* (None: for any)."""
    return conn.execute(
        "SELECT 1 FROM commitment_outcomes WHERE source=? AND canonical_id=? AND cause=?"
        " AND ? IN (seq, -1)",
        (source, canonical, DECISION, -1 if seq is None else seq)).fetchone() is not None


def replays_owed(conn: sqlite3.Connection, source: str, canonical: str) -> frozenset[Replay]:
    return frozenset(Replay(*r) for r in conn.execute(
        "SELECT r.trigger_outcome, r.contact_id FROM commitment_replays r WHERE r.source=? AND"
        " r.canonical_id=? AND NOT EXISTS (SELECT 1 FROM commitment_replays_settled s WHERE"
        " s.trigger_outcome=r.trigger_outcome AND s.source=r.source AND"
        " s.canonical_id=r.canonical_id AND s.contact_id=r.contact_id)", (source, canonical)))


def promisee_reference(source: str, canonical: str, address: str) -> str:
    """An unsettled promisee's reference in an outcome (C15): it names no address."""
    digest = hashlib.sha256(json.dumps([source, canonical, address]).encode()).hexdigest()
    return f"promisee_{digest[:16]}"


def write_outcome(conn: sqlite3.Connection, source: str, canonical: str, seq: int, cause: str,
                  result: str, now: str, *, contacts: tuple[str, ...] = (),
                  unresolved: tuple[str, ...] = (), evidence: str = "{}") -> int:
    """Inside the caller's transaction; a second outcome for one signal, decision and cause is
    refused by the database (C12)."""
    return conn.execute(
        "INSERT INTO commitment_outcomes (source, canonical_id, seq, cause, result, contacts,"
        " unresolved, evidence, written_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (source, canonical, seq, cause, result, json.dumps(sorted(contacts)),
         json.dumps(sorted(unresolved)), evidence, now)).lastrowid


def set_aside(conn: sqlite3.Connection, commitment_id: str, versions: tuple[int, ...],
              outcome_id: int) -> None:
    for version in versions:
        conn.execute("INSERT INTO commitment_set_aside (commitment_id, version, outcome_id)"
                     " VALUES (?,?,?)", (commitment_id, version, outcome_id))


def owe_replay(conn: sqlite3.Connection, trigger: int, source: str, canonical: str,
               contact_id: str, now: str) -> None:
    conn.execute("INSERT INTO commitment_replays (trigger_outcome, source, canonical_id,"
                 " contact_id, owed_at) VALUES (?,?,?,?,?)",
                 (trigger, source, canonical, contact_id, now))


def settle_replays(conn: sqlite3.Connection, source: str, canonical: str,
                   replays: frozenset[Replay], outcome_id: int) -> None:
    for r in sorted(replays):
        conn.execute("INSERT INTO commitment_replays_settled (trigger_outcome, source,"
                     " canonical_id, contact_id, outcome_id) VALUES (?,?,?,?,?)",
                     (r.trigger, source, canonical, r.contact_id, outcome_id))


def fail(conn: sqlite3.Connection, source: str, canonical: str, reason: str, now: str) -> None:
    """Note a failed run, in its own transaction (health only: the outcome stays owed)."""
    from olo.memory.schema import write_transaction
    with write_transaction(conn, "commitment_failure"):
        conn.execute(
            "INSERT INTO commitment_failures (source, canonical_id, failures, last_at, reason)"
            " VALUES (?,?,1,?,?) ON CONFLICT(source, canonical_id) DO UPDATE SET"
            " failures=failures+1, last_at=excluded.last_at, reason=excluded.reason",
            (source, canonical, now, reason[:200]))
