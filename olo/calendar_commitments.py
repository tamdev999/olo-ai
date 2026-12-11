"""olo/calendar_commitments.py — Google Calendar events as meeting commitments.

The business's own calendar is a structured record of the meetings it has
agreed to, so this part of the commitment stage needs no model: every
calendar event whose customer is verified maps deterministically onto the
ledger (olo.ledger).

Identity.  ``gcal:<calendar_id>:<event_id>`` is the commitment's key, a
provider key (olo.ledger.PROVIDER_KEY_PREFIX) matched exactly and never
through dates or threads.  Every revision of an event updates that one
commitment, two events never merge because their dates match, and an
attendee, title or notes edit is not a new commitment.  Each revision is
its own ledger source document, ``<key>@<updated>``, so a duplicate or
replayed delivery is UNCHANGED.

Authority.  A revision binds the business when the business organises the
event or has accepted the event's current revision.  An invitation it has
not accepted is no commitment; declining one it had accepted cancels it.

Withdrawn acceptance (genuine Google probe, 2026-11-30).  When the customer
organiser moved an event the business had accepted, Google raised its
``sequence`` and reset the business's response to ``needsAction``; the
business's later acceptance set it back to ``accepted``.  The trigger here is
that state, never ``sequence`` alone: an event that holds a commitment, is
not cancelled, and whose current revision the business has not accepted is
recorded as the customer's pending request_change carrying the event's
current slot (olo.ledger: the last confirmed slot is then history, not an
appointment).  The same slot awaiting re-acceptance is recorded the same
way; returning to the original slot never implies renewed acceptance.
Only Google's date-and-time move was observed live; other edit types are
handled by the same rule, not claimed as observed.

One revision against the commitment's current ledger state:

  ====================================  =========================================
  revision                              ledger
  ====================================  =========================================
  older than the last applied revision  stale_revision (never rolls back)
  cancelled, or declined                cancel (prior = last confirmed date), or
                                        no_commitment / no_change when nothing
                                        is scheduled
  not accepted, no commitment           no_commitment
  not accepted, commitment held         request_change by the customer
                                        (proposed = the event's current slot);
                                        no_change when that slot is already
                                        the open request
  tentative event, accepted             no_commitment, or no_change when held
  bound, no commitment yet              commit
  bound, commitment cancelled           commit (restored)
  bound, same slot, open request        reaffirm (re-accepted, same slot)
  bound, same date and start time       no_change
  bound, new start time, same day       confirm_change (confirmed_start changes)
  bound, new date                       confirm_change (prior = old date)
  series master, bound, same first      reaffirm when its recurrence rule
  slot                                  changed, else no_change
  ====================================  =========================================

Provenance.  Acceptance, decline and the business's own events are the
business's acts.  A request_change from a withdrawn acceptance, and the
cancellation of an event the customer organises, are the customer's
(olo.ledger confirms the latter: the event no longer exists).  A deletion
stub names no organiser; it takes the organiser of the event's earlier
revisions.

Identity.  A commitment is found only by the event's provider key or an alias of it, including
its iCalendar UID (``ical:<uid>``) for a single, non-recurring event; a date never links two
records.

Recurring series (A2; live Google probe 2026-11-30).  A series master is one
commitment, the recurring agreement, keyed by the series' event id and
marked by the alias ``recurring:<key>`` (basis ``recurring_series``).  It
follows the table above with the series' first slot as its date: the
business's acceptance of the master commits it (Google marked every ordinary
occurrence accepted with it), a cancelled or declined master cancels it, and
a master whose acceptance Google withdrew is the customer's pending request.
A bound master whose recurrence rule changed (shortening the series kept the
business's acceptance live) is a ``reaffirm``: its evidence names the new
rule.  The ledger never holds a version per occurrence; olo.series_state
expands the rule of the version in force, at read time, in a bounded window.

Google returns each moved or cancelled occurrence as its own event
(``recurringEventId`` + ``originalStartTime``), tracked as its own commitment
under the occurrence's id.  When the customer's series commitment is in force
and its current rule produces the occurrence's original slot, that
occurrence was already the business's commitment: its record starts with a
``commit`` at the original slot, cited to the series acceptance
(``<series version document>#<original start>``), and the occurrence's own
revision then applies like any event's — moved without the business's
response is ``reschedule_pending`` with the original slot history, accepted at
its new slot is ``confirm_change``, cancelled is ``cancel``.  An occurrence
revision not newer than the business's current acceptance of the series is
not applied (stale_revision): Google re-sends occurrences with a later
acceptance, and until then the read view shows the occurrence unsettled,
never in force.  Each new acceptance of a series re-queues its occurrence
revisions that found no commitment.

A series and all its occurrences share one iCalendar UID (confirmed against
live Google, 2026-11-27), so for them the UID names the series, not a
meeting: it never links or aliases a recurring revision, and cancelling or
moving one occurrence cannot reach another's commitment.  The occurrence's
place in its series is recorded apart, as the alias ``series:<series
key>@<original start>`` (basis ``series_occurrence``), which no matcher
consults.  A new series created to continue another (Google's "this and
following" through the API) has its own id and UID and nothing links it to
the first: it needs its own acceptance.

Ordering.  Revisions apply in Google's ``updated`` order: an older revision
arriving after a newer one (a full resync after an expired sync token,
reordered pages) is stale and never rolls the ledger back.

Counterparty (the provider-record rule).  The event is one record whatever
its customer: its identity is its provider key alone.  The counterparty is a
versioned attribute, the event's single verified customer (identity stage) at
each revision.  A newer revision whose verified counterparty differs from the
record's current one is applied to the same record: first a 'reassign'
version naming the new counterparty (olo.ledger.reassign), then the
revision's own step, if any, for that counterparty.  Nothing is skipped and
nothing waits for an operator; earlier versions keep the counterparty they
had, and the record's version increases, so anything based on the earlier
version is stale.  A revision with several plausible counterparties is
'ambiguous' in the identity stage and is not applied until that is settled.
A revision naming no counterparty is recorded with none: a new event becomes
a record with no counterparty (an owner-only block, a hold booked by phone,
a series with no guest yet), and an existing record is reassigned to none.
No contact is created for it.  A later revision naming a verified
counterparty reassigns the same record, so its earlier versions stay in its
history.  A deletion stub names nobody because Google omits its attendees,
not because the event has none: it acts for the record's current
counterparty (``inherited_contact``).

Evidence.  The full event document (the content blob) is read, never
rewritten; the stage only records ledger versions and outcomes.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Optional

from olo.ledger import (
    PROVIDER_KEY_PREFIX,
    PROVIDER_SOURCE_KINDS,
    STATUS_CANCELLED,
    STATUS_SCHEDULED,
    WITHDRAWN_STATUSES,
    LedgerEvent,
    OutcomeKind,
    add_alias,
    alias_target,
    apply_event,
    calendar_identified,
    counterparty,
    get_all_versions,
    get_current_state,
    reassign,
    utc_instant,
)
from olo.signals import format_utc

__all__ = [
    "CALENDAR_EVENT_KINDS",
    "Revision",
    "Step",
    "decide",
    "event_key",
    "inherited_contact",
    "is_deletion_stub",
    "last_revision",
    "process_calendar_signal",
    "read_revision",
    "restore_calendar_slot",
]

CALENDAR_EVENT_KINDS: frozenset[str] = PROVIDER_SOURCE_KINDS

#: Marks a commitment as a recurring series: alias ``recurring:<key>``.
SERIES_ALIAS_PREFIX = "recurring:"
SERIES_BASIS = "recurring_series"
#: Records an occurrence's place in its series (never matched).
OCCURRENCE_BASIS = "series_occurrence"

_EPOCH = datetime.min.replace(tzinfo=UTC)

OUTCOME_APPLIED = "applied"
OUTCOME_NO_CHANGE = "no_change"
OUTCOME_NO_COMMITMENT = "no_commitment"
OUTCOME_NO_INPUT = "no_input"
OUTCOME_STALE = "stale_revision"
OUTCOME_RECURRING_SERIES = "recurring_series"
OUTCOME_LEDGER_INVALID = "ledger_invalid"

#: outcome → commitment_status
STATUS_OF: dict[str, str] = {
    OUTCOME_APPLIED: "resolved",
    OUTCOME_NO_CHANGE: "resolved",
    OUTCOME_NO_COMMITMENT: "resolved",
    OUTCOME_NO_INPUT: "skipped",
    OUTCOME_STALE: "skipped",
    OUTCOME_RECURRING_SERIES: "skipped",
    # The ledger refused the revision (malformed provider data): never retried by itself;
    # olo.health counts it as permanent, re-queued with `hermes olo retry`.
    OUTCOME_LEDGER_INVALID: "skipped",
}

_LEDGER_OUTCOME: dict[OutcomeKind, str] = {
    OutcomeKind.CREATED: OUTCOME_APPLIED,
    OutcomeKind.UPDATED: OUTCOME_APPLIED,
    OutcomeKind.UNCHANGED: OUTCOME_APPLIED,
    OutcomeKind.INVALID: OUTCOME_LEDGER_INVALID,
}


def event_key(calendar_id: str, event_id: str) -> str:
    """The commitment key of one calendar event (or one occurrence)."""
    return f"{PROVIDER_KEY_PREFIX}{calendar_id}:{event_id}"


@dataclass(frozen=True)
class Revision:
    """One revision of a calendar event, as far as the ledger needs it."""
    key: str
    status: str                     # confirmed | tentative | cancelled
    updated: Optional[str]          # UTC; None when Google gave no valid time
    date: Optional[str]             # local start date (YYYY-MM-DD)
    original_date: Optional[str]    # occurrence's original date (exceptions)
    bound: bool                     # business organises or has accepted
    declined: bool                  # business declined the invitation
    series: bool                    # recurring series master
    start: Optional[str] = None     # start dateTime with offset (None: all-day)
    ical_uid: str = ""              # iCalUID shared with its invitation emails
    series_key: str = ""            # the series' key, for an occurrence of one
    original_start: str = ""        # the occurrence's original slot, as Google gave it
    organiser: str = ""             # business | customer | "" (not in this revision)
    recurrence: tuple[str, ...] = ()  # a series master's RFC 5545 lines

    @property
    def doc_id(self) -> str:
        return f"{self.key}@{self.updated}"

    @property
    def recurring(self) -> bool:
        """A series master or one of its occurrences: its iCalUID names the series."""
        return self.series or bool(self.series_key)

    @property
    def link_uid(self) -> str:
        """The iCalUID that identifies this one meeting, or "" (recurring)."""
        return "" if self.recurring else self.ical_uid


@dataclass(frozen=True)
class Current:
    """The ledger's state of the event's commitment."""
    commitment_id: str
    status: Optional[str]
    date: Optional[str]             # last confirmed date (in force or withdrawn)
    latest: Optional[datetime]      # last applied calendar revision
    start: Optional[str] = None     # its start time, when known
    #: (date, start) of the calendar revision awaiting acceptance, if any
    revision: Optional[tuple[str, Optional[str]]] = None
    #: a series' recurrence lines in its version in force (None: unknown)
    recurrence: Optional[tuple[str, ...]] = None

    @property
    def held(self) -> bool:
        """A commitment exists and is not cancelled."""
        return self.status is not None and self.status != STATUS_CANCELLED


@dataclass(frozen=True)
class Step:
    outcome: str
    reason: str
    action: Optional[str] = None
    confirmed_date: Optional[str] = None
    prior_confirmed_date: Optional[str] = None
    confirmed_start: Optional[str] = None
    actor: str = "business"
    proposed_date: Optional[str] = None
    proposed_start: Optional[str] = None


def _same_instant(a: Optional[str], b: Optional[str]) -> bool:
    if a is None or b is None:
        return a == b
    return utc_instant(a) == utc_instant(b)


def _local_date(when: object) -> Optional[str]:
    """The date of a Calendar start, in the event's own offset or all-day."""
    if not isinstance(when, dict):
        return None
    raw = when.get("dateTime") or when.get("date")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        if "T" in raw:
            return datetime.fromisoformat(raw).date().isoformat()
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        return None


def read_revision(doc: dict, calendar_id: str) -> Revision:
    """Parse a Calendar API event resource (the stored event document)."""
    attendees = [a for a in doc.get("attendees") or [] if isinstance(a, dict)]
    me = next((a for a in attendees if a.get("self")), None)
    response = (me or {}).get("responseStatus", "")
    organizer = doc.get("organizer") if isinstance(doc.get("organizer"), dict) else {}
    organiser_self = bool(organizer.get("self")) or bool(me and me.get("organizer"))
    named = organiser_self or bool(organizer.get("email"))
    updated = utc_instant((doc.get("updated") or "").replace("Z", "+00:00"))
    series_id = str(doc.get("recurringEventId") or "")
    original = doc.get("originalStartTime") if isinstance(doc.get("originalStartTime"), dict) else {}
    return Revision(
        key=event_key(calendar_id, str(doc.get("id") or "")),
        status=str(doc.get("status") or "confirmed"),
        updated=format_utc(updated) if updated else None,
        date=_local_date(doc.get("start")),
        original_date=_local_date(doc.get("originalStartTime")),
        bound=organiser_self or response == "accepted",
        declined=not organiser_self and response == "declined",
        series=bool(doc.get("recurrence")) and not doc.get("recurringEventId"),
        start=_start_time(doc.get("start")),
        ical_uid=str(doc.get("iCalUID") or ""),
        series_key=event_key(calendar_id, series_id) if series_id else "",
        original_start=str(original.get("dateTime") or original.get("date") or ""),
        organiser=("business" if organiser_self else "customer") if named else "",
        recurrence=tuple(str(x) for x in doc.get("recurrence") or []),
    )


def _start_time(when: object) -> Optional[str]:
    """A timed start as ISO 8601 with its own offset; None for all-day."""
    raw = when.get("dateTime") if isinstance(when, dict) else None
    if not isinstance(raw, str) or "T" not in raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed.isoformat() if parsed.utcoffset() is not None else None


def decide(rev: Revision, cur: Optional[Current]) -> Step:
    """The ledger step for one revision (see the module table)."""
    if rev.updated is None:
        return Step(OUTCOME_NO_INPUT, "revision has no valid 'updated' time to order it by")
    if cur is not None and cur.latest is not None and utc_instant(rev.updated) < cur.latest:
        return Step(OUTCOME_STALE,
                    "an older revision than the one the ledger already reflects")
    if rev.status == "cancelled" or rev.declined:
        return _ended(rev, cur)
    held = cur is not None and cur.held
    if not rev.bound:
        if not held:
            return Step(OUTCOME_NO_COMMITMENT,
                        f"no commitment: the business has not accepted the invitation "
                        f"(event status {rev.status!r})")
        return _withdrawn(rev, cur)
    if rev.status != "confirmed":
        return (Step(OUTCOME_NO_CHANGE, f"event status {rev.status!r}; the commitment is unchanged")
                if held else
                Step(OUTCOME_NO_COMMITMENT, f"not confirmed (event status {rev.status!r})"))
    if rev.date is None:
        return Step(OUTCOME_NO_INPUT, "event has no readable start date")
    if cur is None or cur.status == STATUS_CANCELLED:
        moved = rev.original_date if rev.original_date and rev.original_date != rev.date else None
        return Step(OUTCOME_APPLIED, "event scheduled" if cur is None else "event restored",
                    action="commit", confirmed_date=rev.date, prior_confirmed_date=moved,
                    confirmed_start=rev.start)
    if cur.date == rev.date and _same_instant(cur.start, rev.start):
        if cur.revision is not None:
            return Step(OUTCOME_APPLIED, "the business accepted the event again at its "
                        "last confirmed slot", action="reaffirm", confirmed_date=rev.date,
                        confirmed_start=rev.start)
        if rev.series and cur.recurrence is not None and cur.recurrence != rev.recurrence:
            return Step(OUTCOME_APPLIED, "the series' recurrence rule changed and the business's "
                        f"acceptance stands ({'; '.join(rev.recurrence) or 'no rule'})",
                        action="reaffirm", confirmed_date=rev.date, confirmed_start=rev.start)
        return Step(OUTCOME_NO_CHANGE,
                    "revision does not change the meeting's date or time "
                    "(attendees, title or notes only)")
    what = "moved to another time the same day" if cur.date == rev.date else "rescheduled"
    return Step(OUTCOME_APPLIED, f"event {what}", action="confirm_change",
                confirmed_date=rev.date, prior_confirmed_date=cur.date,
                confirmed_start=rev.start)


def _ended(rev: Revision, cur: Optional[Current]) -> Step:
    """A cancelled event, or one the business declined."""
    cancelled = rev.status == "cancelled"
    what = "cancelled by its organiser" if cancelled else "declined by the business"
    if cur is None:
        return Step(OUTCOME_NO_COMMITMENT, f"event {what} with no commitment recorded for it")
    if not cur.held:
        return Step(OUTCOME_NO_CHANGE, f"event {what}; its commitment is already cancelled")
    actor = "customer" if cancelled and rev.organiser == "customer" else "business"
    return Step(OUTCOME_APPLIED, f"event {what}", action="cancel",
                prior_confirmed_date=cur.date, actor=actor)


def _withdrawn(rev: Revision, cur: Current) -> Step:
    """The business's acceptance no longer covers the event's current revision."""
    if rev.date is None:
        return Step(OUTCOME_NO_INPUT, "event has no readable start date")
    if (cur.revision is not None and cur.revision[0] == rev.date
            and _same_instant(cur.revision[1], rev.start)):
        return Step(OUTCOME_NO_CHANGE, "this slot already awaits the business's acceptance")
    same = cur.date == rev.date and _same_instant(cur.start, rev.start)
    what = ("the event's acceptance was withdrawn at its last confirmed slot"
            if same else "the customer moved the event")
    return Step(OUTCOME_APPLIED, f"{what}; awaiting the business's acceptance "
                f"(response no longer 'accepted')", action="request_change",
                prior_confirmed_date=cur.date, actor="customer",
                proposed_date=rev.date, proposed_start=rev.start)


def _current(conn: sqlite3.Connection, commitment_id: str, *, series: bool = False) -> Current:
    state = get_current_state(conn, commitment_id) or {}
    marks = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    instants = [utc_instant(r[0]) for r in conn.execute(
        f"SELECT occurred_at FROM commitment_versions WHERE commitment_id=? AND source_kind IN ({marks})",
        (commitment_id, *sorted(CALENDAR_EVENT_KINDS)))]
    instants = [i for i in instants if i is not None]
    withdrawn = state.get("status") in WITHDRAWN_STATUSES
    return Current(commitment_id, state.get("status"),
                   state.get("withdrawn_date") if withdrawn else state.get("scheduled_date"),
                   max(instants) if instants else None,
                   state.get("withdrawn_start") if withdrawn else state.get("scheduled_start"),
                   (state["revision_date"], state.get("revision_start")) if withdrawn else None,
                   _rule_in_force(conn, state) if series else None)


def _rule_in_force(conn: sqlite3.Connection, state: dict) -> Optional[tuple[str, ...]]:
    doc = version_document(conn, state.get("notes") or "")
    return None if doc is None else tuple(str(x) for x in doc.get("recurrence") or [])


def version_document(conn: sqlite3.Connection, notes: str) -> Optional[dict]:
    """The calendar event resource a ledger version cites (its notes,
    ``sig:<signal>``), or None when it cites no stored signal."""
    if not notes.startswith("sig:"):
        return None
    row = conn.execute("SELECT source, payload FROM signals WHERE external_id=? ORDER BY id LIMIT 1",
                       (notes[4:],)).fetchone()
    if row is None:
        return None
    payload = json.loads(row[1]) if isinstance(row[1], str) else (row[1] or {})
    return _event_document(conn, row[0], payload) or _document_from_payload(payload)


def acceptance_in_force(versions: list[dict]) -> Optional[dict]:
    """The version that began the business's current, uninterrupted
    acceptance (no cancellation and no withdrawn calendar acceptance since),
    or None when no acceptance is in force."""
    since: Optional[dict] = None
    for v in sorted(versions, key=lambda v: (utc_instant(v["occurred_at"]) or _EPOCH, v["version"])):
        ended = v["is_confirmed"] and v["action"] == "cancel"
        withdrawn = v["action"] == "request_change" and v["source_kind"] in PROVIDER_SOURCE_KINDS
        if ended or withdrawn:
            since = None
        elif v["is_confirmed"] and since is None:
            since = v
    return since


@dataclass(frozen=True)
class SeriesCover:
    """The customer's series acceptance that covers one occurrence."""
    commitment_id: str
    acceptance: dict          # the ledger version that began the acceptance in force


def series_commitment(conn: sqlite3.Connection, contact_id: str, series_key: str) -> Optional[str]:
    row = conn.execute("SELECT id FROM commitments WHERE contact_id=? AND event_type='meeting'"
                       " AND business_key=?", (contact_id, series_key)).fetchone()
    return row[0] if row else None


def _series_cover(conn: sqlite3.Connection, rev: Revision, contact_id: str) -> Optional[SeriesCover]:
    """The series acceptance covering *rev*'s original slot: the customer's
    series commitment is scheduled and its rule in force produces that slot."""
    from olo.recurrence import read_series
    if not rev.series_key or not rev.original_start or rev.original_date is None:
        return None
    cid = series_commitment(conn, contact_id, rev.series_key)
    state = get_current_state(conn, cid) if cid else None
    if not state or state.get("status") != STATUS_SCHEDULED:
        return None
    acceptance = acceptance_in_force(get_all_versions(conn, cid))
    doc = version_document(conn, state.get("notes") or "")
    if acceptance is None or doc is None:
        return None
    rule = read_series(doc)
    if rule.error or not rule.includes(rev.original_start):
        return None
    return SeriesCover(cid, acceptance)


def _covered_commit(rev: Revision, cover: SeriesCover, contact_id: str) -> LedgerEvent:
    """The occurrence's original slot, as the series acceptance bound it."""
    a = cover.acceptance
    return LedgerEvent(
        event_type="meeting", contact_id=contact_id, business_key=rev.key,
        source_doc_id=f"{a['source_doc_id']}#{rev.original_start}", source_kind=a["source_kind"],
        occurred_at=a["occurred_at"], actor_role="business", action="commit",
        confirmed_date=rev.original_date, thread_id=rev.key, notes=a["notes"],
        confirmed_start=_start_time({"dateTime": rev.original_start}))


def _not_after_acceptance(rev: Revision, cover: SeriesCover) -> bool:
    """*rev* cannot tell the occurrence's state under the acceptance in force.

    An occurrence revision older than the acceptance predates it; one at the
    same instant that is neither accepted nor ended would be outranked by
    the acceptance it coincides with (the ledger orders a pending request
    after a confirmed version only when it is newer)."""
    inst, since = utc_instant(rev.updated), utc_instant(cover.acceptance["occurred_at"])
    if inst is None or since is None or inst < since:
        return True
    return inst == since and not (rev.bound or rev.declined or rev.status == "cancelled")


def requeue_series_occurrences(conn: sqlite3.Connection, payload: dict, contact_id: str,
                               now: str, why: str) -> int:
    """Re-queue this customer's revisions of the series' occurrences that
    found no commitment, so a new acceptance of the series decides them.
    *contact_id* '' is the series with no counterparty, and its occurrences
    naming none."""
    marks = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    return conn.execute(
        "UPDATE signal_resolution SET commitment_status='pending', updated_at=?,"
        " commitment_reason='re-queued: ' || ?"
        " WHERE COALESCE(contact_id, '')=? AND commitment_outcome IN (?, ?) AND signal_id IN ("
        f"   SELECT external_id FROM signals WHERE kind IN ({marks})"
        "    AND json_extract(payload, '$.recurring_event_id')=?"
        "    AND json_extract(payload, '$.calendar_id')=?)",
        (now, why, contact_id, OUTCOME_NO_COMMITMENT, OUTCOME_STALE,
         *sorted(CALENDAR_EVENT_KINDS), payload.get("event_id"), payload.get("calendar_id"))
    ).rowcount


def _record_of(conn: sqlite3.Connection, rev: Revision) -> Optional[str]:
    """The record holding this event's identity, whatever its counterparty: its provider key
    as name or alias, else — for a single, non-recurring event only — its iCalendar UID."""
    row = conn.execute("SELECT id FROM commitments WHERE event_type='meeting' AND business_key=?",
                       (rev.key,)).fetchone()
    if row:
        return row[0]
    for alias in (rev.key, f"ical:{rev.link_uid}" if rev.link_uid else ""):
        target = alias_target(conn, alias) if alias else None
        if target:
            return target
    return None


def _named(conn: sqlite3.Connection, commitment_id: str) -> str:
    row = conn.execute("SELECT business_key FROM commitments WHERE id=?", (commitment_id,)).fetchone()
    return row[0] if row else ""


def is_deletion_stub(payload: dict) -> bool:
    """The revision is Google's deletion stub: cancelled, naming no organiser."""
    return payload.get("status") == "cancelled" and not payload.get("organizer_email")


def inherited_contact(conn: sqlite3.Connection, source: str, payload: dict) -> tuple[str, str]:
    """``(contact_id, ambiguity_reason)`` of a deletion stub, from the event's record.

    Google returns a deleted event to incremental sync as a stub (id, status,
    updated) with no organiser or attendees, so the identity stage finds no
    counterparty in it.  The event id is the provider's own record identity:
    the stub belongs to the record's current counterparty — or, for an
    occurrence with no record of its own, its series record's.  With no record,
    the customer the event's earlier revisions were verified for; two different
    customers there is ambiguous; none leaves the stub unresolved (there is
    nothing of theirs to cancel).
    """
    event_id, calendar_id = payload.get("event_id"), payload.get("calendar_id")
    if not event_id:
        return "", ""
    for eid in dict.fromkeys((event_id, payload.get("recurring_event_id") or event_id)):
        key = event_key(str(calendar_id or ""), str(eid))
        row = conn.execute("SELECT contact_id FROM commitments WHERE event_type='meeting'"
                           " AND business_key=?", (key,)).fetchone()
        target = alias_target(conn, key) if row is None else None
        if target:
            row = conn.execute("SELECT contact_id FROM commitments WHERE id=?", (target,)).fetchone()
        if row is not None:
            return row[0], ""
    ids = sorted({event_id, payload.get("recurring_event_id") or event_id})
    marks = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    contacts = sorted({r[0] for r in conn.execute(
        "SELECT sr.contact_id FROM signals s JOIN signal_resolution sr"
        "  ON sr.signal_id = s.external_id AND sr.source = s.source"
        f" WHERE s.source=? AND s.kind IN ({marks}) AND sr.identity_status='resolved'"
        f"   AND json_extract(s.payload, '$.event_id') IN ({','.join('?' * len(ids))})"
        "   AND json_extract(s.payload, '$.calendar_id')=?",
        (source, *sorted(CALENDAR_EVENT_KINDS), *ids, calendar_id))})
    if len(contacts) > 1:
        return "", (f"earlier revisions of calendar event {event_id} name "
                    f"{len(contacts)} customers: {', '.join(contacts)}")
    return (contacts[0] if contacts else ""), ""


def _event_document(conn: sqlite3.Connection, source: str, payload: dict) -> Optional[dict]:
    """The stored full event resource, or None when the blob is unreadable."""
    from olo.blobs import get_blob_raw
    refs = payload.get("content_refs") or []
    if not refs:
        return None
    raw = get_blob_raw(source, refs[0].get("sha256", ""), conn)
    if raw is None:
        return None
    try:
        doc = json.loads(raw)
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def _earlier_organiser(conn: sqlite3.Connection, source: str, payload: dict) -> str:
    """business | customer | "": who organised the event's earlier revisions
    (a deletion stub names no organiser)."""
    event_id, calendar_id = payload.get("event_id"), payload.get("calendar_id")
    if not event_id:
        return ""
    marks = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    row = conn.execute(
        "SELECT json_extract(payload, '$.organizer_self') FROM signals"
        f" WHERE source=? AND kind IN ({marks})"
        "   AND json_extract(payload, '$.event_id')=? AND json_extract(payload, '$.calendar_id')=?"
        "   AND COALESCE(json_extract(payload, '$.organizer_email'), '') != ''"
        " ORDER BY occurred_at DESC, id DESC LIMIT 1",
        (source, *sorted(CALENDAR_EVENT_KINDS), event_id, calendar_id)).fetchone()
    if row is None:
        return ""
    return "business" if row[0] else "customer"


def _document_from_payload(payload: dict) -> dict:
    """A best-effort event resource from the metadata payload (no blob)."""
    def when(value: str) -> dict:
        if not value:
            return {}
        return {"dateTime": value} if "T" in value else {"date": value}
    return {
        "id": payload.get("event_id"), "status": payload.get("status"),
        "updated": payload.get("updated"), "start": when(payload.get("start") or ""),
        "originalStartTime": when(payload.get("original_start") or ""),
        "organizer": {"self": payload.get("organizer_self", False),
                      "email": payload.get("organizer_email") or ""},
        "attendees": [{"self": a.get("self"), "organizer": a.get("organizer"),
                       "responseStatus": a.get("response_status")}
                      for a in payload.get("attendees") or [] if isinstance(a, dict)],
        "recurrence": payload.get("recurrence") or [],
        "recurringEventId": payload.get("recurring_event_id"),
        "iCalUID": payload.get("ical_uid") or "",
    }


def _cover_occurrence(conn: sqlite3.Connection, rev: Revision, contact_id: str,
                      now: str) -> tuple[Optional[str], Optional[Step]]:
    """``(commitment, step)`` for an occurrence with no commitment of its own.

    When the customer's accepted series covers its original slot, the
    occurrence's commitment is created there (the series acceptance bound
    it) and returned; a revision that cannot tell the occurrence's state
    under that acceptance gets a stale step.  ``(None, None)``: no series
    covers it, and it is decided as an event of its own."""
    cover = _series_cover(conn, rev, contact_id)
    if cover is None:
        return None, None
    if _not_after_acceptance(rev, cover):
        return None, Step(
            OUTCOME_STALE, f"this revision of an occurrence of series {rev.series_key} is not "
            f"newer than the business's acceptance in force "
            f"({cover.acceptance['source_doc_id']}); a later revision of the occurrence decides it")
    event = _covered_commit(rev, cover, contact_id)
    applied = apply_event(conn, event, recorded_at=now)
    if applied.outcome != OutcomeKind.CREATED or not applied.commitment_id:
        return None, None
    add_alias(conn, f"series:{rev.series_key}@{rev.original_start}", applied.commitment_id,
              OCCURRENCE_BASIS, event.source_doc_id, now)
    return applied.commitment_id, None


def _series_applied(conn: sqlite3.Connection, rev: Revision, step: Step, commitment_id: str,
                    payload: dict, contact_id: str, now: str) -> str:
    """Mark the series commitment; a new acceptance re-queues the occurrence
    revisions that found no commitment.  Returns a note for the reason."""
    add_alias(conn, f"{SERIES_ALIAS_PREFIX}{rev.key}", commitment_id, SERIES_BASIS, rev.doc_id, now)
    if step.action not in ("commit", "reaffirm", "confirm_change"):
        return ""
    n = requeue_series_occurrences(conn, payload, contact_id, now,
                                   f"series {rev.key} accepted ({rev.doc_id})")
    return f"; re-queued {n} occurrence revision(s) of the series" if n else ""


def process_calendar_signal(
    conn: sqlite3.Connection,
    source: str,
    signal_id: str,
    contact_id: str,
    kind: str,
    payload: dict,
    now: str,
    record: Callable[..., None],
) -> str:
    """Apply one verified calendar signal to the ledger; return its outcome.

    ``contact_id`` is the revision's verified counterparty, '' when it names none.
    ``record(conn, source, signal_id, status, outcome, reason, now, *,
    commitment_id, version, attempted)`` persists the outcome; it runs in
    the same transaction as the ledger write.
    """
    calendar_id = str(payload.get("calendar_id") or "")
    doc = _event_document(conn, source, payload) or _document_from_payload(payload)
    rev = read_revision(doc, calendar_id)
    if not rev.organiser:
        rev = replace(rev, organiser=_earlier_organiser(conn, source, payload))

    conn.execute("BEGIN IMMEDIATE")
    try:
        outcome, reason, commitment_id, version = _apply_revision(
            conn, rev, signal_id, contact_id, kind, payload, now)
        record(conn, source, signal_id, STATUS_OF[outcome], outcome, reason, now,
               commitment_id=commitment_id, version=version, attempted=False)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return outcome


def _apply_revision(conn: sqlite3.Connection, rev: Revision, signal_id: str, contact_id: str,
                    kind: str, payload: dict,
                    now: str) -> tuple[str, str, Optional[str], Optional[int]]:
    """``(outcome, reason, commitment, version)`` of one revision, written (no commit)."""
    mine = _record_of(conn, rev)
    if mine is not None and is_deletion_stub(payload):
        # A stub names nobody because Google omits its attendees: it acts for the record's
        # current counterparty, never as a change of counterparty (a stub held 'unresolved'
        # before X0.5 reaches here with none).
        contact_id = counterparty(conn, mine)
    # The record holds this event only through an alias (its iCalendar UID): apply to it
    # directly, and let the event's own key name it too (a deletion stub carries no UID).
    if mine is not None and _named(conn, mine) != rev.key:
        add_alias(conn, rev.key, mine, "provider_key", rev.doc_id, now)
    early: Optional[Step] = None
    covered = False
    if mine is None and rev.series_key:
        mine, early = _cover_occurrence(conn, rev, contact_id, now)
        covered = mine is not None
    step = early or decide(rev, _current(conn, mine, series=rev.series) if mine else None)
    commitment_id: Optional[str] = mine if step.outcome == OUTCOME_NO_CHANGE else None
    version: Optional[int] = None
    reason, outcome = step.reason, step.outcome
    if covered:
        reason = (f"the business's acceptance of series {rev.series_key} covered the "
                  f"occurrence's original slot {rev.original_start} (recorded as v1); {reason}")
        if step.outcome == OUTCOME_NO_CHANGE:
            outcome, version = OUTCOME_APPLIED, 1
    if (mine is not None and step.outcome not in (OUTCOME_STALE, OUTCOME_NO_INPUT)
            and counterparty(conn, mine) != contact_id):
        moved = reassign(conn, mine, contact_id, source_doc_id=f"{rev.doc_id}#counterparty",
                         source_kind=kind, occurred_at=rev.updated or "", recorded_at=now,
                         notes=f"sig:{signal_id}")
        if moved.outcome == OutcomeKind.INVALID:
            return OUTCOME_LEDGER_INVALID, f"{step.reason}; reassign: {moved.message}", None, None
        commitment_id, version = mine, moved.version
        reason = f"{moved.message} (v{moved.version}); {reason}"
        if step.outcome in (OUTCOME_NO_CHANGE, OUTCOME_NO_COMMITMENT):
            outcome = OUTCOME_APPLIED
        if rev.series and moved.outcome == OutcomeKind.UPDATED:
            # The series is now the new counterparty's: its occurrences that found no record
            # under it are decided again, without waiting for a change of schedule.
            n = requeue_series_occurrences(conn, payload, contact_id, now,
                                           f"series {rev.key} reassigned ({rev.doc_id})")
            reason += f"; re-queued {n} occurrence revision(s) of the series" if n else ""
    if step.action is None:
        return outcome, reason, commitment_id, version
    event = LedgerEvent(
        event_type="meeting", contact_id=contact_id, business_key=rev.key,
        source_doc_id=rev.doc_id, source_kind=kind, occurred_at=rev.updated or "",
        actor_role=step.actor, action=step.action,
        confirmed_date=step.confirmed_date,
        prior_confirmed_date=step.prior_confirmed_date,
        proposed_date=step.proposed_date,
        thread_id=rev.key, notes=f"sig:{signal_id}",
        confirmed_start=step.confirmed_start,
        proposed_start=step.proposed_start,
    )
    # A linked record now holds the key as an alias, which the ledger resolves like a name.
    applied = apply_event(conn, event, recorded_at=now)
    outcome = _LEDGER_OUTCOME[applied.outcome]
    reason = f"{reason}; {applied.outcome.value}: {applied.message}"
    commitment_id, version = applied.commitment_id, applied.version
    if commitment_id and outcome == OUTCOME_APPLIED:
        if rev.link_uid and not add_alias(conn, f"ical:{rev.link_uid}", commitment_id,
                                          "ical_uid", rev.doc_id, now):
            reason += "; invitation UID already names another commitment"
        if rev.series_key and rev.original_start:
            add_alias(conn, f"series:{rev.series_key}@{rev.original_start}",
                      commitment_id, OCCURRENCE_BASIS, rev.doc_id, now)
        if rev.series:
            reason += _series_applied(conn, rev, step, commitment_id, payload, contact_id, now)
    return outcome, reason, commitment_id, version


#: ``audit_events.action`` of a confirmed slot re-applied from the event's own revision.
SLOT_RESTORED = "ledger.calendar_slot_restored"


def last_revision(conn: sqlite3.Connection, commitment_id: str) -> tuple[str, str, str, dict]:
    """``(source, kind, signal_id, payload)`` of the latest calendar revision the ledger
    applied to *commitment_id*; ValueError when it applied none."""
    marks = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    row = conn.execute(
        "SELECT notes FROM commitment_versions WHERE commitment_id=?"
        f" AND source_kind IN ({marks}) ORDER BY version DESC LIMIT 1",
        (commitment_id, *sorted(CALENDAR_EVENT_KINDS))).fetchone()
    if row is None or not str(row[0] or "").startswith("sig:"):
        raise ValueError(f"commitment {commitment_id} has no calendar revision in the ledger")
    signal_id = row[0][4:]
    found = conn.execute("SELECT source, kind, payload FROM signals WHERE external_id=?"
                         " ORDER BY id LIMIT 1", (signal_id,)).fetchone()
    if found is None:
        raise ValueError(f"the calendar revision {signal_id} is not stored")
    payload = json.loads(found[2]) if isinstance(found[2], str) else (found[2] or {})
    return found[0], found[1], signal_id, payload


def restore_calendar_slot(conn: sqlite3.Connection, commitment_id: str, live: dict, now: str,
                          *, actor: str) -> dict:
    """Re-apply the latest calendar revision of a calendar commitment whose confirmed slot a
    later version from another source replaced (M4 review F1: the business's own confirmation
    email, before the ledger refused such versions).

    Grounded in the real event: *live* is the event resource read from Calendar now, and it
    must be the very revision the ledger last applied (same id, ``updated`` and slot); a newer
    one is left to the next Calendar ingestion.  Nothing is rewritten: one new version restates
    the revision's slot (``reaffirm`` on the same date), citing the revision's signal, and
    ``audit_events`` records the version it supersedes.  Refused (ValueError, nothing written)
    unless the commitment is a calendar event's and its slot in force came from elsewhere.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        if not calendar_identified(conn, commitment_id):
            raise ValueError(f"commitment {commitment_id} is not a calendar event's")
        source, kind, signal_id, payload = last_revision(conn, commitment_id)
        calendar_id = str(payload.get("calendar_id") or "")
        doc = _event_document(conn, source, payload) or _document_from_payload(payload)
        rev = read_revision(doc, calendar_id)
        if not rev.organiser:
            rev = replace(rev, organiser=_earlier_organiser(conn, source, payload))
        now_rev = read_revision(live, calendar_id)
        if (live.get("id") != doc.get("id") or rev.updated is None or now_rev.updated is None
                or utc_instant(now_rev.updated) != utc_instant(rev.updated)):
            raise ValueError(
                f"Calendar now holds revision {live.get('updated')!r} of event "
                f"{live.get('id')!r}, not {rev.updated!r} that the ledger last applied; "
                "the next Calendar ingestion applies it")
        if (now_rev.status, now_rev.date, now_rev.start) != (rev.status, rev.date, rev.start):
            raise ValueError("the live event's slot differs from its stored revision of the "
                             "same time; nothing is restored")
        state = get_current_state(conn, commitment_id) or {}
        if state.get("source_kind") in CALENDAR_EVENT_KINDS:
            raise ValueError(f"the confirmed state in force (v{state.get('version')}) is the "
                             "event's own; nothing to restore")
        step = decide(rev, _current(conn, commitment_id))
        if step.action is None or step.actor != "business":
            raise ValueError(f"nothing to restore: {step.reason}")
        same_day = (step.action == "confirm_change"
                    and step.confirmed_date == state.get("scheduled_date"))
        action = "reaffirm" if same_day else step.action
        event = LedgerEvent(
            event_type="meeting", contact_id=counterparty(conn, commitment_id),
            business_key=rev.key, source_doc_id=f"{rev.doc_id}#restored@{now}", source_kind=kind, occurred_at=now,
            actor_role="business", action=action, confirmed_date=step.confirmed_date,
            prior_confirmed_date=None if same_day else step.prior_confirmed_date,
            thread_id=rev.key, notes=f"sig:{signal_id}", confirmed_start=step.confirmed_start)
        applied = apply_event(conn, event, recorded_at=now)
        if applied.outcome != OutcomeKind.UPDATED or applied.commitment_id != commitment_id:
            raise ValueError(f"the ledger did not take the restored slot: "
                             f"{applied.outcome.value}: {applied.message}")
        detail = {
            "commitment_id": commitment_id, "version": applied.version, "action": action,
            "slot": {"date": step.confirmed_date, "start": step.confirmed_start},
            "revision": rev.doc_id, "live_updated": live.get("updated"),
            "replaced": {k: state.get(k) for k in ("version", "source_doc_id", "source_kind",
                                                   "scheduled_date", "scheduled_start")},
        }
        conn.execute(
            "INSERT INTO audit_events (at, actor, action, subject_type, subject_id, detail)"
            " VALUES (?,?,?,?,?,?)",
            (now, actor, SLOT_RESTORED, "commitment", commitment_id,
             json.dumps(detail, sort_keys=True)))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return detail
