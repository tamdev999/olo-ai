"""olo/calendar_commitments.py — Google Calendar events as provider records.

The business's calendar is provider state: every calendar event revision maps
deterministically onto its provider record (olo.ledger), with no model call.
What a revision means is read from Calendar's structured fields only: the
event's status, its slot, who organises it, and the business's own attendee
response.

Identity.  ``gcal:<calendar_id>:<event_id>`` is the record's provider key,
matched exactly and never through dates or threads.  Every revision of an
event is a version of that one record, two events never merge because their
dates match, and an attendee, title or notes edit is not a new record.  Each
revision is its own source document, ``<key>@<updated>``, so a duplicate or
replayed delivery is UNCHANGED.

What a revision states (``decide``), against the record's current state:

  ====================================  =========================================
  revision                              provider record
  ====================================  =========================================
  older than the last recorded          recorded late: under the counterparty it
  revision                              names, read against that counterparty's own
                                        state at its time; never current, never a
                                        change of counterparty (see Ordering)
  cancelled                             ``cancelled`` (slot = the slot it held),
                                        or no_commitment / no_change when the
                                        business holds nothing
  the business's response 'declined'    ``declined``, the same way
  not organised or accepted by the      no_commitment (no record)
  business, no record
  not accepted, record held             ``response_awaited`` at the event's
                                        current slot; no_change when that slot
                                        already awaits the response
  tentative event, accepted             no_commitment, or no_change when held
  organised or accepted, no record      ``scheduled``
  organised or accepted, record ended   ``restored``
  accepted again at the slot that       ``response_restored``
  awaited the response
  same date and start time              no_change
  new start time or date                ``rescheduled``
  series master, same first slot, new   ``recurrence_changed``
  recurrence rule
  ====================================  =========================================

Withdrawn acceptance (genuine Google probe, 2026-11-30).  When the organiser
moved an event the business had accepted, Google raised its ``sequence`` and
reset the business's response to ``needsAction``; the business's later
acceptance set it back to ``accepted``.  The trigger here is that state, never
``sequence`` alone: an event the business holds, not cancelled, whose current
revision the business has not accepted is ``response_awaited`` at the event's
current slot (olo.ledger: the last slot the business held is then history,
not in force).  Returning to the original slot never implies renewed
acceptance.  Only Google's date-and-time move was observed live; other edit
types are handled by the same rule, not claimed as observed.

Organizer.  Each version records who organises the event, as Calendar states
it (``business`` | ``counterparty``).  A deletion stub names no organiser; it
takes the organiser of the event's earlier revisions.

Identity of a record: its provider key or an alias of it, including its
iCalendar UID (``ical:<uid>``) for a single, non-recurring event; a date never
links two records.

Recurring series (A2; live Google probe 2026-11-30).  A series master is one
record, keyed by the series' event id and marked by the alias
``recurring:<key>`` (basis ``recurring_series``).  It follows the table above
with the series' first slot as its slot: the business's acceptance of the
master is ``scheduled`` (Google marked every ordinary occurrence accepted with
it), a cancelled or declined master ends it, and a master whose acceptance
Google withdrew awaits the business's response.  The ledger never holds a
version per occurrence; olo.series_state expands the rule of the version in
force, at read time, in a bounded window.

Google returns each moved or cancelled occurrence as its own event
(``recurringEventId`` + ``originalStartTime``), recorded as its own record under
the occurrence's id and owned by the counterparty its own revision names.  When
the business's acceptance of the series was in force at the revision's time and
the rule in force then produces the occurrence's original slot, the business
already held that slot: the occurrence's record starts with
``occurrence_covered`` at the original slot, stamped with the start of the
business's uninterrupted acceptance and citing a series version of the
occurrence's own counterparty (``<series version document>#<original start>``),
and the occurrence's own revision then applies like any event's (Fable's
recurring provider-record decision, ``_series_cover``).  The acceptance is the
series record's as a whole: a change of counterparty does not interrupt it; a
cancellation, decline or awaited response does.  An occurrence revision not
newer than its start is not applied (stale_revision).  An occurrence naming a
counterparty with no series version yet waits; each new acceptance of a series
re-queues its occurrence revisions that found no record.

A series and all its occurrences share one iCalendar UID (confirmed against
live Google, 2026-11-27), so for them the UID names the series, not a meeting:
it never links or aliases a recurring revision.  The occurrence's place in its
series is recorded apart, as the alias ``series:<series key>@<original start>``
(basis ``series_occurrence``), which no matcher consults.

Ordering.  Revisions apply in Google's ``updated`` order: an older revision
arriving after a newer one (a full resync after an expired sync token,
reordered pages, a revision whose counterparty identity was settled late) never
rolls the record back.  It is recorded as a *late* version (Fable, X1 decision
2): under the counterparty it names, with the change it made to what that
counterparty held at its time (``_current_as_of``), so it reaches that
counterparty's history only; it never reassigns the record, never becomes its
current state, and adds no alias and re-queues nothing.  One that changed
nothing then records nothing.

Counterparty (the provider-record rule).  The event is one record whatever its
counterparty: its identity is its provider key alone.  The counterparty is a
versioned attribute, the event's single verified counterparty (identity stage)
at each revision: its one outside participant, or none (decision A).  A newer
revision whose verified counterparty differs from the record's current one is
applied to the same record: first a
``counterparty_changed`` version (olo.ledger.reassign), then the revision's own
change, if any.  Nothing is skipped and nothing waits for an operator; earlier
versions keep the counterparty they had, and the record's version increases,
so anything based on the earlier version is stale.  A revision with several
outside participants (decision A, olo.participants) is recorded with none and
never held for an operator; only a contested address makes a revision
'ambiguous' in the identity stage, applied once that is settled.  A revision
naming no counterparty is recorded
with none (an owner-only block, a hold booked by phone, a series with no guest
yet); no contact is created for it.  A deletion stub names nobody because
Google omits its attendees, not because the event has none: it acts for the
record's current counterparty (``inherited_contact``).

Operator assignment (Fable's A3 decision). An operator's identity decision on a calendar signal
reaches its record only through the record's newest applied revision: when that signal produced
it and the record has no counterparty, one ``counterparty_changed`` version labelled as the
operator's (olo.ledger.assign_by_operator: its source the decision, its time the decision's) and
the event's current state restated as the new holder's own version are written with the identity
decision, or nothing is (``assign_record``). No existing version changes. Otherwise the record
is untouched and the decision says why (``assignment_plan``). An association an operator
established is not ended by a later revision naming no outside party (it says nothing about the
counterparty): that revision acts for the current holder. One naming any outside party —
several, or one whose identity is not yet resolved — ends it. A revision naming a counterparty
decides as always, one with several outside participants is recorded with none (decision A), and
a provider-established association still ends when a revision drops its counterparty. A decision
that leaves its signal several participants reaches no record, and so does one on a revision
naming any outside party: only a revision naming none lets an operator's decision establish
ownership (Fable, X2).

Evidence.  The full event document (the content blob) is read, never
rewritten; the stage only records versions and outcomes.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Optional

from olo.ledger import (
    CANCELLED,
    COUNTERPARTY_CHANGED,
    DECLINED,
    IN_FORCE_CHANGES,
    OCCURRENCE_COVERED,
    OPERATOR_DECISION,
    PROVIDER_KEY_PREFIX,
    PROVIDER_SOURCE_KINDS,
    RECURRENCE_CHANGED,
    RESCHEDULED,
    RESPONSE_AWAITED,
    RESPONSE_RESTORED,
    RESTORED,
    SCHEDULED,
    STATUS_AWAITING_RESPONSE,
    STATUS_CANCELLED,
    STATUS_SCHEDULED,
    NewestRevision,
    OutcomeKind,
    ProviderRevision,
    add_alias,
    alias_target,
    assign_by_operator,
    counterparty,
    get_all_versions,
    get_current_state,
    state_of,
    version_view,
    reassign,
    record,
    utc_instant,
)
from olo.participants import names_outside_party, provider_counterparty
from olo.signals import format_utc, signal_handle

__all__ = [
    "CALENDAR_EVENT_KINDS",
    "AssignmentPlan",
    "AssignmentRefused",
    "Revision",
    "Step",
    "assign_record",
    "assignment_plan",
    "decide",
    "event_key",
    "inherited_contact",
    "is_deletion_stub",
    "newest_revision",
    "process_calendar_signal",
    "read_revision",
    "requeue_misjudged_occurrences",
]

CALENDAR_EVENT_KINDS: frozenset[str] = PROVIDER_SOURCE_KINDS

#: Marks a record as a recurring series: alias ``recurring:<key>``.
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

#: outcome → commitment_status (the processing state in signal_resolution)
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
    """The provider key of one calendar event (or one occurrence)."""
    return f"{PROVIDER_KEY_PREFIX}{calendar_id}:{event_id}"


@dataclass(frozen=True)
class Revision:
    """One revision of a calendar event, as far as its provider record needs it."""
    key: str
    status: str                     # confirmed | tentative | cancelled
    updated: Optional[str]          # UTC; None when Google gave no valid time
    date: Optional[str]             # local start date (YYYY-MM-DD)
    original_date: Optional[str]    # occurrence's original date (exceptions)
    bound: bool                     # business organises or has accepted
    declined: bool                  # business's response is 'declined'
    series: bool                    # recurring series master
    start: Optional[str] = None     # start dateTime with offset (None: all-day)
    ical_uid: str = ""              # iCalUID shared with its invitation emails
    series_key: str = ""            # the series' key, for an occurrence of one
    original_start: str = ""        # the occurrence's original slot, as Google gave it
    organiser: str = ""             # business | counterparty | "" (not in this revision)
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
    """The provider record's current state, as decide() needs it."""
    record_id: str
    status: Optional[str]
    date: Optional[str]             # the slot the business holds, or last held (awaiting)
    latest: Optional[datetime]      # last recorded calendar revision
    start: Optional[str] = None     # its start time, when known
    #: (date, start) of the event's slot awaiting the business's response, if any
    awaiting: Optional[tuple[str, Optional[str]]] = None
    #: a series' recurrence lines in its version in force (None: unknown)
    recurrence: Optional[tuple[str, ...]] = None

    @property
    def held(self) -> bool:
        """A record exists and is not cancelled."""
        return self.status is not None and self.status != STATUS_CANCELLED


@dataclass(frozen=True)
class Step:
    outcome: str
    reason: str
    change: Optional[str] = None
    slot_date: Optional[str] = None
    slot_start: Optional[str] = None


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
        organiser=("business" if organiser_self else "counterparty") if named else "",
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
    """What one revision states about its record (see the module table)."""
    if rev.updated is None:
        return Step(OUTCOME_NO_INPUT, "revision has no valid 'updated' time to order it by")
    if cur is not None and cur.latest is not None and utc_instant(rev.updated) < cur.latest:
        return Step(OUTCOME_STALE,
                    "an older revision than the one the record already reflects")
    if rev.status == "cancelled" or rev.declined:
        return _ended(rev, cur)
    held = cur is not None and cur.held
    if not rev.bound:
        if not held:
            return Step(OUTCOME_NO_COMMITMENT,
                        f"no record: the business neither organises nor has accepted the event "
                        f"(event status {rev.status!r})")
        return _awaited(rev, cur)
    if rev.status != "confirmed":
        return (Step(OUTCOME_NO_CHANGE, f"event status {rev.status!r}; the record is unchanged")
                if held else
                Step(OUTCOME_NO_COMMITMENT, f"not confirmed (event status {rev.status!r})"))
    if rev.date is None:
        return Step(OUTCOME_NO_INPUT, "event has no readable start date")
    if cur is None or cur.status == STATUS_CANCELLED:
        return Step(OUTCOME_APPLIED, "event scheduled" if cur is None else "event restored",
                    change=SCHEDULED if cur is None else RESTORED,
                    slot_date=rev.date, slot_start=rev.start)
    if cur.date == rev.date and _same_instant(cur.start, rev.start):
        if cur.awaiting is not None:
            return Step(OUTCOME_APPLIED, "the business accepted the event again at the slot "
                        "it held", change=RESPONSE_RESTORED, slot_date=rev.date,
                        slot_start=rev.start)
        if rev.series and cur.recurrence is not None and cur.recurrence != rev.recurrence:
            return Step(OUTCOME_APPLIED, "the series' recurrence rule changed and the business's "
                        f"acceptance stands ({'; '.join(rev.recurrence) or 'no rule'})",
                        change=RECURRENCE_CHANGED, slot_date=rev.date, slot_start=rev.start)
        return Step(OUTCOME_NO_CHANGE,
                    "revision does not change the event's date or time "
                    "(attendees, title or notes only)")
    what = "moved to another time the same day" if cur.date == rev.date else "rescheduled"
    return Step(OUTCOME_APPLIED, f"event {what}", change=RESCHEDULED,
                slot_date=rev.date, slot_start=rev.start)


def _ended(rev: Revision, cur: Optional[Current]) -> Step:
    """A cancelled event, or one whose business response is 'declined'."""
    cancelled = rev.status == "cancelled"
    what = "cancelled" if cancelled else "declined by the business"
    if cur is None:
        return Step(OUTCOME_NO_COMMITMENT, f"event {what} with no record of it")
    if not cur.held:
        return Step(OUTCOME_NO_CHANGE, f"event {what}; its record is already ended")
    return Step(OUTCOME_APPLIED, f"event {what}", change=CANCELLED if cancelled else DECLINED,
                slot_date=cur.date, slot_start=cur.start)


def _awaited(rev: Revision, cur: Current) -> Step:
    """The business's response no longer covers the event's current revision."""
    if rev.date is None:
        return Step(OUTCOME_NO_INPUT, "event has no readable start date")
    if (cur.awaiting is not None and cur.awaiting[0] == rev.date
            and _same_instant(cur.awaiting[1], rev.start)):
        return Step(OUTCOME_NO_CHANGE, "this slot already awaits the business's response")
    same = cur.date == rev.date and _same_instant(cur.start, rev.start)
    what = ("the business's response was reset at the slot it held"
            if same else "the event moved")
    return Step(OUTCOME_APPLIED, f"{what}; the business's response is awaited "
                f"(no longer 'accepted')", change=RESPONSE_AWAITED,
                slot_date=rev.date, slot_start=rev.start)


def _current(conn: sqlite3.Connection, record_id: str, *, series: bool = False) -> Current:
    state = get_current_state(conn, record_id) or {}
    instants = [utc_instant(v["occurred_at"]) for v in get_all_versions(conn, record_id)
                if v["source_kind"] in CALENDAR_EVENT_KINDS]
    instants = [i for i in instants if i is not None]
    awaiting = state.get("status") == STATUS_AWAITING_RESPONSE
    return Current(record_id, state.get("status"),
                   state.get("held_date") if awaiting else state.get("scheduled_date"),
                   max(instants) if instants else None,
                   state.get("held_start") if awaiting else state.get("scheduled_start"),
                   (state["slot_date"], state.get("slot_start")) if awaiting else None,
                   _rule_in_force(conn, state) if series else None)


def _current_as_of(conn: sqlite3.Connection, record_id: str, contact_id: str,
                   rev: Revision) -> Optional[Current]:
    """What *contact_id* ('' for none) held of the record when *rev* was made: its own state
    versions with an older provider time, in provider order (late ones included: they are
    its history).  None when it held nothing then."""
    at = utc_instant(rev.updated)
    mine = [v for v in version_view(get_all_versions(conn, record_id))
            if v["change"] != COUNTERPARTY_CHANGED and (v["contact_id"] or "") == contact_id
            and (utc_instant(v["occurred_at"]) or at) < at]
    if not mine:
        return None
    mine.sort(key=lambda v: (utc_instant(v["occurred_at"]), v["version"]))
    state = state_of(mine)
    awaiting = state["status"] == STATUS_AWAITING_RESPONSE
    return Current(record_id, state["status"],
                   state["held_date"] if awaiting else state["scheduled_date"], None,
                   state["held_start"] if awaiting else state["scheduled_start"],
                   (state["slot_date"], state["slot_start"]) if awaiting else None,
                   _rule_in_force(conn, state) if rev.series else None)


def _record_late(conn: sqlite3.Connection, rev: Revision, handle: str, contact_id: str,
                 kind: str, record_id: str, now: str,
                 doc: Callable[[str, str], str]) -> tuple[str, str, Optional[str], Optional[int]]:
    """A revision older than one already applied to *record_id* (see Ordering).  One already
    recorded under another counterparty, decided again after re-settlement changed its
    participants, is recorded as history under its own counterparty now (Fable, X2), citing
    the revision with that holder (``_decision_doc``); never as the current state."""
    step = decide(rev, _current_as_of(conn, record_id, contact_id, rev))
    why = "a late revision (older than one already applied)"
    if step.change is None:
        return (step.outcome, f"{why}: {step.reason}",
                record_id if step.outcome == OUTCOME_NO_CHANGE else None, None)
    held = {r[0] or "" for r in conn.execute(
        "SELECT contact_id FROM provider_record_versions WHERE record_id=? AND source_doc_id=?",
        (record_id, rev.doc_id))}
    applied = record(conn, ProviderRevision(
        provider_key=rev.key, contact_id=contact_id, change=step.change,
        source_doc_id=doc("late", contact_id) if held and contact_id not in held else rev.doc_id,
        source_kind=kind, occurred_at=rev.updated or "",
        slot_date=step.slot_date, slot_start=step.slot_start, organizer=rev.organiser,
        notes=handle), recorded_at=now)
    return (_LEDGER_OUTCOME[applied.outcome], f"{why}: {step.reason}; "
            f"{applied.outcome.value}: {applied.message}", applied.record_id, applied.version)


def _rule_in_force(conn: sqlite3.Connection, state: dict) -> Optional[tuple[str, ...]]:
    doc = version_document(conn, state.get("notes") or "")
    return None if doc is None else tuple(str(x) for x in doc.get("recurrence") or [])


def version_document(conn: sqlite3.Connection, notes: str) -> Optional[dict]:
    """The calendar event resource a version cites (its notes, ``sig:<source>:<signal>``), or
    None when it cites no stored signal.  A signal is found by its source and external id
    together, never by its external id alone (F8)."""
    from olo.store import signal_by_handle
    row = signal_by_handle(conn, notes)
    if row is None:
        return None
    payload = json.loads(row[6]) if isinstance(row[6], str) else (row[6] or {})
    return _event_document(conn, row[1], payload) or _document_from_payload(payload)


def acceptance_in_force(versions: list[dict]) -> Optional[dict]:
    """The version that began the business's current, uninterrupted hold of the event (no
    end and no awaited response since), or None when it holds nothing."""
    since: Optional[dict] = None
    for v in sorted(versions, key=lambda v: (utc_instant(v["occurred_at"]) or _EPOCH, v["version"])):
        if v["change"] in (CANCELLED, DECLINED, RESPONSE_AWAITED):
            since = None
        elif v["change"] in IN_FORCE_CHANGES and since is None:
            since = v
    return since


@dataclass(frozen=True)
class SeriesCover:
    """The business's series acceptance that covers one occurrence (Fable's recurring
    provider-record decision): when the acceptance began, record-wide, and the occurrence's own
    counterparty's series version that the coverage cites."""
    record_id: str
    since: str                # the start of the business's uninterrupted acceptance (an instant)
    cite: dict                # a series version owned by the occurrence's counterparty


def _by_time(versions: list[dict]) -> list[dict]:
    return sorted(versions, key=lambda v: (utc_instant(v["occurred_at"]) or _EPOCH, v["version"]))


def _holder_at(versions: list[dict], at: datetime) -> Optional[str]:
    """Who held the series at provider time *at* ('' for none; None before its first
    version): the first version's counterparty, then each applied change of counterparty's."""
    holder: Optional[str] = None
    for v in _by_time([v for v in versions if not v["late"]]):
        if (utc_instant(v["occurred_at"]) or _EPOCH) > at:
            break
        if holder is None or v["change"] == COUNTERPARTY_CHANGED:
            holder = v["contact_id"] or ""
    return holder


def _cited(versions: list[dict], contact_id: str, since: datetime,
           at: datetime) -> Optional[dict]:
    """The series version an occurrence of *contact_id* cites: that counterparty's version in
    force at *at* when it held the series then, otherwise its first in-force version of the
    business's current acceptance; None until it has one (the occurrence then waits and the
    series' re-queue decides it later).  Never another holder's version."""
    states = _by_time([v for v in versions if v["change"] != COUNTERPARTY_CHANGED
                       and not v["late"]])
    before = [v for v in states if (utc_instant(v["occurred_at"]) or _EPOCH) <= at]
    if (_holder_at(versions, at) == contact_id and before
            and (before[-1]["contact_id"] or "") == contact_id
            and before[-1]["change"] in IN_FORCE_CHANGES):
        return before[-1]
    return next((v for v in states if (v["contact_id"] or "") == contact_id
                 and v["change"] in IN_FORCE_CHANGES
                 and (utc_instant(v["occurred_at"]) or _EPOCH) >= since), None)


def _series_cover(conn: sqlite3.Connection, rev: Revision, contact_id: str) -> Optional[SeriesCover]:
    """The series acceptance covering *rev*'s original slot, evaluated at the revision's time.

    Continuity is judged on the series record as a whole: the business's acceptance began at
    the first applied in-force version since its last cancellation, decline or awaited
    response, whoever held the series — a change of counterparty is no interruption, and late
    versions never count.  The recurrence rule is the one in force at the revision's time (at
    the acceptance's start, for a revision older than it, which is stale).  Only an instant
    crosses holders: what the coverage cites is the occurrence's own counterparty's version
    (``_cited``).  None: no acceptance in force, no eligible version of that counterparty yet,
    or a rule that does not produce the slot."""
    from olo.recurrence import read_series
    if not rev.series_key or not rev.original_start or rev.original_date is None:
        return None
    row = conn.execute("SELECT id FROM provider_records WHERE provider_key=?",
                       (rev.series_key,)).fetchone()
    if row is None:
        return None
    versions = version_view(get_all_versions(conn, row[0]))
    acceptance = acceptance_in_force([v for v in versions
                                      if v["change"] != COUNTERPARTY_CHANGED and not v["late"]])
    since = utc_instant(acceptance["occurred_at"]) if acceptance else None
    if since is None:
        return None
    at = max(utc_instant(rev.updated) or since, since)
    cite = _cited(versions, contact_id, since, at)
    in_force = [v for v in _by_time(versions) if v["change"] != COUNTERPARTY_CHANGED
                and not v["late"] and (utc_instant(v["occurred_at"]) or _EPOCH) <= at]
    doc = version_document(conn, in_force[-1]["notes"] or "") if in_force else None
    if cite is None or doc is None:
        return None
    rule = read_series(doc)
    if rule.error or not rule.includes(rev.original_start):
        return None
    return SeriesCover(row[0], acceptance["occurred_at"], cite)


def _covered(rev: Revision, cover: SeriesCover, contact_id: str) -> ProviderRevision:
    """The occurrence's original slot as the business's acceptance held it: stamped with when
    that acceptance began, citing only the occurrence's own counterparty's series version."""
    c = cover.cite
    return ProviderRevision(
        provider_key=rev.key, contact_id=contact_id, change=OCCURRENCE_COVERED,
        source_doc_id=f"{c['source_doc_id']}#{rev.original_start}", source_kind=c["source_kind"],
        occurred_at=cover.since, slot_date=rev.original_date,
        slot_start=_start_time({"dateTime": rev.original_start}), organizer=c["organizer"],
        notes=c["notes"])


def _not_after_acceptance(rev: Revision, cover: SeriesCover) -> bool:
    """*rev* cannot tell the occurrence's state under the business's acceptance.

    An occurrence revision older than the start of the business's uninterrupted acceptance
    predates it (stale); one at the same instant that is neither accepted nor ended would be
    ordered after the acceptance it coincides with only by its version number, not by the
    provider."""
    inst, since = utc_instant(rev.updated), utc_instant(cover.since)
    if inst is None or since is None or inst < since:
        return True
    return inst == since and not (rev.bound or rev.declined or rev.status == "cancelled")


def requeue_series_occurrences(conn: sqlite3.Connection, payload: dict, contact_id: str,
                               now: str, why: str) -> int:
    """Re-queue this counterparty's revisions of the series' occurrences that found no record,
    so a new acceptance of the series decides them.  *contact_id* '' is the series with no
    counterparty, and its occurrences with none — several outside parties included, whatever
    their participants (decision A: olo.participants.provider_counterparty)."""
    marks = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    rows = conn.execute(
        "SELECT sr.source, sr.signal_id FROM signal_resolution sr JOIN signals s"
        " ON s.source = sr.source AND s.external_id = sr.signal_id"
        f" WHERE sr.commitment_outcome IN (?, ?) AND s.kind IN ({marks})"
        "   AND json_extract(s.payload, '$.recurring_event_id')=?"
        "   AND json_extract(s.payload, '$.calendar_id')=?",
        (OUTCOME_NO_COMMITMENT, OUTCOME_STALE, *sorted(CALENDAR_EVENT_KINDS),
         payload.get("event_id"), payload.get("calendar_id"))).fetchall()
    n = 0
    for source, signal_id in rows:
        if provider_counterparty(conn, source, signal_id)[0] == contact_id:
            n += conn.execute(
                "UPDATE signal_resolution SET commitment_status='pending', updated_at=?,"
                " commitment_reason='re-queued: ' || ? WHERE source=? AND signal_id=?",
                (now, why, source, signal_id)).rowcount
    return n


def requeue_misjudged_occurrences(conn: sqlite3.Connection, source: str, now: str) -> int:
    """Re-queue, through the series' own re-queue, the occurrence revisions decided
    ``stale_revision`` under the earlier rule that read the business's acceptance from the
    current holder's versions alone (Fable's recurring provider-record decision).

    Only a revision the record-level acceptance no longer finds stale is re-queued, so each
    misjudged revision is re-queued once (deciding it changes its outcome) and a genuinely
    stale one never is.  One whose counterparty has no eligible series version yet is left to
    the re-queue that version's arrival makes.  Returns how many rows were re-queued."""
    marks = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    rows = conn.execute(
        "SELECT sr.signal_id, s.payload FROM signal_resolution sr JOIN signals s"
        " ON s.source = sr.source AND s.external_id = sr.signal_id"
        f" WHERE sr.source=? AND sr.commitment_outcome=? AND sr.commitment_status <> 'pending'"
        f"   AND s.kind IN ({marks})"
        "   AND json_extract(s.payload, '$.recurring_event_id') IS NOT NULL",
        (source, OUTCOME_STALE, *sorted(CALENDAR_EVENT_KINDS))).fetchall()
    series: set[tuple[str, str, str]] = set()
    for signal_id, raw in rows:
        contact = provider_counterparty(conn, source, signal_id)[0]
        payload = json.loads(raw) if isinstance(raw, str) else (raw or {})
        doc = _event_document(conn, source, payload) or _document_from_payload(payload)
        rev = read_revision(doc, str(payload.get("calendar_id") or ""))
        if _record_of(conn, rev) is not None:
            continue          # its occurrence has a record now: that record decides it
        cover = _series_cover(conn, rev, contact or "")
        if cover is not None and not _not_after_acceptance(rev, cover):
            series.add((str(payload.get("recurring_event_id")),
                        str(payload.get("calendar_id") or ""), contact or ""))
    n = 0
    for event_id, calendar_id, contact in sorted(series):
        conn.execute("BEGIN IMMEDIATE")
        n += requeue_series_occurrences(
            conn, {"event_id": event_id, "calendar_id": calendar_id}, contact, now,
            "the business's acceptance of the series continued across its change of "
            "counterparty")
        conn.execute("COMMIT")
    return n


def _record_of(conn: sqlite3.Connection, rev: Revision) -> Optional[str]:
    """The record holding this event's identity, whatever its counterparty: its provider key
    as name or alias, else — for a single, non-recurring event only — its iCalendar UID."""
    row = conn.execute("SELECT id FROM provider_records WHERE provider_key=?",
                       (rev.key,)).fetchone()
    if row:
        return row[0]
    for alias in (rev.key, f"ical:{rev.link_uid}" if rev.link_uid else ""):
        target = alias_target(conn, alias) if alias else None
        if target:
            return target
    return None


def _named(conn: sqlite3.Connection, record_id: str) -> str:
    row = conn.execute("SELECT provider_key FROM provider_records WHERE id=?",
                       (record_id,)).fetchone()
    return row[0] if row else ""


def is_deletion_stub(payload: dict) -> bool:
    """The revision is Google's deletion stub: cancelled, naming no organiser."""
    return payload.get("status") == "cancelled" and not payload.get("organizer_email")


def inherited_contact(conn: sqlite3.Connection, source: str, payload: dict) -> tuple[str, str]:
    """``(contact_id, ambiguity_reason)`` of a deletion stub, from the event's record.

    Google returns a deleted event to incremental sync as a stub (id, status, updated) with
    no organiser or attendees, so the identity stage finds no counterparty in it.  The event
    id is the provider's own record identity: the stub belongs to the record's current
    counterparty — or, for an occurrence with no record of its own, its series record's.
    With no record, the counterparty the event's earlier revisions were verified for; two
    different ones there is ambiguous; none leaves the stub unresolved (there is nothing of
    theirs to cancel).
    """
    event_id, calendar_id = payload.get("event_id"), payload.get("calendar_id")
    if not event_id:
        return "", ""
    for eid in dict.fromkeys((event_id, payload.get("recurring_event_id") or event_id)):
        key = event_key(str(calendar_id or ""), str(eid))
        row = conn.execute("SELECT contact_id FROM provider_records WHERE provider_key=?",
                           (key,)).fetchone()
        target = alias_target(conn, key) if row is None else None
        if target:
            row = conn.execute("SELECT contact_id FROM provider_records WHERE id=?",
                               (target,)).fetchone()
        if row is not None:
            return row[0], ""
    ids = sorted({event_id, payload.get("recurring_event_id") or event_id})
    marks = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    # A revision naming several outside parties has no counterparty (decision A), even with
    # one resolved participant: the event then has none to inherit.
    found = {provider_counterparty(conn, source, r[0])[0] or None for r in conn.execute(
        "SELECT sr.signal_id FROM signals s JOIN signal_resolution sr"
        "  ON sr.signal_id = s.external_id AND sr.source = s.source"
        f" WHERE s.source=? AND s.kind IN ({marks}) AND sr.identity_status='resolved'"
        f"   AND json_extract(s.payload, '$.event_id') IN ({','.join('?' * len(ids))})"
        "   AND json_extract(s.payload, '$.calendar_id')=?",
        (source, *sorted(CALENDAR_EVENT_KINDS), *ids, calendar_id))}
    if None in found:
        return "", ""
    contacts = sorted(found)
    if len(contacts) > 1:
        return "", (f"earlier revisions of calendar event {event_id} name "
                    f"{len(contacts)} counterparties: {', '.join(contacts)}")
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
    """business | counterparty | "": who organised the event's earlier revisions (a deletion
    stub names no organiser)."""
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
    return "business" if row[0] else "counterparty"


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
    """``(record, step)`` for an occurrence with no record of its own.

    When the counterparty's accepted series covers its original slot, the occurrence's record
    is created there (the series acceptance held it) and returned; a revision that cannot tell
    the occurrence's state under that acceptance gets a stale step.  ``(None, None)``: no
    series covers it, and it is decided as an event of its own."""
    cover = _series_cover(conn, rev, contact_id)
    if cover is None:
        return None, None
    if _not_after_acceptance(rev, cover):
        return None, Step(
            OUTCOME_STALE, f"this revision of an occurrence of series {rev.series_key} is not "
            f"newer than the start of the business's uninterrupted acceptance ({cover.since}); a "
            f"later revision of the occurrence decides it")
    covered = _covered(rev, cover, contact_id)
    applied = record(conn, covered, recorded_at=now)
    if applied.outcome != OutcomeKind.CREATED or not applied.record_id:
        return None, None
    add_alias(conn, f"series:{rev.series_key}@{rev.original_start}", applied.record_id,
              OCCURRENCE_BASIS, covered.source_doc_id, now)
    return applied.record_id, None


def _series_applied(conn: sqlite3.Connection, rev: Revision, step: Step, record_id: str,
                    payload: dict, contact_id: str, now: str, *, requeued: bool = False) -> str:
    """Mark the series record; a new acceptance re-queues the occurrence revisions that found
    no record (unless the change of counterparty already did).  Returns a note for the
    reason."""
    add_alias(conn, f"{SERIES_ALIAS_PREFIX}{rev.key}", record_id, SERIES_BASIS, rev.doc_id, now)
    if requeued or step.change not in (SCHEDULED, RESTORED, RESCHEDULED, RESPONSE_RESTORED,
                                       RECURRENCE_CHANGED):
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
    record_outcome: Callable[..., None],
) -> str:
    """Record one verified calendar signal on its provider record; return its outcome.

    ``contact_id`` is the revision's verified counterparty, '' when it names none or has
    several outside participants (decision A: an event with several outside attendees is
    recorded with none).
    ``record_outcome(conn, source, signal_id, status, outcome, reason, now, *, commitment_id,
    version, attempted)`` persists the outcome; it runs in the same transaction as the write.
    """
    calendar_id = str(payload.get("calendar_id") or "")
    doc = _event_document(conn, source, payload) or _document_from_payload(payload)
    rev = read_revision(doc, calendar_id)
    if not rev.organiser:
        rev = replace(rev, organiser=_earlier_organiser(conn, source, payload))

    conn.execute("BEGIN IMMEDIATE")
    try:
        _, several = provider_counterparty(conn, source, signal_id)
        outcome, reason, record_id, version = _apply_revision(
            conn, rev, signal_handle(source, signal_id), "" if several else contact_id, kind,
            payload, now, several or names_outside_party(conn, source, signal_id))
        record_outcome(conn, source, signal_id, STATUS_OF[outcome], outcome, reason, now,
                       commitment_id=record_id, version=version, attempted=False)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return outcome


def newest_revision(conn: sqlite3.Connection, keys: tuple[str, ...]) -> NewestRevision:
    """The newest stored revision of the event the provider keys *keys* name, by Calendar's
    ``updated`` time (olo.ledger.newest_revision).  Unreadable when any stored revision's time
    is not a valid timestamp (which is newest cannot be known), or when the newest is a
    deletion stub (Google omits its attendees: who is on the event is not stated).  Refused
    when the ledger refused the newest for good (``ledger_invalid``): who it is for was never
    recorded, and the record's state is from before it."""
    found = []
    for key in keys:
        calendar_id, _, event_id = key[len(PROVIDER_KEY_PREFIX):].rpartition(":")
        found += conn.execute(
            "SELECT source, external_id, payload FROM signals WHERE kind IN"
            f" ({','.join('?' * len(CALENDAR_EVENT_KINDS))})"
            " AND json_extract(payload, '$.calendar_id')=? AND json_extract(payload,"
            " '$.event_id')=?", (*sorted(CALENDAR_EVENT_KINDS), calendar_id, event_id)
        ).fetchall()
    if not found:
        return NewestRevision("missing")
    timed = []
    for source, external_id, raw in found:
        payload = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        at = utc_instant(str(payload.get("updated") or "").replace("Z", "+00:00"))
        if at is None:
            return NewestRevision("unreadable")
        timed.append((at, source, external_id, payload))
    _, source, external_id, payload = max(timed, key=lambda t: t[:3])
    if is_deletion_stub(payload):
        return NewestRevision("unreadable")
    row = conn.execute("SELECT commitment_status, commitment_outcome FROM signal_resolution"
                       " WHERE source=? AND signal_id=?", (source, external_id)).fetchone()
    if row is None or row[0] not in ("resolved", "skipped"):
        return NewestRevision("unprocessed")
    if row[1] == OUTCOME_LEDGER_INVALID:
        return NewestRevision("refused")
    return NewestRevision("found", source, external_id)


def _carried(state: Optional[dict]) -> Optional[Step]:
    """The state a revision shows, for the counterparty it makes the record's holder, when it
    changes nothing else: the earlier holder's current state, now the new holder's own (Fable:
    a reassignment and the state from the same revision are written in one transaction).  None
    when the earlier holder had no state."""
    if not state or state.get("status") is None:
        return None
    if state["status"] == STATUS_SCHEDULED:
        return Step(OUTCOME_APPLIED, "the event as it stands, now this counterparty's",
                    change=SCHEDULED, slot_date=state["scheduled_date"],
                    slot_start=state["scheduled_start"])
    if state["status"] == STATUS_AWAITING_RESPONSE:
        return Step(OUTCOME_APPLIED, "the event as it stands, now this counterparty's; the "
                    "business's response is awaited", change=RESPONSE_AWAITED,
                    slot_date=state["slot_date"], slot_start=state["slot_start"])
    return Step(OUTCOME_APPLIED, "the event as it stands, now this counterparty's: it holds no "
                "slot", change=state["change"], slot_date=state["slot_date"],
                slot_start=state["slot_start"])


def _identify(conn: sqlite3.Connection, rev: Revision, contact_id: str, payload: dict,
              now: str) -> tuple[Optional[str], str, Optional[Step], bool]:
    """``(record, counterparty, early step, covered)`` of one revision: the record holding the
    event, the counterparty it acts for, and — for an occurrence with no record of its own —
    the record its series' acceptance covers (``covered``) or the step that decides it now."""
    mine = _record_of(conn, rev)
    if mine is not None and is_deletion_stub(payload):
        # A stub names nobody because Google omits its attendees: it acts for the record's
        # current counterparty, never as a change of counterparty.
        contact_id = counterparty(conn, mine)
    # The record holds this event only through an alias (its iCalendar UID): apply to it
    # directly, and let the event's own key name it too (a deletion stub carries no UID).
    if mine is not None and _named(conn, mine) != rev.key:
        add_alias(conn, rev.key, mine, "provider_key", rev.doc_id, now)
    if mine is None and rev.series_key:
        mine, early = _cover_occurrence(conn, rev, contact_id, now)
        return mine, contact_id, early, mine is not None
    return mine, contact_id, None, False


def _operator_established(conn: sqlite3.Connection, record_id: str) -> bool:
    """The record's latest change of counterparty came from an operator's decision."""
    row = conn.execute(
        "SELECT source_kind FROM provider_record_versions WHERE record_id=? AND change=?"
        " ORDER BY version DESC LIMIT 1", (record_id, COUNTERPARTY_CHANGED)).fetchone()
    return row is not None and row[0] == OPERATOR_DECISION


def _acting_for(conn: sqlite3.Connection, record_id: Optional[str], contact_id: str,
                named: bool) -> str:
    """The counterparty a revision that is not late acts for: only one naming no outside party
    keeps an association an operator established (see module, "Operator assignment"); one
    that *named* any — several, or one whose identity is not resolved — acts for its own
    counterparty, none when it has none (decision A; Fable, X2)."""
    if record_id is None or contact_id or named:
        return contact_id
    holder = counterparty(conn, record_id)
    return holder if holder and _operator_established(conn, record_id) else contact_id


def _apply_revision(conn: sqlite3.Connection, rev: Revision, handle: str, contact_id: str,
                    kind: str, payload: dict, now: str,
                    named: bool) -> tuple[str, str, Optional[str], Optional[int]]:
    """``(outcome, reason, record, version)`` of one revision, written (no commit).  *handle*
    is the revision's stored signal (``sig:<source>:<external id>``); *named*: it names an
    outside party (several, so its counterparty is none, or one), so an operator-established
    association does not carry over (decision A).

    A change of counterparty and the state from the same revision are written together or not
    at all: when the ledger refuses the state, the change of counterparty is rolled back too
    (D4)."""
    mine, contact_id, early, covered = _identify(conn, rev, contact_id, payload, now)
    doc = _decision_doc(conn, mine, rev.doc_id)
    step = early or decide(rev, _current(conn, mine, series=rev.series) if mine else None)
    if early is None and mine is not None and step.outcome == OUTCOME_STALE:
        return _record_late(conn, rev, handle, contact_id, kind, mine, now, doc)
    contact_id = _acting_for(conn, mine, contact_id, named)
    record_id: Optional[str] = mine if step.outcome == OUTCOME_NO_CHANGE else None
    version: Optional[int] = None
    reason, outcome = step.reason, step.outcome
    if covered:
        reason = (f"the business's acceptance of series {rev.series_key} covered the "
                  f"occurrence's original slot {rev.original_start} (recorded as v1); {reason}")
        if step.outcome == OUTCOME_NO_CHANGE:
            outcome, version = OUTCOME_APPLIED, 1
    reassigning = requeued = False
    if (mine is not None and step.outcome not in (OUTCOME_STALE, OUTCOME_NO_INPUT)
            and counterparty(conn, mine) != contact_id):
        before = get_current_state(conn, mine)
        conn.execute("SAVEPOINT calendar_reassign")
        reassigning = True
        moved = reassign(conn, mine, contact_id, source_doc_id=doc("counterparty", contact_id),
                         source_kind=kind, occurred_at=rev.updated or "", recorded_at=now,
                         notes=handle)
        if moved.outcome == OutcomeKind.INVALID:
            _undo(conn)
            return OUTCOME_LEDGER_INVALID, f"{step.reason}; reassign: {moved.message}", None, None
        record_id, version = mine, moved.version
        reason = f"{moved.message} (v{moved.version}); {reason}"
        if step.outcome in (OUTCOME_NO_CHANGE, OUTCOME_NO_COMMITMENT):
            outcome = OUTCOME_APPLIED
        if step.change is None and moved.outcome == OutcomeKind.UPDATED:
            carried = _carried(before)
            if carried is not None:
                step = replace(carried, reason=step.reason)
        if rev.series and moved.outcome == OutcomeKind.UPDATED:
            # The series is now the new counterparty's: its occurrences that found no record
            # under it are decided again, without waiting for a change of schedule.
            n = requeue_series_occurrences(conn, payload, contact_id, now,
                                           f"series {rev.key} reassigned ({rev.doc_id})")
            requeued = True
            reason += f"; re-queued {n} occurrence revision(s) of the series" if n else ""
    if step.change is None:
        if reassigning:
            conn.execute("RELEASE calendar_reassign")
        return outcome, reason, record_id, version
    revision = ProviderRevision(
        provider_key=rev.key, contact_id=contact_id, change=step.change,
        source_doc_id=doc("restated", contact_id) if reassigning else rev.doc_id,
        source_kind=kind, occurred_at=rev.updated or "", slot_date=step.slot_date,
        slot_start=step.slot_start, organizer=rev.organiser, notes=handle)
    # A linked record now holds the key as an alias, which the ledger resolves like a name.
    applied = record(conn, revision, recorded_at=now)
    if reassigning:
        if applied.outcome == OutcomeKind.INVALID:
            _undo(conn)
            return (OUTCOME_LEDGER_INVALID, f"{reason}; the change of counterparty is not "
                    f"recorded without its state: {applied.message}", None, None)
        conn.execute("RELEASE calendar_reassign")
    outcome = _LEDGER_OUTCOME[applied.outcome]
    reason = f"{reason}; {applied.outcome.value}: {applied.message}"
    record_id, version = applied.record_id, applied.version
    if record_id and outcome == OUTCOME_APPLIED:
        if rev.link_uid and not add_alias(conn, f"ical:{rev.link_uid}", record_id,
                                          "ical_uid", rev.doc_id, now):
            reason += "; invitation UID already names another record"
        if rev.series_key and rev.original_start:
            add_alias(conn, f"series:{rev.series_key}@{rev.original_start}",
                      record_id, OCCURRENCE_BASIS, rev.doc_id, now)
        if rev.series:
            reason += _series_applied(conn, rev, step, record_id, payload, contact_id, now,
                                      requeued=requeued)
    return outcome, reason, record_id, version


def _decision_doc(conn: sqlite3.Connection, record_id: Optional[str],
                  doc_id: str) -> Callable[[str, str], str]:
    """The source documents of what deciding a revision writes.  A revision decided again after
    re-settlement changed its participants (Fable, X2) is already recorded under ``doc_id``:
    the change of counterparty and the state restated as the new holder's own version it then
    writes cite it with that holder, so each is written once and a repeated re-queue writes
    nothing (the ledger keeps one version per source document)."""
    again = record_id is not None and conn.execute(
        "SELECT 1 FROM provider_record_versions WHERE record_id=? AND source_doc_id IN (?, ?)",
        (record_id, doc_id, f"{doc_id}#counterparty")).fetchone() is not None

    def doc(what: str, contact_id: str) -> str:
        if not again:
            return f"{doc_id}#counterparty" if what == "counterparty" else doc_id
        return f"{doc_id}#{what}:{contact_id or 'none'}"
    return doc


def _undo(conn: sqlite3.Connection) -> None:
    conn.execute("ROLLBACK TO calendar_reassign")
    conn.execute("RELEASE calendar_reassign")


# ── Operator assignment (Fable's A3 decision) ─────────────────────────────────

class AssignmentRefused(ValueError):
    """The ledger refused the operator's assignment; nothing of it is written."""


@dataclass(frozen=True)
class AssignmentPlan:
    """What an operator's identity decision on one signal does to a provider record: assign
    ``record_id`` (None: no record changes), and why."""
    record_id: Optional[str]
    reason: str


def _newest_revision(conn: sqlite3.Connection, record_id: str) -> Optional[dict]:
    """The record's newest applied provider version (late ones never are)."""
    applied = [v for v in version_view(get_all_versions(conn, record_id))
               if not v["late"] and v["source_kind"] in CALENDAR_EVENT_KINDS]
    return max(applied, key=lambda v: (utc_instant(v["occurred_at"]) or _EPOCH, v["version"]),
               default=None)


def assignment_plan(conn: sqlite3.Connection, source: str, signal_id: str, *,
                    several: bool = False) -> AssignmentPlan:
    """Whether an operator's assignment of this signal reaches a provider record (read only).

    Only a calendar signal the commitment stage already recorded on a record can; the record is
    assigned when it has no counterparty and this signal produced its newest applied revision.
    A signal still pending is recorded by the commitment stage under the assigned counterparty.
    A signal that has *several* participants once assigned reaches no record: an event with
    several outside attendees is recorded with none (decision A); nor does one whose revision
    names any outside party (amendment A3: only a revision naming none lets an operator's
    decision establish ownership).
    """
    row = conn.execute(
        "SELECT s.kind, sr.commitment_status, sr.commitment_id FROM signal_resolution sr"
        " JOIN signals s ON s.external_id=sr.signal_id AND s.source=sr.source"
        " WHERE sr.signal_id=? AND sr.source=?", (signal_id, source)).fetchone()
    if row is None or row[0] not in CALENDAR_EVENT_KINDS:
        return AssignmentPlan(None, "")
    if several:
        return AssignmentPlan(None, "the event has several outside participants, so its "
                                    "provider record has no counterparty (decision A); no record "
                                    "is changed")
    if row[1] == "pending":
        return AssignmentPlan(None, "the commitment stage records the revision under the "
                                    "assigned counterparty")
    if names_outside_party(conn, source, signal_id):
        return AssignmentPlan(None, "the revision names an outside party, so an operator's "
                                    "decision establishes no ownership (amendment A3); no "
                                    "record is changed")
    record_id = row[2]
    if not record_id or conn.execute("SELECT 1 FROM provider_records WHERE id=?",
                                     (record_id,)).fetchone() is None:
        return AssignmentPlan(None, "the signal produced no provider record; none is changed")
    if counterparty(conn, record_id):
        return AssignmentPlan(None, f"record {record_id} unchanged: the provider names a "
                                    "counterparty for it (the provider fact stands)")
    newest, handle = _newest_revision(conn, record_id), signal_handle(source, signal_id)
    if newest is None or newest["notes"] != handle:
        if not any(v["notes"] == handle for v in get_all_versions(conn, record_id)):
            return AssignmentPlan(None, f"record {record_id} unchanged: this signal's revision "
                                        "changed nothing, so it recorded no version (assign the "
                                        "signal of the record's newest revision)")
        return AssignmentPlan(None, f"record {record_id} unchanged: a later revision of it "
                                    "exists (assign that one)")
    return AssignmentPlan(record_id, f"record {record_id} assigned")


def assign_record(conn: sqlite3.Connection, plan: AssignmentPlan, source: str, signal_id: str,
                  contact_id: str, *, decision_id: int, now: str) -> str:
    """Write *plan* inside the caller's transaction: the operator's ownership version, then the
    event's current state restated as *contact_id*'s own version (from the newest revision,
    with its provider time), as for any change of counterparty; a series re-queues its
    occurrences as on any change of its counterparty.  Raises AssignmentRefused with nothing
    written when the ledger refuses either version.  Returns a note for the decision."""
    record_id = plan.record_id
    if record_id is None:
        return plan.reason
    newest = _newest_revision(conn, record_id)
    before = get_current_state(conn, record_id)
    handle = signal_handle(source, signal_id)
    conn.execute("SAVEPOINT operator_assign")
    moved = assign_by_operator(conn, record_id, contact_id, decision_id=decision_id,
                               decided_at=now, recorded_at=now, notes=handle)
    if moved.outcome == OutcomeKind.INVALID:
        conn.execute("ROLLBACK TO operator_assign")
        conn.execute("RELEASE operator_assign")
        raise AssignmentRefused(moved.message)
    note = f"{plan.reason} ({moved.message}, v{moved.version})"
    carried = _carried(before)
    if carried is not None and newest is not None:
        applied = record(conn, ProviderRevision(
            provider_key=_named(conn, record_id), contact_id=contact_id, change=carried.change,
            source_doc_id=f"{newest['source_doc_id']}#operator:{decision_id}",
            source_kind=newest["source_kind"], occurred_at=newest["occurred_at"],
            slot_date=carried.slot_date, slot_start=carried.slot_start,
            organizer=(before or {}).get("organizer") or "", notes=handle), recorded_at=now)
        if applied.outcome == OutcomeKind.INVALID:
            conn.execute("ROLLBACK TO operator_assign")
            conn.execute("RELEASE operator_assign")
            raise AssignmentRefused(f"the event's state is not restated: {applied.message}")
        note += f"; its current state restated as v{applied.version}"
    payload = json.loads(conn.execute(
        "SELECT payload FROM signals WHERE source=? AND external_id=?",
        (source, signal_id)).fetchone()[0])
    rev = read_revision(_event_document(conn, source, payload) or _document_from_payload(payload),
                        str(payload.get("calendar_id") or ""))
    if rev.series:
        n = requeue_series_occurrences(conn, payload, contact_id, now,
                                       f"series {rev.key} assigned by operator decision "
                                       f"{decision_id}")
        note += f"; re-queued {n} occurrence revision(s) of the series" if n else ""
    conn.execute("RELEASE operator_assign")
    return note
