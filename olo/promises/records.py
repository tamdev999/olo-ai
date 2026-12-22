"""olo/promises/records.py — the commitment writer's durable record (Fable's C12, C15, C19,
C19.6).

* ``commitment_outcomes`` — one row for each run of a signal's writer that finished, unique per
  signal, decision and cause: ``decision`` (the decision's own run), ``replay:…`` (a late change
  replayed, named by the outcomes that caused it) or ``invalidation:…`` (what the signal asserts
  is no longer supported, named by the facts that say so: its direction and audience; C20.5), or
  ``purge:…`` (the replays it owed when the owner purged its content, released: it covers no one,
  so what the signal asserts stands; A30).
  ``result`` is ``written``, ``nothing`` (no version needed writing) or
  ``not_required`` (nothing called for the writer, C11).  ``contacts`` are the counterparties it
  covered (C19.6b).  It lists the promisees not recorded because their address is unsettled
  (C15), each by an opaque reference.
* ``commitment_assertions`` — what the outcome's signal says of each commitment it touches:
  made it, changed it, kept it or took it back (C19.6a), recorded whether or not that changed
  anything.  A signal's *standing* assertions for a counterparty are those of its latest outcome
  that covered them, so one that covered them and asserts nothing removes the earlier ones, and
  one that did not cover them leaves theirs alone (C19.6b).  A commitment's state follows from
  the standing assertions on it that its signals still support (C20.1, C20.6;
  olo.promises.chronology).  ``worded_by`` names the outcome whose extraction gave the promise its
  words, when a later run of the same message kept them.
* ``commitment_replays`` / ``commitment_replays_settled`` — a later signal owed again for one
  counterparty because an outcome changed a commitment of theirs, and the outcome that settled
  it.  Unique per signal, counterparty and triggering outcome.
* ``commitment_unknown_promises`` — a counterparty to whom the outcome's signal refers to a promise
  Olo has no record of (A13).  It is no assertion, and changes no commitment.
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

from olo.memory.business_commitments import check_support, check_terms, supports

__all__ = [
    "CREATE",
    "DECISION",
    "FULFIL",
    "NOTHING",
    "NOT_REQUIRED",
    "UPDATE",
    "WITHDRAW",
    "WRITTEN",
    "Assertion",
    "Replay",
    "accountable_signals",
    "adopt",
    "asserted_by",
    "asserters",
    "counterparties_owed_a_replay",
    "fail",
    "has_outcome",
    "note_unknown",
    "owe_replay",
    "owing_replays",
    "promisee_reference",
    "replays_owed",
    "settle_replays",
    "standing_on",
    "standing_signals",
    "unknown_promises",
    "worded_before",
    "write_assertion",
    "write_outcome",
]

DECISION = "decision"
WRITTEN, NOTHING, NOT_REQUIRED = "written", "nothing", "not_required"
#: What a message asserts of a commitment (C19.6a).
CREATE, UPDATE, FULFIL, WITHDRAW = "create", "update", "fulfil", "withdraw"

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
    """CREATE TABLE IF NOT EXISTS commitment_assertions (
    outcome_id     INTEGER NOT NULL REFERENCES commitment_outcomes (id),
    commitment_id  TEXT NOT NULL REFERENCES business_commitments (id),
    effect         TEXT NOT NULL CHECK (effect IN ('create','update','fulfil','withdraw')),
    promise        TEXT,
    due_at         TEXT,
    derived_by     TEXT NOT NULL,
    worded_by      INTEGER REFERENCES commitment_outcomes (id),
    PRIMARY KEY (outcome_id, commitment_id),
    CHECK ((effect IN ('create','update')) = (promise IS NOT NULL)),
    CHECK (promise IS NOT NULL OR due_at IS NULL)
)""",
    "CREATE INDEX IF NOT EXISTS idx_commitment_assertions_commitment ON commitment_assertions"
    " (commitment_id)",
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
    """CREATE TABLE IF NOT EXISTS commitment_unknown_promises (
    outcome_id  INTEGER NOT NULL REFERENCES commitment_outcomes (id),
    contact_id  TEXT NOT NULL,
    PRIMARY KEY (outcome_id, contact_id)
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
_APPEND_ONLY = ("commitment_outcomes", "commitment_assertions", "commitment_replays",
                "commitment_replays_settled", "commitment_unknown_promises")


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    from olo.store import _add_missing_columns
    for ddl in _DDL:
        conn.execute(ddl)
    _add_missing_columns(conn, "commitment_assertions", (
        ("worded_by", "INTEGER REFERENCES commitment_outcomes (id)"),))
    for table in _APPEND_ONLY:
        for op in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table}"
                f" BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END")


@dataclass(frozen=True)
class Assertion:
    """What one message says of one commitment.  ``promise`` and ``due_at`` are the terms a
    ``create`` or ``update`` gives it; None for the others."""
    effect: str
    promise: Optional[str]
    due_at: Optional[str]
    derived_by: str
    #: The outcome whose extraction worded the promise (A35): an assertion kept by a later run of
    #: its message is a copy of those words.  None: this one's own, or no words.
    worded_by: Optional[int] = None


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


def counterparties_owed_a_replay(conn: sqlite3.Connection,
                                 contact_id: Optional[str] = None) -> frozenset[str]:
    """C19.3: everyone a replay is owed for (*contact_id*: that one alone)."""
    return frozenset(r[0] for r in conn.execute(
        "SELECT DISTINCT r.contact_id FROM commitment_replays r WHERE ? IN ('', r.contact_id) AND"
        " NOT EXISTS (SELECT 1 FROM commitment_replays_settled s WHERE"
        " s.trigger_outcome=r.trigger_outcome AND s.source=r.source AND"
        " s.canonical_id=r.canonical_id AND s.contact_id=r.contact_id)", (contact_id or "",)))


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


def write_assertion(conn: sqlite3.Connection, outcome_id: int, commitment_id: str,
                    contact_id: str, a: Assertion, source_handle: str) -> None:
    """Inside the caller's transaction.  Refused unless the message supports it now (C20.1) and
    the commitment is this counterparty's and not retracted (C16)."""
    check_support(conn, commitment_id, contact_id, source_handle)
    if a.promise is not None:
        check_terms(a.promise, a.due_at)
    conn.execute("INSERT INTO commitment_assertions (outcome_id, commitment_id, effect, promise,"
                 " due_at, derived_by, worded_by) VALUES (?,?,?,?,?,?,?)",
                 (outcome_id, commitment_id, a.effect, a.promise, a.due_at, a.derived_by,
                  a.worded_by))


#: C19.6b: the latest outcome of the signal that covered the commitment's counterparty.
_STANDING = (" FROM commitment_assertions a JOIN commitment_outcomes o ON o.id=a.outcome_id JOIN"
             " business_commitments c ON c.id=a.commitment_id WHERE NOT EXISTS (SELECT 1 FROM"
             " commitment_outcomes l, json_each(l.contacts) k WHERE l.source=o.source AND"
             " l.canonical_id=o.canonical_id AND l.id>o.id AND k.value=c.contact_id)")


def standing_on(conn: sqlite3.Connection,
                commitment_id: str) -> list[tuple[str, str, Assertion]]:
    """The standing assertions on a commitment: ``(source, canonical id, assertion)``."""
    return [(r[0], r[1], Assertion(*r[2:])) for r in conn.execute(
        "SELECT o.source, o.canonical_id, a.effect, a.promise, a.due_at, a.derived_by, CASE WHEN"
        f" a.promise IS NOT NULL THEN COALESCE(a.worded_by, a.outcome_id) END{_STANDING}"
        " AND a.commitment_id=?", (commitment_id,)).fetchall()]


@dataclass(frozen=True)
class Worded:
    """One message's assertion that gave a commitment its terms."""
    source: str
    canonical: str
    promise: str
    due_at: Optional[str]
    worded_by: int
    #: The message supports what it asserts, by the records as they now stand (C20.1).
    supported: bool


def worded_before(conn: sqlite3.Connection, commitment_id: str,
                  outcome_id: Optional[int]) -> list[Worded]:
    """The assertions giving a commitment terms that stood until *outcome_id* was written; None:
    that stand now."""
    until = 2 ** 63 - 1 if outcome_id is None else outcome_id
    return [Worded(*r[:5], supports(conn, r[0], r[1], r[5])) for r in conn.execute(
        "SELECT o.source, o.canonical_id, a.promise, a.due_at, COALESCE(a.worded_by,"
        " a.outcome_id), c.contact_id FROM commitment_assertions a JOIN commitment_outcomes o ON"
        " o.id=a.outcome_id JOIN business_commitments c ON c.id=a.commitment_id WHERE"
        " a.commitment_id=? AND a.promise IS NOT NULL AND o.id<? AND NOT EXISTS (SELECT 1 FROM"
        " commitment_outcomes l, json_each(l.contacts) k WHERE l.source=o.source AND"
        " l.canonical_id=o.canonical_id AND l.id>o.id AND l.id<? AND k.value=c.contact_id)",
        (commitment_id, until, until)).fetchall()]


def asserted_by(conn: sqlite3.Connection, source: str, canonical: str) -> list[tuple[str, str]]:
    """``(contact id, commitment id)`` of each standing assertion of a signal."""
    return [(r[0], r[1]) for r in conn.execute(
        f"SELECT c.contact_id, c.id{_STANDING} AND o.source=? AND o.canonical_id=?",
        (source, canonical)).fetchall()]


def standing_signals(conn: sqlite3.Connection,
                     contact_id: Optional[str] = None) -> list[tuple[str, str, str]]:
    """``(contact id, source, canonical id)`` of every counterparty (or *contact_id* alone) and
    signal with a standing assertion on a commitment of theirs, supported or not."""
    return [tuple(r) for r in conn.execute(
        f"SELECT DISTINCT c.contact_id, o.source, o.canonical_id{_STANDING} AND"
        " ? IN ('', c.contact_id)", (contact_id or "",)).fetchall()]


def accountable_signals(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """Every signal with a standing assertion or a replay owed: all a change of its records can
    leave unsupported."""
    return {(source, canonical) for _, source, canonical in standing_signals(conn)
            } | owing_replays(conn)


def owing_replays(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """Every signal that owes a replay."""
    return {(r[0], r[1]) for r in conn.execute(
        "SELECT DISTINCT r.source, r.canonical_id FROM commitment_replays r WHERE NOT EXISTS"
        " (SELECT 1 FROM commitment_replays_settled s WHERE"
        " s.trigger_outcome=r.trigger_outcome AND s.source=r.source AND"
        " s.canonical_id=r.canonical_id AND s.contact_id=r.contact_id)").fetchall()}


def asserters(conn: sqlite3.Connection, contact_id: str) -> list[tuple[str, str]]:
    """Every signal with a standing assertion on a commitment to *contact_id*."""
    return [(source, canonical) for _, source, canonical in standing_signals(conn, contact_id)]


def note_unknown(conn: sqlite3.Connection, outcome_id: int, contact_id: str) -> None:
    """Inside the outcome's transaction (A13)."""
    conn.execute("INSERT INTO commitment_unknown_promises (outcome_id, contact_id) VALUES (?,?)",
                 (outcome_id, contact_id))


def unknown_promises(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    """``(source, canonical id, contact id)`` of each reference to a promise Olo has no record
    of, by the signal's latest outcome that covered them."""
    return [tuple(r) for r in conn.execute(
        "SELECT o.source, o.canonical_id, u.contact_id FROM commitment_unknown_promises u JOIN"
        " commitment_outcomes o ON o.id=u.outcome_id WHERE NOT EXISTS (SELECT 1 FROM"
        " commitment_outcomes l, json_each(l.contacts) k WHERE l.source=o.source AND"
        " l.canonical_id=o.canonical_id AND l.id>o.id AND k.value=u.contact_id)"
        " ORDER BY o.id, u.contact_id").fetchall()]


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
