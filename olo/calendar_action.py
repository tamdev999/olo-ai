"""olo/calendar_action.py — the ledger's side of the second action: move a Calendar event to the
slot its customer asked for (docs/olo/m4/ACTION_BOUNDARY.md §10).

Reads olo.db and builds what the executor's Calendar writer does; it holds no credential and
executes nothing.  As for a draft (``olo.draft_action``), every fact the move depends on
comes from the ledger: the event (the commitment's provider key, ``gcal:<calendar>:<event>``),
its latest revision as ingested (where it is, who organises it, its time zone), and the
customer's pending request.  A request made in Calendar carries its new start; one made by
email carries the date, and the time is the one the customer wrote with that date in the
request's own email ("Friday, December 18, 2026 at 10:00 AM"), on the event's own clock.
When the email states none, the event keeps its own time (a proposal may name no other: M4
review F3); where the ledger or the email states one, a proposal's time must agree with it.
The reply confirming a move must write the new date, and no date but the new and the old one,
and the new start time, and no clock time but the new slot's start and end; and it may promise
nothing the approval does not do (``RESCHEDULE_EFFECTS``: no invitation, notification, reminder
or other message).

``move_proposal`` returns the action's fields, or raises ``DraftRefused`` saying why no move
can be proposed.  ``reschedule_proposal`` returns a move's fields and those of the reply that
confirms it, for one approval; ``move_confirmed`` says whether the ledger now shows that move
made, as the customer asked (ACTION_BOUNDARY §11).
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime, time, timedelta
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from olo.calendar_commitments import CALENDAR_EVENT_KINDS
from olo.draft_action import (
    DraftRefused,
    business_id,
    carried_out,
    completed_period,
    completed_request,
    draft_proposal,
    ledger_basis,
)
from olo.executor.protocol import RESCHEDULE_EFFECTS, instant
from olo.executor.scheduling import (
    DAY_PARTS,
    Choice,
    SchedulingRules,
    earliest_slot,
    free_slots,
    window_days,
)
from olo.extractor import stated_times, written_dates
from olo.ledger import PROVIDER_KEY_PREFIX, STATUS_SCHEDULED, get_current_state
from olo.request_window import Period, read_period
from olo.signal_content import load_prepared_signal

_HHMM = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")


def _event_key(business_key: str) -> tuple[str, str]:
    if not business_key.startswith(PROVIDER_KEY_PREFIX):
        raise DraftRefused("the commitment is not a Calendar event")
    calendar_id, _, event_id = business_key[len(PROVIDER_KEY_PREFIX) :].rpartition(":")
    if not calendar_id or not event_id:
        raise DraftRefused(f"the commitment's key {business_key!r} names no event")
    return calendar_id, event_id


def _latest_revision(
    conn: sqlite3.Connection, calendar_id: str, event_id: str
) -> tuple[str, dict[str, Any]]:
    marks = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    row = conn.execute(
        f"SELECT source, payload FROM signals WHERE kind IN ({marks})"
        "   AND json_extract(payload, '$.event_id')=?"
        "   AND json_extract(payload, '$.calendar_id')=?"
        " ORDER BY occurred_at DESC, id DESC LIMIT 1",
        (*sorted(CALENDAR_EVENT_KINDS), event_id, calendar_id),
    ).fetchone()
    if row is None:
        raise DraftRefused("no revision of the event has been ingested")
    payload = json.loads(row[1]) if isinstance(row[1], str) else row[1]
    return row[0], payload


def _time_zone(conn: sqlite3.Connection, source: str, payload: dict[str, Any]) -> str:
    """The event's own time zone, from its stored full resource; "" when not recorded."""
    from olo.blobs import get_blob_raw

    refs = payload.get("content_refs") or []
    raw = get_blob_raw(source, refs[0].get("sha256", ""), conn) if refs else None
    try:
        doc = json.loads(raw) if raw is not None else {}
    except ValueError:
        doc = {}
    start = doc.get("start") if isinstance(doc, dict) else None
    zone = start.get("timeZone", "") if isinstance(start, dict) else ""
    return zone if isinstance(zone, str) else ""


def _problem(payload: dict[str, Any]) -> str:
    if payload.get("status") == "cancelled":
        return "the event is cancelled"
    if payload.get("recurrence") or payload.get("recurring_event_id"):
        return "the event is recurring or part of a series"
    if payload.get("organizer_self") is not True:
        return "the business does not organise this event, so it cannot move it"
    return ""


def _request_email(conn: sqlite3.Connection, commitment_id: str, source_doc_id: str) -> Any:
    """The request's own email (the version from *source_doc_id*), prepared; None if none."""
    row = conn.execute(
        "SELECT r.source, r.signal_id FROM signal_resolution r"
        "  JOIN commitment_versions v ON v.commitment_id = r.commitment_id"
        "   AND v.version = r.commitment_version"
        " WHERE v.commitment_id=? AND v.source_doc_id=? AND r.commitment_outcome='applied'",
        (commitment_id, source_doc_id),
    ).fetchone()
    return None if row is None else load_prepared_signal(conn, row[0], row[1])


def emailed_times(
    conn: sqlite3.Connection, commitment_id: str, source_doc_id: str, day: str
) -> frozenset[Optional[time]]:
    """The times a request's own email (the version from *source_doc_id*) states with *day*."""
    prepared = _request_email(conn, commitment_id, source_doc_id)
    return frozenset() if prepared is None else stated_times(prepared, day)


def requested_period(
    conn: sqlite3.Connection, commitment_id: str, source_doc_id: str, *,
    sent_at: Optional[str], current: Optional[str],
) -> tuple[Optional[Period], str]:
    """The period a request that names no date asks for, read from its own email
    (``olo.request_window``), or None and why not ("" when it names none at all).  *current*
    is the appointment's start, which the customer may name."""
    prepared = _request_email(conn, commitment_id, source_doc_id)
    if prepared is None:
        return None, ""
    try:
        reference: Optional[date] = date.fromisoformat(str(sent_at or "")[:10])
    except ValueError:
        reference = None
    return read_period(prepared.authored_text, reference=reference, current=instant(current))


def _asked(start_time: str, emailed: frozenset[Optional[time]]) -> Optional[time]:
    """The start time on the requested date: the email's, or the proposal's when it states
    none."""
    asked: Optional[time] = None
    if start_time:
        m = _HHMM.fullmatch(start_time)
        if m is None:
            raise DraftRefused("the start time must be HH:MM (24-hour)")
        asked = time(int(m.group(1)), int(m.group(2)))
    if None in emailed or len(emailed) > 1:
        raise DraftRefused(
            "the customer's email gives no single definite time for that date: ask them"
        )
    if emailed:
        (said,) = emailed
        if asked is not None and asked != said:
            raise DraftRefused(
                f"the customer asked for {said:%H:%M} in their email, not {start_time}"
            )
        return said
    return asked


def _new_start(
    state: dict[str, Any], asked: Optional[time], begins: datetime, zone: str
) -> datetime:
    """The requested start: the ledger's, or the requested date at *asked* in the event's
    time zone (its offset when it names none)."""
    ledger = instant(state.get("pending_proposed_start"))
    if ledger is not None:
        if asked is not None and ledger.timetz().replace(tzinfo=None) != asked:
            raise DraftRefused(
                f"the customer asked for {ledger.isoformat()}, not {asked:%H:%M}"
            )
        return ledger
    if asked is None:
        raise DraftRefused(
            "the customer's request gives only the date: name the start time they asked"
            " for (HH:MM)"
        )
    day = date.fromisoformat(state["pending_proposed_date"])
    if zone:
        try:
            return datetime.combine(day, asked, tzinfo=ZoneInfo(zone))
        except ZoneInfoNotFoundError:
            raise DraftRefused(f"the event's time zone {zone!r} is unknown") from None
    return datetime.combine(day, asked, tzinfo=begins.tzinfo)


def _movable(conn: sqlite3.Connection, commitment_id: str) -> tuple[
        dict[str, Any], str, str, str, dict[str, Any], datetime, datetime]:
    """The commitment's state, its event (calendar, event id, ingestion source and latest
    revision) and its slot, once it is a scheduled event the business may move, with its
    customer's change request pending; else DraftRefused."""
    state = get_current_state(conn, commitment_id)
    if state is None:
        raise DraftRefused(f"no commitment {commitment_id}")
    calendar_id, event_id = _event_key(state["business_key"] or "")
    if state["status"] != STATUS_SCHEDULED:
        raise DraftRefused(
            f"the commitment is {state['status']}: only a scheduled event is moved"
            " (an event already moved in Calendar is answered there)"
        )
    if not (
        state.get("pending_action") == "request_change"
        and state.get("pending_actor_role") == "customer"
    ):
        raise DraftRefused("the customer has no pending request to move it to")
    source, payload = _latest_revision(conn, calendar_id, event_id)
    problem = _problem(payload)
    if problem:
        raise DraftRefused(problem)
    begins, ends = instant(payload.get("start")), instant(payload.get("end"))
    if begins is None or ends is None or ends <= begins:
        raise DraftRefused("the event is not a timed event")
    confirmed = instant(state.get("scheduled_start"))
    if confirmed is None or confirmed != begins:
        raise DraftRefused(
            "the event's latest revision is not the ledger's confirmed slot"
        )
    return state, calendar_id, event_id, source, payload, begins, ends


def move_proposal(
    conn: sqlite3.Connection, commitment_id: str, *, start_time: str = ""
) -> dict[str, Any]:
    """The fields of a move of the commitment's event to its customer's pending request."""
    state, calendar_id, event_id, source, payload, begins, ends = _movable(conn, commitment_id)
    if not state.get("pending_proposed_date"):
        raise DraftRefused(
            "the customer's request names no date: for a period they asked for, Olo chooses"
            " the slot (olo_reschedule_slot), and the reschedule names no start time"
        )
    zone = _time_zone(conn, source, payload)
    emailed = (
        frozenset()
        if state.get("pending_proposed_start")
        else emailed_times(
            conn,
            commitment_id,
            state["pending_source_doc_id"],
            state["pending_proposed_date"],
        )
    )
    asked = _asked(start_time, emailed)
    if not emailed and not state.get("pending_proposed_start"):
        # The customer wrote no time: only the event's own is grounded (M4 review F3).
        kept = begins.timetz().replace(tzinfo=None)
        if asked is not None and asked != kept:
            raise DraftRefused(
                f"the customer's request gives only the date: the event keeps its time"
                f" {kept:%H:%M}; ask them before proposing {asked:%H:%M}"
            )
        asked = kept
    starts = _new_start(state, asked, begins, zone)
    if starts == begins:
        raise DraftRefused("the requested slot is where the event already is")
    return {
        "business_id": business_id(conn),
        "contact_id": state["contact_id"],
        "commitment_id": commitment_id,
        "basis": ledger_basis(conn, commitment_id),
        "calendar_id": calendar_id,
        "event_id": event_id,
        "time_zone": zone,
        "from": {"start": begins.isoformat(), "end": ends.isoformat()},
        "to": {
            "start": starts.isoformat(),
            "end": (starts + (ends - begins)).isoformat(),
        },
    }


def reschedule_proposal(
    conn: sqlite3.Connection,
    commitment_id: str,
    *,
    start_time: str,
    subject: str,
    body: str,
    mailbox: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """A move to the customer's pending request, and the reply confirming it: the reply goes
    in the request's own email thread, and is sent only once the ledger shows the move made."""
    moving = move_proposal(conn, commitment_id, start_time=start_time)
    state = get_current_state(conn, commitment_id)
    why = _reply_disagrees(body, moving, state.get("pending_occurred_at"))
    if why:
        raise DraftRefused(why)
    reply = draft_proposal(
        conn, commitment_id, subject=subject, body=body, mailbox=mailbox
    )
    return moving, reply | {
        "answers": state["pending_source_doc_id"] or "",
        "asked": state["pending_proposed_date"],
        "slot": moving["to"],
    }


_ADVERB = r"(?:(?:also|soon|then|now|just|\w+ly)\s+)?"
_SENT = (r"(?:re)?sent|e-?mailed|texted|messaged|forwarded|delivered|issued|notified|reminded"
         r"|contacted|called|invited")
_NOTICE = (r"(?:invit(?:e|ation)|notification|notice|reminder|alert|text|sms|message|e-?mail"
           r"|call|confirmation|update|follow-up)s?")
#: What a confirming reply may not promise: a message or an action beyond the move and the
#: reply itself (``RESCHEDULE_EFFECTS``).  A lexical backstop for the commonest false promises,
#: not a reading of the reply's meaning: the operator still reviews every reply.
_PROMISE = re.compile(
    # "we'll send you a reminder", "Google will notify you", "I'll follow up"
    r"(?:\b(?:will|shall)|['’]ll|\bgoing\s+to)\s+" + _ADVERB
    + r"(?:(?:re)?send|e-?mail|text|sms|message|call|phone|notify|remind|alert|forward|invite"
    r"|confirm|contact|reach\s+out|get\s+back|follow[\s-]+up|update\s+you|let\s+you\s+know"
    r"|keep\s+you\s+posted|be\s+in\s+touch)\b"
    # "will be sent", "you'll be notified", "has been sent", "is being sent"
    r"|(?:\b(?:will|shall)|['’]ll)\s+" + _ADVERB + r"be\s+(?:" + _SENT + r")\b"
    r"|\b(?:has|have)\s+" + _ADVERB + r"been\s+(?:" + _SENT + r")\b"
    r"|\b(?:is|are)\s+" + _ADVERB + r"being\s+(?:" + _SENT + r")\b"
    # "you'll receive an updated invite", "you should get a reminder"
    r"|\byou(?:['’]ll|\s+will|\s+should|\s+shall|['’]re\s+going\s+to|\s+are\s+going\s+to)\s+"
    + _ADVERB + r"(?:receive|get|expect)\s+(?:(?:a|an|the|your|another|one|our|new|updated"
    r"|separate|fresh|calendar|google|e-?mail|text|sms|confirmation|automatic|automated)\s+)"
    r"{0,4}" + _NOTICE + r"\b"
    # "is on its way", "headed your way", "details will follow"
    r"|\bon\s+(?:its|their)\s+way\b|\b(?:headed|heading)\s+your\s+way\b|\bwill\s+follow\b",
    re.IGNORECASE,
)
#: A clause that denies it ("No separate invitation will be sent") promises nothing.
_DENIED = re.compile(r"\b(?:no|not|never|nothing|none|neither|nor)\b|n['’]t\b", re.IGNORECASE)
_CLAUSE = re.compile(r"[.!?;:,\n]")


def _promises(body: str) -> list[str]:
    """What *body* promises beyond the move and itself, as written."""
    out = []
    for m in _PROMISE.finditer(body):
        starts = max((c.end() for c in _CLAUSE.finditer(body, 0, m.start())), default=0)
        if not _DENIED.search(body, starts, m.start()):
            out.append(m.group(0))
    return out


# ── a period, not a date: Olo chooses the slot (M4 Resolution Hardening) ───────


def window_search(
    conn: sqlite3.Connection, commitment_id: str, rules: SchedulingRules, now: datetime
) -> dict[str, Any]:
    """What choosing a slot for a request naming a period needs, read from the ledger: the
    move's fields but its target, the period's first and last day in the business's time
    zone (from the instant the customer's email was sent), the part of the day, and the span
    of time Calendar must be read over.  DraftRefused when the request names a date, no period
    Olo can read, or one already past."""
    state, calendar_id, event_id, source, payload, begins, ends = _movable(conn, commitment_id)
    if state.get("pending_proposed_date"):
        raise DraftRefused("the customer asked for a date, not a period: propose that date")
    sent = instant(state.get("pending_occurred_at"))
    if sent is None:
        raise DraftRefused("the customer's request has no send time to count its period from")
    period, why = requested_period(conn, commitment_id, state["pending_source_doc_id"],
                                   sent_at=state.get("pending_occurred_at"),
                                   current=state.get("scheduled_start"))
    if period is None:
        raise DraftRefused("the customer's request names no date, and no period Olo can"
                           f" schedule by itself{': ' + why if why else ''}; ask them")
    first, last = window_days(period.window, sent, rules.zone)
    if last < now.astimezone(rules.zone).date():
        raise DraftRefused(f"the period the customer asked for ({period.words}) is over")
    return {
        "business_id": business_id(conn),
        "contact_id": state["contact_id"],
        "commitment_id": commitment_id,
        "basis": ledger_basis(conn, commitment_id),
        "calendar_id": calendar_id,
        "event_id": event_id,
        "time_zone": _time_zone(conn, source, payload),
        "from": {"start": begins.isoformat(), "end": ends.isoformat()},
        "period": {"window": period.window, "words": period.words, "part": period.part,
                   "part_words": period.part_words},
        "first": first.isoformat(),
        "last": last.isoformat(),
        # Another event's end must be read buffer_before ahead of the first slot's start,
        # and its start buffer_after past the last slot's end (``earliest_slot``'s ``clear``).
        "read_from": datetime.combine(first, time(), rules.zone) - rules.buffer_before,
        "read_to": datetime.combine(last + timedelta(days=1), time(), rules.zone)
        + rules.buffer_after,
        "answers": state["pending_source_doc_id"] or "",
        "asked_at": state.get("pending_occurred_at"),
    }


def choose_slot(
    search: dict[str, Any], rules: SchedulingRules, busy: list[tuple[datetime, datetime]],
    now: datetime,
) -> Choice:
    """The earliest slot ``window_search``'s period allows, the event keeping its length."""
    begins, ends = instant(search["from"]["start"]), instant(search["from"]["end"])
    assert begins is not None and ends is not None  # window_search wrote them
    return earliest_slot(rules, first=date.fromisoformat(search["first"]),
                         last=date.fromisoformat(search["last"]), part=search["period"]["part"],
                         length=ends - begins, busy=busy, now=now)


def window_reschedule_proposal(
    conn: sqlite3.Connection,
    commitment_id: str,
    *,
    rules: SchedulingRules,
    busy: list[tuple[datetime, datetime]],
    now: datetime,
    subject: str,
    body: str,
    mailbox: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``reschedule_proposal`` for a request naming a period: the move goes to the earliest
    slot the business's rules allow in it, given what Calendar showed busy (*busy*), kept
    clear by the buffers; the reply must confirm exactly that slot."""
    search = window_search(conn, commitment_id, rules, now)
    choice = choose_slot(search, rules, busy, now)
    if choice.start is None or choice.end is None or choice.clear is None:
        raise DraftRefused(f"{choice.why}: answer the customer to ask for other days")
    moving = {k: search[k] for k in ("business_id", "contact_id", "commitment_id", "basis",
                                     "calendar_id", "event_id", "time_zone", "from")}
    moving["to"] = {"start": choice.start.isoformat(), "end": choice.end.isoformat()}
    moving["clear"] = {"start": choice.clear[0].astimezone(rules.zone).isoformat(),
                       "end": choice.clear[1].astimezone(rules.zone).isoformat()}
    why = _reply_disagrees(body, moving, search["asked_at"])
    if why:
        raise DraftRefused(why)
    reply = draft_proposal(conn, commitment_id, subject=subject, body=body, mailbox=mailbox)
    return moving, reply | {
        "answers": search["answers"],
        "asked": choice.start.date().isoformat(),
        "slot": moving["to"],
    }


def range_search(
    conn: sqlite3.Connection, commitment_id: str, rules: SchedulingRules, first: date,
    last: date,
) -> dict[str, Any]:
    """What listing the slots from *first* to *last* (the business's days) needs, read from
    the ledger: the move's fields but its target, and the span Calendar must be read over.
    DraftRefused unless the event may be moved (``_movable``).  No wording is read: the
    business agent chose the days (context-first)."""
    state, calendar_id, event_id, source, payload, begins, ends = _movable(conn, commitment_id)
    return {
        "business_id": business_id(conn),
        "contact_id": state["contact_id"],
        "commitment_id": commitment_id,
        "basis": ledger_basis(conn, commitment_id),
        "calendar_id": calendar_id,
        "event_id": event_id,
        "time_zone": _time_zone(conn, source, payload),
        "from": {"start": begins.isoformat(), "end": ends.isoformat()},
        "first": first.isoformat(),
        "last": last.isoformat(),
        "read_from": datetime.combine(first, time(), rules.zone) - rules.buffer_before,
        "read_to": datetime.combine(last + timedelta(days=1), time(), rules.zone)
        + rules.buffer_after,
        "answers": state["pending_source_doc_id"] or "",
        "asked_at": state.get("pending_occurred_at"),
    }


def listed_slots(
    search: dict[str, Any], rules: SchedulingRules, busy: list[tuple[datetime, datetime]],
    now: datetime,
) -> list[Choice]:
    """Every slot ``range_search``'s days allow, the event keeping its length, in order; its
    current slot is never one (a move there changes nothing)."""
    begins, ends = instant(search["from"]["start"]), instant(search["from"]["end"])
    assert begins is not None and ends is not None  # range_search wrote them
    return [c for c in free_slots(rules, first=date.fromisoformat(search["first"]),
                                  last=date.fromisoformat(search["last"]), part=None,
                                  length=ends - begins, busy=busy, now=now)
            if c.start != begins]


def agent_reschedule_proposal(
    conn: sqlite3.Connection,
    commitment_id: str,
    *,
    start: str,
    rules: SchedulingRules,
    busy: list[tuple[datetime, datetime]],
    now: datetime,
    subject: str,
    body: str,
    mailbox: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``reschedule_proposal`` to the slot starting at *start*, which the business agent
    chose: refused unless it moves the event, the business's rules allow it now and Calendar
    (*busy*) shows it clear by the buffers.  The reply must confirm exactly that slot; it is
    sent once the ledger shows this request carried out there (``move_confirmed``)."""
    starts = instant(start)
    if starts is None:
        raise DraftRefused(f"{start!r} is not an instant")
    starts = starts.astimezone(rules.zone)
    day = starts.date()
    search = range_search(conn, commitment_id, rules, day, day)
    begins, ends = instant(search["from"]["start"]), instant(search["from"]["end"])
    assert begins is not None and ends is not None  # range_search wrote them
    if starts == begins:
        raise DraftRefused("the appointment is already at that slot: a move there changes"
                           " nothing")
    stop = starts + (ends - begins)
    refused = rules.refuses(starts, stop, now)
    if refused:
        raise DraftRefused(f"the business's rules do not allow that slot: {refused}")
    clear = (starts - rules.buffer_before, stop + rules.buffer_after)
    if any(b < clear[1] and clear[0] < e for b, e in busy):
        raise DraftRefused("that slot is no longer free in Calendar: list the slots again")
    moving = {k: search[k] for k in ("business_id", "contact_id", "commitment_id", "basis",
                                     "calendar_id", "event_id", "time_zone", "from")}
    moving["to"] = {"start": starts.isoformat(), "end": stop.astimezone(rules.zone).isoformat()}
    moving["clear"] = {"start": clear[0].astimezone(rules.zone).isoformat(),
                       "end": clear[1].astimezone(rules.zone).isoformat()}
    why = _reply_disagrees(body, moving, search["asked_at"])
    if why:
        raise DraftRefused(why)
    reply = draft_proposal(conn, commitment_id, subject=subject, body=body, mailbox=mailbox)
    return moving, reply | {"answers": search["answers"], "asked": day.isoformat(),
                            "slot": moving["to"], "chosen": "agent"}


def period_kept(
    conn: sqlite3.Connection, state: dict[str, Any], request: Any, before: Optional[str]
) -> Period:
    """The period the customer's request (which names no date) asked for, or DraftRefused
    unless the event now starts on one of its days, counted on the event's own clock.
    *before* is where the appointment was when they asked, which their email may name."""
    starts = instant(state.get("scheduled_start"))
    period, why = requested_period(conn, state["id"], request["source_doc_id"],
                                   sent_at=request["occurred_at"], current=before)
    sent = instant(request["occurred_at"])
    if period is None or starts is None or sent is None:
        raise DraftRefused(
            "the customer's request named no date, and no period Olo can check the change"
            f" against{': ' + why if why else ''}: answer them in Gmail yourself")
    first, last = window_days(period.window, sent, starts.tzinfo)  # type: ignore[arg-type]
    if not first <= starts.date() <= last:
        raise DraftRefused(
            f"the business moved the event to {starts.date()}, outside the period the customer"
            f" asked for ({period.words}, {first} to {last}): answer them in Gmail yourself")
    return period


def part_kept(
    conn: sqlite3.Connection, commitment_id: str, rules: Optional[SchedulingRules]
) -> None:
    """DraftRefused when the change a reply would confirm answers a request for a part of the
    day ("next week, mornings") but the event does not start in that part, on its own clock:
    the part as the business defines it (``scheduling.day_parts``), or as usual when it has no
    rules (M4 closure L1).  A reply recorded with its move needs no check: Olo chose that slot
    inside the part, and the reply is bound to it."""
    state = get_current_state(conn, commitment_id)
    period = completed_period(conn, state) if state is not None else None
    if state is None or period is None or period.part is None:
        return
    lo, hi = rules.part(period.part) if rules is not None else DAY_PARTS[period.part]
    starts = instant(state.get("scheduled_start"))
    assert starts is not None  # completed_period checked the day it starts on
    minute = starts.hour * 60 + starts.minute
    if not lo <= minute < hi:
        raise DraftRefused(
            f"the business moved the event to {starts:%H:%M} on {starts.date()}, outside the"
            f" {period.part} ({lo // 60:02d}:{lo % 60:02d}-{hi // 60:02d}:{hi % 60:02d}) the"
            " customer asked for: answer them in Gmail yourself")


def _reply_disagrees(body: str, moving: dict[str, Any], asked_at: Optional[str]) -> str:
    """Why a confirming reply's text does not confirm the move it is approved with, or "".
    It may promise nothing beyond the move and itself (``RESCHEDULE_EFFECTS``: no invitation,
    notification, reminder or other message).  It must write the new date, every date it
    writes must be the new slot's or the old one's, it must write the new start time, and
    every clock time it writes, anywhere, must be the new slot's start or end, read exactly
    (24-hour, am/pm included: M4 review F3).  A time it writes ambiguously ("at 10",
    "10 or 11am", "noon") refuses it."""
    promised = _promises(body)
    if promised:
        return (f"the reply promises what approving it does not do"
                f" ({', '.join(repr(p) for p in promised)}). {RESCHEDULE_EFFECTS}")
    to, was = instant(moving["to"]["start"]), instant(moving["from"]["start"])
    ends = instant(moving["to"]["end"])
    assert to is not None and was is not None and ends is not None  # move_proposal built them
    new, old = to.date().isoformat(), was.date().isoformat()
    try:
        reference = date.fromisoformat(str(asked_at or "")[:10])
    except ValueError:
        reference = to.date()
    dates = written_dates(body, reference)
    if frozenset({new}) not in dates:
        return f"the reply must write the new date, {to:%A, %B} {to.day}"
    if any(not d or not d <= {new, old} for d in dates):
        return ("the reply writes a date that is neither the new slot's nor the old one's;"
                " it confirms the move only")
    return _times_disagree(body, _local(to), _local(ends.astimezone(to.tzinfo)))


def _local(at: datetime) -> time:
    return at.timetz().replace(tzinfo=None)


def _twelve(t: time) -> str:
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'PM' if t.hour >= 12 else 'AM'}"


_MERIDIEM = r"(?:\s*(?P<{0}>[ap])\.?\s?m\b\.?)?"
#: A clock time, or a range of two ("3:00-4:00 PM", "10 to 11am"), or two offered as
#: alternatives ("10 or 11am"); a number that is neither ("December 23", "2026") matches with
#: no minutes and no am/pm and is not a time.
_REPLY_CLOCK = re.compile(
    r"(?<![\d:.])(?P<h1>\d{1,2})(?!\d)(?::(?P<m1>[0-5]\d))?" + _MERIDIEM.format("ap1")
    + r"(?:\s*(?P<sep>-|–|—|\bto\b|\buntil\b|\btill\b|\bor\b|/)\s*"
    + r"(?P<h2>\d{1,2})(?!\d)(?::(?P<m2>[0-5]\d))?" + _MERIDIEM.format("ap2") + r")?",
    re.IGNORECASE,
)
_AT = re.compile(r"(?:\bat|@)\s*$", re.IGNORECASE)
_SPELLED = re.compile(r"\b(?:noon|midday|midnight|o['’]?clock)\b", re.IGNORECASE)


def _clock(hour: str, minute: Optional[str], meridiem: Optional[str]) -> Optional[time]:
    """The exact time: 12-hour with am/pm, else 24-hour HH:MM; None when it is neither."""
    h, m = int(hour), int(minute or 0)
    if meridiem:
        return time(h % 12 + (12 if meridiem.lower() == "p" else 0), m) if 1 <= h <= 12 else None
    return time(h, m) if minute is not None and h <= 23 else None


def _reply_clocks(body: str) -> tuple[list[tuple[time, Optional[time]]], list[str]]:
    """Each clock time *body* writes, as (start, end of its range or None), and what it writes
    that is a time but not one exact one."""
    clocks: list[tuple[time, Optional[time]]] = []
    unclear: list[str] = [m.group(0) for m in _SPELLED.finditer(body)]
    for m in _REPLY_CLOCK.finditer(body):
        text = m.group(0).strip()
        if not (m["m1"] or m["ap1"] or m["m2"] or m["ap2"]):
            if _AT.search(body, 0, m.start()):  # "at 10": a time, but which?
                unclear.append(text)
            continue
        if m["h2"] is None:
            one = _clock(m["h1"], m["m1"], m["ap1"])
            if one is None:
                unclear.append(text)
            else:
                clocks.append((one, None))
            continue
        if m["sep"].lower() in ("or", "/"):
            unclear.append(text)
            continue
        # A range's start takes its end's am/pm when it writes none ("3:00-4:00 PM").
        start = _clock(m["h1"], m["m1"], m["ap1"] or m["ap2"])
        end = _clock(m["h2"], m["m2"], m["ap2"])
        if start is None or end is None:
            unclear.append(text)
        else:
            clocks.append((start, end))
    return clocks, unclear


def _times_disagree(body: str, start: time, end: time) -> str:
    """Why the clock times *body* writes do not confirm the slot [start, end), or ""."""
    clocks, unclear = _reply_clocks(body)
    say = f"{_twelve(start)} to {_twelve(end)}"
    if unclear:
        return (f"the reply writes a time that is not one exact clock time ({', '.join(unclear)});"
                f" write the new slot as {say}")
    wrong = sorted({f"{t:%H:%M}" for s, e in clocks for t in (s, e)
                    if t is not None and t not in (start, end)}
                   | {f"{s:%H:%M}-{e:%H:%M}" for s, e in clocks
                      if e is not None and (s, e) != (start, end)})
    if wrong:
        return (f"the reply gives {', '.join(wrong)}; the event moves to {start:%H:%M}-"
                f"{end:%H:%M} ({say}), the only times it may write")
    if not any(s == start for s, _ in clocks):
        return f"the reply must write the new start time, {_twelve(start)}"
    return ""


def move_confirmed(conn: sqlite3.Connection, action: dict[str, Any]) -> str:
    """ "" when the ledger shows the change the confirming reply *action* was approved for:
    the business's Calendar change answered exactly the request it names, and the event is
    at the approved slot.  Otherwise why not.  Read from the ledger alone."""
    state = get_current_state(conn, action["commitment_id"])
    if state is None:
        return "the commitment is gone"
    if action.get("chosen") == "agent":  # the operator approved the slot: no wording is read
        done = carried_out(conn, state)
        if done is None:
            return "the ledger does not show the customer's request carried out"
        if (done["source_doc_id"] or "") != action["answers"]:
            return "the change the ledger shows answers another request of the customer's"
        return _at_slot(state, action)
    try:
        done = completed_request(conn, state)
    except DraftRefused as exc:
        return str(exc)
    if done is None:
        return "the ledger does not show the customer's request carried out"
    if (done["source_doc_id"] or "", done["proposed_date"] or action["asked"]) != (
        action["answers"],
        action["asked"],
    ):  # a request naming a period has no date of its own: the slot below decides
        return "the change the ledger shows answers another request of the customer's"
    return _at_slot(state, action)


def _at_slot(state: dict[str, Any], action: dict[str, Any]) -> str:
    if instant(state.get("scheduled_start")) != instant(action["slot"]["start"]):
        return (
            f"the event starts at {state.get('scheduled_start')}, not the approved"
            f" {action['slot']['start']}"
        )
    return ""
