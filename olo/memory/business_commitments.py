"""Business commitments: what the business promised a counterparty (specification §5).

A commitment is the counterparty, the promise in free text, an optional due time, a status of
open, fulfilled or withdrawn, the handle of the business-side message it came from, and derived
provenance.  There are no fields per kind of promise.  A correction is a new version; nothing is
overwritten.  A commitment is derived, never provider state, and authorises nothing.

X1 builds the store and its validation only.  Its writer (the commitment writer, X2) does not
exist yet, so production holds no commitments; tests write them through ``record_commitment``.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from olo.memory.provenance import COUNTERPARTY_STATED, DERIVED, signal_provenance

__all__ = ["CommitmentRefused", "CommitmentVersion", "commitment_history", "commitments_of",
           "current_commitment", "record_commitment"]

STATUSES = ("open", "fulfilled", "withdrawn")
MAX_PROMISE = 2000


class CommitmentRefused(ValueError):
    """A commitment version was refused; nothing was written."""


@dataclass(frozen=True)
class CommitmentVersion:
    commitment_id: str
    contact_id: str
    version: int
    promise: str
    due_at: Optional[str]
    status: str
    source_handle: str
    provenance: str
    derived_by: str
    recorded_at: str


def _due(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise CommitmentRefused("due_at is an ISO-8601 instant with its offset") from None
    if dt.utcoffset() is None:
        raise CommitmentRefused("due_at is an ISO-8601 instant with its offset")
    return value


def _business_side_source(conn: sqlite3.Connection, handle: str, contact_id: str) -> str:
    """``sig:<source>:<id>`` of a stored message the business sent to this counterparty, named
    by its source and external id together (F8)."""
    from olo.store import signal_by_handle
    signal = signal_by_handle(conn, handle or "")
    if signal is None:
        raise CommitmentRefused(f"{handle!r} names no stored signal (a commitment's source is "
                                "sig:<source>:<signal id>)")
    kind, payload = signal[3], signal[6]
    payload = json.loads(payload) if isinstance(payload, str) else dict(payload)
    if kind not in ("email.sent", "email.content") or signal_provenance(
            kind, payload) == COUNTERPARTY_STATED:
        raise CommitmentRefused("a commitment comes from a business-side message")
    row = conn.execute("SELECT identity_status, contact_id FROM signal_resolution"
                       " WHERE source=? AND signal_id=?", (signal[1], signal[2])).fetchone()
    if row is None or row[0] != "resolved" or row[1] != contact_id:
        raise CommitmentRefused("the source message is not verified as this counterparty's")
    return handle


def record_commitment(
    conn: sqlite3.Connection, commitment_id: str, *, contact_id: str, promise: str,
    status: str, source_handle: str, derived_by: str, recorded_at: str,
    due_at: Optional[str] = None,
) -> CommitmentVersion:
    """Record a version of *commitment_id* (created by its first version).  A version identical
    to the current one is not written again.  Raises CommitmentRefused, writing nothing."""
    if not commitment_id or len(commitment_id) > 64 or not commitment_id.replace(
            "-", "").replace("_", "").isalnum():
        raise CommitmentRefused("a commitment id is 1-64 letters, digits, '-' or '_'")
    if not conn.execute("SELECT 1 FROM contacts WHERE id=?", (contact_id,)).fetchone():
        raise CommitmentRefused("a commitment's counterparty is in the rolodex")
    if not (promise or "").strip() or len(promise) > MAX_PROMISE:
        raise CommitmentRefused(f"a promise is 1-{MAX_PROMISE} characters of free text")
    if status not in STATUSES:
        raise CommitmentRefused(f"status is one of {', '.join(STATUSES)}")
    if not (derived_by or "").strip():
        raise CommitmentRefused("a commitment records what derived it")
    from olo.memory.schema import checked_instant, write_transaction
    if not checked_instant(recorded_at):
        raise CommitmentRefused("recorded_at is an ISO-8601 instant with its offset")
    fields = (promise, _due(due_at), status, _business_side_source(conn, source_handle, contact_id),
              DERIVED, derived_by.strip())
    with write_transaction(conn, "record_commitment"):
        current = current_commitment(conn, commitment_id)
        if current is not None:
            if current.contact_id != contact_id:
                raise CommitmentRefused("a commitment's counterparty does not change")
            if (current.promise, current.due_at, current.status, current.source_handle,
                    current.provenance, current.derived_by) == fields:
                return current
        if current is None:
            conn.execute("INSERT INTO business_commitments (id, contact_id, created_at)"
                         " VALUES (?,?,?)", (commitment_id, contact_id, recorded_at))
        conn.execute(
            "INSERT INTO business_commitment_versions (commitment_id, version, promise, due_at,"
            " status, source_handle, provenance, derived_by, recorded_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (commitment_id, (current.version if current else 0) + 1, *fields, recorded_at))
    return current_commitment(conn, commitment_id)


_COLUMNS = ("v.commitment_id, c.contact_id, v.version, v.promise, v.due_at, v.status,"
            " v.source_handle, v.provenance, v.derived_by, v.recorded_at")


def commitment_history(conn: sqlite3.Connection, commitment_id: str) -> list[CommitmentVersion]:
    return [CommitmentVersion(*tuple(r)) for r in conn.execute(
        f"SELECT {_COLUMNS} FROM business_commitment_versions v JOIN business_commitments c"
        " ON c.id = v.commitment_id WHERE v.commitment_id=? ORDER BY v.version",
        (commitment_id,))]


def current_commitment(conn: sqlite3.Connection, commitment_id: str) -> Optional[CommitmentVersion]:
    history = commitment_history(conn, commitment_id)
    return history[-1] if history else None


def commitments_of(conn: sqlite3.Connection, contact_id: Optional[str] = None) -> list[CommitmentVersion]:
    """Each commitment's current version (one counterparty's, or every one)."""
    ids = [r[0] for r in conn.execute(
        "SELECT id FROM business_commitments WHERE ? IS NULL OR contact_id=? ORDER BY id",
        (contact_id, contact_id))]
    return [current_commitment(conn, i) for i in ids]
