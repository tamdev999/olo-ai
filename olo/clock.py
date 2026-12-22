"""olo/clock.py — the clock: a due signal for each commitment whose time has come (Fable's W8, A6,
A20, C8, C19.3, C20.2; specification §6, The clock).

``fire`` is the scheduled scan.  For each commitment ``due_commitments`` finds due it stores one
due signal, and with it the firing record, in one transaction that reads the commitment's
eligibility again: a crash leaves both or neither, and nothing that changed since the scan fires.

* **Once (W8).**  A firing is identified by its commitment and the instant it was due, however
  that instant is written.  The database refuses a second.  Neither whether it was late nor the
  message that states the due time is part of it, so neither can fire it again.
* **A signal like any other.**  It is a canonical signal of the source whose message states the
  due time, at that time, so that source's boundary governs it (A6).  Its audience is the
  commitment's counterparty and no one is its author.  Discovery decides it by the same
  candidates and questions; the counterparty has open work, so Jev alone never dismisses it (M7).
* **What it says (A30).**  Whose commitment is due and when, and what has been recorded of the
  commitment since: stated by code when it is read, never stored and never by a model.  The
  promise's own words are in the counterparty's open commitments, as any request reads them.
* **Unsettled (C19.3).**  While the counterparty's commitments are unsettled an undecided due
  signal waits, and its words are in no request (``held``).
* **Late (A20).**  Attribution only: the flag may overstate and never understates.  The firing
  record's answer stands once there is one, so a commitment that fired on time is never late.

A due signal is no message: it is not an interaction with the counterparty, has no entry in their
timeline and is no document of memory, where the commitment itself is.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Optional

__all__ = ["KIND", "Firing", "adopt", "concerns", "fire", "fired", "held", "says", "summary"]

KIND = "clock.due"

_DDL = (
    """CREATE TABLE IF NOT EXISTS clock_firings (
    commitment_id  TEXT NOT NULL,
    due_at         TEXT NOT NULL,
    version        INTEGER NOT NULL,
    contact_id     TEXT NOT NULL,
    source         TEXT NOT NULL,
    canonical_id   TEXT NOT NULL,
    late           INTEGER NOT NULL CHECK (late IN (0, 1)),
    fired_at       TEXT NOT NULL,
    PRIMARY KEY (commitment_id, due_at),
    UNIQUE (source, canonical_id)
)""",
    *(f"CREATE TRIGGER IF NOT EXISTS clock_firings_no_{op.lower()} BEFORE {op} ON clock_firings"
      " BEGIN SELECT RAISE(ABORT, 'clock_firings is append-only'); END"
      for op in ("UPDATE", "DELETE")),
)


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    for ddl in _DDL:
        conn.execute(ddl)


@dataclass(frozen=True)
class Firing:
    commitment_id: str
    #: The due instant, in UTC.
    due_at: str
    #: The commitment's version when it fired.
    version: int
    contact_id: str
    source: str
    canonical_id: str
    late: bool
    fired_at: str


_COLUMNS = "commitment_id, due_at, version, contact_id, source, canonical_id, late, fired_at"


def _firing(row: Optional[sqlite3.Row]) -> Optional[Firing]:
    return Firing(*tuple(row)[:6], bool(row[6]), row[7]) if row else None


def _instant(value: str) -> str:
    """One instant, one text, whatever offset it was stated with."""
    from olo.signals import format_utc
    return format_utc(datetime.fromisoformat(value).astimezone(UTC))


def fired(conn: sqlite3.Connection, commitment_id: str, due_at: str) -> Optional[Firing]:
    """The firing of this commitment at this due time, or None."""
    return _firing(conn.execute(
        f"SELECT {_COLUMNS} FROM clock_firings WHERE commitment_id=? AND due_at=?",
        (commitment_id, _instant(due_at))).fetchone())


def concerns(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[Firing]:
    """The firing a due signal records (None: another signal).  A database read before its upgrade
    has none."""
    from olo.participants import _has_table
    if not _has_table(conn, "clock_firings"):
        return None
    return _firing(conn.execute(
        f"SELECT {_COLUMNS} FROM clock_firings WHERE source=? AND canonical_id=?",
        (source, canonical)).fetchone())


# ── Firing ───────────────────────────────────────────────────────────────────

def _store(conn: sqlite3.Connection, f: Firing, run_id: str) -> None:
    """The due signal, its settled identity, and the firing record."""
    from olo.participants import record_participants
    from olo.signals import NormalizedSignal, canonical_json
    signal = NormalizedSignal(f.source, f.canonical_id, KIND, datetime.fromisoformat(f.due_at),
                              None, {"commitment_id": f.commitment_id, "due_at": f.due_at})
    conn.execute(
        "INSERT INTO signals (source, external_id, kind, occurred_at, subject, payload,"
        " content_sha256, schema_version, ingested_at, run_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (f.source, f.canonical_id, KIND, f.due_at, None, canonical_json(dict(signal.payload)),
         signal.content_sha256(), signal.schema_version, f.fired_at, run_id))
    conn.execute(
        "INSERT INTO signal_resolution (signal_id, source, identity_status, commitment_status,"
        " created_at, updated_at) VALUES (?,?,'resolved','skipped',?,?)",
        (f.canonical_id, f.source, f.fired_at, f.fired_at))
    record_participants(conn, f.source, f.canonical_id, {f.contact_id: "counterparty"})
    conn.execute(f"INSERT INTO clock_firings ({_COLUMNS}) VALUES (?,?,?,?,?,?,?,?)",
                 (f.commitment_id, f.due_at, f.version, f.contact_id, f.source, f.canonical_id,
                  int(f.late), f.fired_at))


def fire(conn: sqlite3.Connection, now: str, run_id: str) -> list[Firing]:
    """Fire everything due at *now* that has not fired, earliest due first, as work of the run
    *run_id*; returns what fired."""
    from olo.memory.business_commitments import due_commitments, due_sources
    from olo.memory.schema import write_transaction
    out = []
    for found in due_commitments(conn, now):
        if fired(conn, found.commitment_id, found.due_at):
            continue
        with write_transaction(conn, "clock_firing"):
            due = next((d for d in due_commitments(conn, now, found.contact_id)
                        if (d.commitment_id, d.due_at) == (found.commitment_id, found.due_at)),
                       None)
            if due is None or fired(conn, due.commitment_id, due.due_at):
                continue                               # it moved on, or another run fired it
            at = _instant(due.due_at)
            source, _ = due_sources(conn, due.contact_id)[due.commitment_id]
            f = Firing(due.commitment_id, at, due.version, due.contact_id, source,
                       f"due:{due.commitment_id}:{at}", due.late, now)
            _store(conn, f, run_id)
            out.append(f)
    return out


# ── Reading a due signal ─────────────────────────────────────────────────────

def held(conn: sqlite3.Connection, source: str, canonical: str) -> bool:
    """Whether this is a due signal of a counterparty whose commitments are unsettled (C19.3)."""
    from olo.memory.business_commitments import unsettled_counterparties
    f = concerns(conn, source, canonical)
    return f is not None and f.contact_id in unsettled_counterparties(conn, f.contact_id)


_SINCE = {
    "fulfilled": " The business has since been recorded as having kept it.",
    "withdrawn": " The business has since taken it back.",
    "retracted": " No message supports it any longer.",
}


def _since(conn: sqlite3.Connection, f: Firing, now: str) -> str:
    """What has been recorded of the commitment since it was due at that time."""
    from olo.discovery.candidates import words
    from olo.memory.business_commitments import current_commitment
    c = current_commitment(conn, f.commitment_id)
    if c.status != "open":
        return _SINCE[c.status]
    if not c.due_at:
        return " It has since had no due time."
    if _instant(c.due_at) != f.due_at:
        return f" It has since been given another due time: {words(conn, c.due_at, now)}."
    return ""


def says(conn: sqlite3.Connection, f: Firing, now: str) -> str:
    """The due signal's words, as a reader of the counterparty's record is given them."""
    from olo.discovery.candidates import words
    row = conn.execute("SELECT display_name FROM contacts WHERE id=?", (f.contact_id,)).fetchone()
    who = (row[0] if row else "") or "this counterparty"
    return (f"A commitment the business made to {who} has reached its due time:"
            f" {words(conn, f.due_at, now)}.{_since(conn, f, now)}")


def summary(conn: sqlite3.Connection) -> dict[str, int]:
    """Due signals fired, and at most how many of them late (A20: an upper bound)."""
    (total, late) = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(late), 0) FROM clock_firings").fetchone()
    return {"fired": total, "late_at_most": late}
