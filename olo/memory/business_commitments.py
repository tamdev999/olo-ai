"""Business commitments: what the business promised a counterparty (specification §5).

A commitment is one counterparty (C1: a promise to several people is one commitment for each),
the promise in free text, an optional due time, a status, and derived provenance.  There are no
fields per kind of promise.  A correction is a new version; nothing is overwritten.  A
commitment is derived, never provider state, and authorises nothing.

* **Source.**  Each version names the signal its state comes from: the latest business-side
  message that made, changed, kept or took back the promise and still stands.  A retraction
  names the message whose promise no longer does.
* **Status.**  ``open``, ``fulfilled``, ``withdrawn`` (the business took the promise back) or
  ``retracted`` (recorded in error, or no longer supported by its source; C8).  Retracted is
  terminal: such a commitment is never a candidate, never due, and its projected document is
  retired.  Its counterparty never changes.
* **Unsettled (C19.3).**  While a counterparty owes a replay (olo.promises), all of their
  commitments are unsettled: not due, not shown to discovery, not projected.
* **Due.**  ``due_commitments`` is the clock's eligibility rule (W8: a due signal is identified by
  the commitment and its due time).  The clock itself is not built.

The commitment writer is olo.promises: it records what each message supports, and a commitment's
state follows from that (C19.6).  ``append_version`` is the writer's, inside its transaction.
``record_commitment`` writes one validated version of a commitment with no such support: the
writer neither shows it to a model nor changes it, and one of the writer's is refused here.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from olo.memory.provenance import COUNTERPARTY_STATED, DERIVED, signal_provenance

__all__ = ["RETRACTED", "CommitmentRefused", "CommitmentState", "CommitmentVersion",
           "DueCommitment", "append_version", "check_support", "check_terms",
           "commitment_history", "commitments_of",
           "current_commitment", "due_commitments", "record_commitment",
           "unsettled_counterparties"]

RETRACTED = "retracted"
#: What a message can make of a commitment; ``retracted`` is written by rule only (C8).
STATUSES = ("open", "fulfilled", "withdrawn")
MAX_PROMISE = 2000


class CommitmentRefused(ValueError):
    """A commitment version was refused; nothing was written."""


@dataclass(frozen=True)
class CommitmentState:
    """What a version says: the promise, when it is due, and its status."""
    promise: str
    due_at: Optional[str]
    status: str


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
    #: The writer outcome that wrote it (olo.promises); None: recorded directly.
    outcome_id: Optional[int] = None

    @property
    def state(self) -> CommitmentState:
        return CommitmentState(self.promise, self.due_at, self.status)


@dataclass(frozen=True)
class DueCommitment:
    """A commitment whose due time has come: its due signal's identity is the commitment and
    the due time (W8)."""
    commitment_id: str
    due_at: str
    contact_id: str
    version: int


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


def check_terms(promise: Optional[str], due_at: Optional[str]) -> Optional[str]:
    """A promise's text and due time, or CommitmentRefused; returns the due time."""
    if not (promise or "").strip() or len(promise) > MAX_PROMISE:
        raise CommitmentRefused(f"a promise is 1-{MAX_PROMISE} characters of free text")
    return _due(due_at)


def check_support(conn: sqlite3.Connection, commitment_id: str, contact_id: str,
                  source_handle: str) -> None:
    """Whether this message may say anything of this commitment, or CommitmentRefused."""
    current = current_commitment(conn, commitment_id)
    if current is None or current.contact_id != contact_id:
        raise CommitmentRefused("a commitment's counterparty does not change")
    if current.status == RETRACTED:
        raise CommitmentRefused("a retracted commitment is never written again")
    _business_side_source(conn, source_handle, contact_id)


def _business_side_source(conn: sqlite3.Connection, handle: str, contact_id: str) -> str:
    """``sig:<source>:<id>`` of a stored message the business sent to this counterparty (one of
    its participants, decision A), named by its source and external id together (F8)."""
    from olo.participants import is_participant
    from olo.store import signal_by_handle
    signal = signal_by_handle(conn, handle or "")
    if signal is None:
        raise CommitmentRefused(f"{handle!r} names no stored signal (a commitment's source is "
                                "sig:<source>:<signal id>)")
    kind, payload = signal[3], signal[6]
    payload = json.loads(payload) if isinstance(payload, str) else dict(payload)
    from olo.canonical import provenance
    if kind not in ("email.sent", "email.content") or provenance(
            conn, signal[1], signal[2], kind, payload) == COUNTERPARTY_STATED:
        raise CommitmentRefused("a commitment comes from a business-side message")
    if not is_participant(conn, signal[1], signal[2], contact_id):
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
    due_at = check_terms(promise, due_at)
    if status not in STATUSES:
        raise CommitmentRefused(f"status is one of {', '.join(STATUSES)}")
    if not (derived_by or "").strip():
        raise CommitmentRefused("a commitment records what derived it")
    from olo.memory.schema import checked_instant, write_transaction
    if not checked_instant(recorded_at):
        raise CommitmentRefused("recorded_at is an ISO-8601 instant with its offset")
    fields = (promise, due_at, status, _business_side_source(conn, source_handle, contact_id),
              DERIVED, derived_by.strip())
    with write_transaction(conn, "record_commitment"):
        current = current_commitment(conn, commitment_id)
        if current is not None:
            if current.contact_id != contact_id:
                raise CommitmentRefused("a commitment's counterparty does not change")
            if current.status == RETRACTED:
                raise CommitmentRefused("a retracted commitment is never written again")
            if current.outcome_id is not None:
                raise CommitmentRefused("the commitment writer's: its state follows from what"
                                        " its messages support")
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


def append_version(conn: sqlite3.Connection, commitment_id: str, contact_id: str,
                   state: CommitmentState, *, source_handle: str, derived_by: str,
                   recorded_at: str, outcome_id: int) -> CommitmentVersion:
    """The commitment writer's version (inside its transaction; *commitment_id* new or
    existing).  Its state follows from recorded assertions, each checked as it was recorded
    (``check_support``), so its source may be a message since found to be the counterparty's
    whose own outcome is still owed."""
    due_at = check_terms(state.promise, state.due_at)
    if state.status not in (*STATUSES, RETRACTED):
        raise CommitmentRefused(f"status is one of {', '.join((*STATUSES, RETRACTED))}")
    current = current_commitment(conn, commitment_id)
    if current is None:
        if state.status == RETRACTED:
            raise CommitmentRefused("nothing to retract")
        conn.execute("INSERT INTO business_commitments (id, contact_id, created_at)"
                     " VALUES (?,?,?)", (commitment_id, contact_id, recorded_at))
    elif current.contact_id != contact_id:
        raise CommitmentRefused("a commitment's counterparty does not change")
    elif current.status == RETRACTED:
        raise CommitmentRefused("a retracted commitment is never written again")
    conn.execute(
        "INSERT INTO business_commitment_versions (commitment_id, version, promise, due_at,"
        " status, source_handle, provenance, derived_by, recorded_at, outcome_id)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (commitment_id, (current.version if current else 0) + 1, state.promise, due_at,
         state.status, source_handle, DERIVED, derived_by, recorded_at, outcome_id))
    return current_commitment(conn, commitment_id)


_COLUMNS = ("v.commitment_id, c.contact_id, v.version, v.promise, v.due_at, v.status,"
            " v.source_handle, v.provenance, v.derived_by, v.recorded_at, v.outcome_id")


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


def unsettled_counterparties(conn: sqlite3.Connection) -> frozenset[str]:
    """Counterparties owed a replay (C19.3): every commitment of theirs is unsettled until it is
    done.  A database from before the commitment writer owes none."""
    from olo.participants import _has_table
    if not _has_table(conn, "commitment_replays"):
        return frozenset()
    return frozenset(r[0] for r in conn.execute(
        "SELECT DISTINCT contact_id FROM commitment_replays r WHERE NOT EXISTS (SELECT 1 FROM"
        " commitment_replays_settled s WHERE s.trigger_outcome=r.trigger_outcome AND"
        " s.source=r.source AND s.canonical_id=r.canonical_id AND s.contact_id=r.contact_id)"))


def due_commitments(conn: sqlite3.Connection, now: str) -> list[DueCommitment]:
    """The clock's eligibility rule: open commitments whose due time has come at *now*, of
    counterparties owed no replay (C8, C19.3), earliest first.  An unsettled one is left out,
    not lost: a later scan finds it as the replay settles it."""
    moment = datetime.fromisoformat(now)
    unsettled = unsettled_counterparties(conn)
    found = [DueCommitment(c.commitment_id, c.due_at, c.contact_id, c.version)
             for c in commitments_of(conn)
             if c.status == "open" and c.due_at and c.contact_id not in unsettled
             and datetime.fromisoformat(c.due_at) <= moment]
    return sorted(found, key=lambda d: (datetime.fromisoformat(d.due_at), d.commitment_id))
