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
* **Support is a current fact (C20.1).**  What a message asserts of a commitment is supported
  only while the message is, by the records as they now stand, the business's own and addressed
  to that counterparty (``supports``).  It is read where it is used, and waits for no decision.
* **Unsettled (C19.3, C20.2).**  While a counterparty is owed a replay (olo.promises), or
  anything asserted of their commitments is no longer supported, all of their commitments are
  unsettled: not due, not shown to discovery, not projected, not recalled.
* **Due.**  ``due_commitments`` is the clock's eligibility rule (W8: a due signal is identified by
  the commitment and its due time; A6: nothing due before its source was activated);
  olo.clock fires what it finds, once.

The commitment writer is olo.promises: it records what each message supports, and a commitment's
state follows from that (C19.6).  ``append_version`` is the writer's, inside its transaction.
``record_commitment`` writes one validated version of a commitment with no such support: the
writer neither shows it to a model nor changes it, and one of the writer's is refused here.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Optional

from olo.memory.provenance import COUNTERPARTY_STATED, DERIVED, signal_provenance

__all__ = ["RETRACTED", "CommitmentRefused", "CommitmentState", "CommitmentVersion",
           "DueCommitment", "append_version", "check_support", "check_terms",
           "commitment_history", "commitments_of",
           "current_commitment", "due_commitments", "due_sources", "held_commitments",
           "overdue_at_activation",
           "record_commitment", "supports",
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
    #: May have been withheld across its due time (A6, A20): established or settled only after
    #: it.  It may overstate, never understate; it is attribution only (eligibility and W8's
    #: identity never read it), and any count of it is an upper bound.  No start is recorded.
    #: Once it has fired, what the firing recorded.
    late: bool = False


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
    """Whether this message may assert anything of this commitment, or CommitmentRefused."""
    current = current_commitment(conn, commitment_id)
    if current is None or current.contact_id != contact_id:
        raise CommitmentRefused("a commitment's counterparty does not change")
    if current.status == RETRACTED:
        raise CommitmentRefused("a retracted commitment is never written again")
    _supported_source(conn, source_handle, contact_id)


def supports(conn: sqlite3.Connection, source: str, canonical: str, contact_id: str) -> bool:
    """C20.1: whether the message is the business's own (R12) and addressed to this counterparty,
    by the records as they now stand."""
    from olo.canonical import direction
    from olo.discovery.audience import addressees
    return (direction(conn, source, canonical)[0] == "sent"
            and contact_id in addressees(conn, source, canonical))


def _supported_source(conn: sqlite3.Connection, handle: str, contact_id: str) -> None:
    """C20.6: refuse a source whose message does not support what is recorded from it."""
    from olo.canonical import canonical_id
    from olo.store import signal_by_handle
    _business_side_source(conn, handle, contact_id)
    signal = signal_by_handle(conn, handle)
    if not supports(conn, signal[1], canonical_id(signal[3], signal[2]), contact_id):
        raise CommitmentRefused("the source message is not addressed to this counterparty")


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
    existing).  Its source must support it now (C20.6).  A retraction alone names a message
    that no longer does: the one whose promise it takes back."""
    due_at = check_terms(state.promise, state.due_at)
    if state.status not in (*STATUSES, RETRACTED):
        raise CommitmentRefused(f"status is one of {', '.join((*STATUSES, RETRACTED))}")
    if state.status != RETRACTED:
        _supported_source(conn, source_handle, contact_id)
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


def unsettled_counterparties(conn: sqlite3.Connection,
                             contact_id: Optional[str] = None) -> frozenset[str]:
    """Counterparties owed a replay (C19.3), and those of whose commitments a message still
    asserts something it no longer supports (C20.2): every commitment of theirs is unsettled
    until that is done.  *contact_id*: that one alone.  A database from before the commitment
    writer has none."""
    from olo.participants import _has_table
    if not _has_table(conn, "commitment_assertions"):
        return frozenset()
    from olo.promises.records import counterparties_owed_a_replay, standing_signals
    unsettled = set(counterparties_owed_a_replay(conn, contact_id))
    for contact, source, canonical in standing_signals(conn, contact_id):
        if contact not in unsettled and not supports(conn, source, canonical, contact):
            unsettled.add(contact)
    return frozenset(unsettled)


# ── The clock's eligibility (A6) ─────────────────────────────────────────────

def due_sources(conn: sqlite3.Connection, contact_id: str) -> dict[str, tuple[str, str]]:
    """Commitment → ``(source, due time)`` of the assertion that states its due time now: the
    latest standing one that gives its terms.  One recorded without the writer has none."""
    from olo.promises.chronology import chronicles
    out = {}
    for cid, c in chronicles(conn, contact_id).items():
        terms = next((s for s in reversed(c.standing) if s.assertion.promise is not None), None)
        if terms is not None and terms.assertion.due_at:
            out[cid] = (terms.at.source, terms.assertion.due_at)
    return out


def overdue_at_activation(conn: sqlite3.Connection, contact_id: str) -> frozenset[str]:
    """The counterparty's commitments whose due time precedes the boundary of the source whose
    message states it: shown as context and never due (A6)."""
    from olo.boundary import activated, reached
    return frozenset(cid for cid, (source, due) in due_sources(conn, contact_id).items()
                     if activated(conn, source) is not None and not reached(conn, source, due))


def _moment(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _after(a: str, b: str) -> bool:
    return _moment(a) > _moment(b)


def _replays_withheld(conn: sqlite3.Connection, contact_id: str) -> list[tuple[str, str]]:
    """``(from, until)`` of each replay the counterparty was owed and has been settled: unsettled
    from when it was owed (C19.3)."""
    return [tuple(r) for r in conn.execute(
        "SELECT r.owed_at, o.written_at FROM commitment_replays r JOIN commitment_replays_settled"
        " s ON s.trigger_outcome=r.trigger_outcome AND s.source=r.source AND"
        " s.canonical_id=r.canonical_id AND s.contact_id=r.contact_id JOIN commitment_outcomes o"
        " ON o.id=s.outcome_id WHERE r.contact_id=?", (contact_id,))]


def _records_changed(conn: sqlite3.Connection, source: str, canonical: str,
                     since: str) -> list[str]:
    """When the message's records changed after *since*: a record stored, or its identity or
    addresses settled anew.  Support is read from these alone (``supports``)."""
    from olo.canonical import records
    ids = [r[0] for r in records(conn, source, canonical).values()]
    marks = ",".join("?" * len(ids)) or "''"
    found = [r[0] for r in conn.execute(
        f"SELECT ingested_at FROM signals WHERE source=? AND external_id IN ({marks}) UNION"
        f" SELECT updated_at FROM signal_resolution WHERE source=? AND signal_id IN ({marks})",
        (source, *ids, source, *ids))]
    return [t for t in found if t and _after(t, since)]


def _invalidations_withheld(conn: sqlite3.Connection, contact_id: str) -> list[tuple[str, str]]:
    """``(from, until)`` of each time something a message asserted of the counterparty's
    commitments stood unsupported until code took it back (C20.2, C20.3): from the first change to
    that message's records after the last run that wrote it — supported then (C20.6) — until the
    run that took it back.  A change with no recorded time counts from that run."""
    from olo.promises.order import INVALIDATION
    out = []
    for oid, source, canonical, contacts, until in conn.execute(
            "SELECT id, source, canonical_id, contacts, written_at FROM commitment_outcomes"
            " WHERE cause LIKE ? ORDER BY id", (f"{INVALIDATION}:%",)).fetchall():
        if contact_id not in json.loads(contacts):
            continue
        row = conn.execute(
            "SELECT MAX(written_at) FROM commitment_outcomes WHERE source=? AND canonical_id=?"
            " AND id < ? AND cause NOT LIKE ?",
            (source, canonical, oid, f"{INVALIDATION}:%")).fetchone()
        written = row[0] if row and row[0] else until
        changed = _records_changed(conn, source, canonical, written)
        out.append((min(changed, key=_moment) if changed else written, until))
    return out


def _late(conn: sqlite3.Connection, c: CommitmentVersion) -> bool:
    """Whether the due time had passed before the commitment could fire at it (A6): its current
    due time was first recorded after, or its counterparty was withheld at that time and
    released only after it — by a replay owed (C19.3), or by something asserted of their
    commitments that stood unsupported until taken back, with or without a replay (C20.2).
    One whose due signal has fired is what the firing recorded: on time is never late (A20)."""
    from olo.clock import COMMITMENT, fired
    from olo.clock.unread import unread_across
    firing = fired(conn, COMMITMENT, c.commitment_id, c.due_at)
    if firing is not None:
        return firing.late
    known = c.recorded_at
    for v in reversed(commitment_history(conn, c.commitment_id)):
        if v.due_at != c.due_at or v.status != "open":
            break
        known = v.recorded_at
    if _after(known, c.due_at):
        return True
    return any(not _after(start, c.due_at) and _after(until, c.due_at)
               for start, until in (*_replays_withheld(conn, c.contact_id),
                                    *_invalidations_withheld(conn, c.contact_id))
               ) or unread_across(conn, f"contact:{c.contact_id}", c.due_at)


def _past_due(conn: sqlite3.Connection, now: str,
              contact_id: Optional[str]) -> list[CommitmentVersion]:
    """The open commitments whose due time has come and may be fired for, whatever their
    counterparty waits for (A6)."""
    from olo.boundary import reached
    moment = datetime.fromisoformat(now)
    stated: dict[str, dict[str, tuple[str, str]]] = {}
    found = []
    for c in commitments_of(conn, contact_id):
        if c.status != "open" or not c.due_at or datetime.fromisoformat(c.due_at) > moment:
            continue
        if c.contact_id not in stated:
            stated[c.contact_id] = due_sources(conn, c.contact_id)
        source, due = stated[c.contact_id].get(c.commitment_id, ("", ""))
        if due == c.due_at and reached(conn, source, due):
            found.append(c)
    return sorted(found, key=lambda c: (datetime.fromisoformat(c.due_at), c.commitment_id))


def _split(conn: sqlite3.Connection, now: str, contact_id: Optional[str]
           ) -> tuple[list[CommitmentVersion], list[CommitmentVersion]]:
    """``(free, held)``: what is past due, by whether its counterparty holds the clock: something
    of theirs is unsettled (C19.3, C20.2), or a message of theirs is unread (A44).  One that has
    fired is held by nothing."""
    from olo.clock import COMMITMENT, fired
    from olo.clock.unread import holders
    unsettled = unsettled_counterparties(conn, contact_id)
    waits: dict[str, bool] = {}
    free, held = [], []
    for c in _past_due(conn, now, contact_id):
        who, unfired = c.contact_id, fired(conn, COMMITMENT, c.commitment_id, c.due_at) is None
        if unfired and who not in waits:
            waits[who] = bool(holders(conn, f"contact:{who}"))
        if who not in unsettled and not (unfired and waits[who]):
            free.append(c)
        elif unfired:
            held.append(c)
    return free, held


def due_commitments(conn: sqlite3.Connection, now: str,
                    contact_id: Optional[str] = None) -> list[DueCommitment]:
    """The clock's eligibility rule (C8, C19.3, C20.2, A6, A44), earliest first: an open commitment
    whose due time has come at *now*, of a counterparty with nothing unsettled and no message Olo
    has not finished reading, whose due time a standing assertion states and is at or after the
    boundary of that message's source.  So nothing due before activation is ever due, nor anything
    whose source is not activated, nor a commitment recorded without the writer.  A held one is
    left out, not lost: a later scan finds it as it was settled.  *contact_id*: that
    counterparty's alone.  Whether one has fired already is olo.clock's to say."""
    return [DueCommitment(c.commitment_id, c.due_at, c.contact_id, c.version, _late(conn, c))
            for c in _split(conn, now, contact_id)[0]]


def held_commitments(conn: sqlite3.Connection, now: str) -> list[tuple[str, str]]:
    """``(commitment, due time)`` of each one past due that has not fired because its counterparty
    holds the clock, earliest first (A44)."""
    return [(c.commitment_id, c.due_at) for c in _split(conn, now, None)[1]]
