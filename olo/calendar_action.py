"""olo/calendar_action.py — the ledger's side of the second action: move a Calendar event to the
slot its customer asked for (docs/olo/m4/ACTION_BOUNDARY.md §10).

Reads olo.db and builds what the executor's Calendar writer does; it holds no credential and
executes nothing.  As for a draft (``olo.draft_action``), every fact the move depends on
comes from the ledger: the event (the commitment's provider key, ``gcal:<calendar>:<event>``),
its latest revision as ingested (where it is, who organises it, its time zone), and the
customer's pending request.  The one thing a proposal may add is the start time the customer
asked for, when the ledger holds only the requested date (a request made by email); then it
is required, and where the ledger holds a time it must agree.

``move_proposal`` returns the action's fields, or raises ``DraftRefused`` saying why no move
can be proposed.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime, time
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from olo.calendar_commitments import CALENDAR_EVENT_KINDS
from olo.draft_action import DraftRefused, business_id, ledger_basis
from olo.ledger import PROVIDER_KEY_PREFIX, STATUS_SCHEDULED, get_current_state

OPERATION = "calendar.move_event"
_HHMM = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")


def _instant(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _event_key(business_key: str) -> tuple[str, str]:
    if not business_key.startswith(PROVIDER_KEY_PREFIX):
        raise DraftRefused("the commitment is not a Calendar event")
    calendar_id, _, event_id = business_key[len(PROVIDER_KEY_PREFIX):].rpartition(":")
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
    from olo.store import get_blob_raw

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


def _new_start(
    state: dict[str, Any], start_time: str, begins: datetime, zone: str
) -> datetime:
    """The requested start: the ledger's, or the requested date at *start_time* in the event's
    time zone (its offset when it names none)."""
    ledger = _instant(state.get("pending_proposed_start"))
    asked: Optional[time] = None
    if start_time:
        m = _HHMM.fullmatch(start_time)
        if m is None:
            raise DraftRefused("the start time must be HH:MM (24-hour)")
        asked = time(int(m.group(1)), int(m.group(2)))
    if ledger is not None:
        if asked is not None and ledger.timetz().replace(tzinfo=None) != asked:
            raise DraftRefused(
                f"the customer asked for {ledger.isoformat()}, not {start_time}"
            )
        return ledger
    if asked is None:
        raise DraftRefused(
            "the ledger holds only the requested date: name the start time the customer"
            " asked for (HH:MM)"
        )
    day = date.fromisoformat(state["pending_proposed_date"])
    if zone:
        try:
            return datetime.combine(day, asked, tzinfo=ZoneInfo(zone))
        except ZoneInfoNotFoundError:
            raise DraftRefused(f"the event's time zone {zone!r} is unknown") from None
    return datetime.combine(day, asked, tzinfo=begins.tzinfo)


def move_proposal(
    conn: sqlite3.Connection, commitment_id: str, *, start_time: str = ""
) -> dict[str, Any]:
    """The fields of a move of the commitment's event to its customer's pending request."""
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
        state.get("pending_proposed_date")
        and state.get("pending_action") == "request_change"
        and state.get("pending_actor_role") == "customer"
    ):
        raise DraftRefused("the customer has no pending request to move it to")
    source, payload = _latest_revision(conn, calendar_id, event_id)
    problem = _problem(payload)
    if problem:
        raise DraftRefused(problem)
    begins, ends = _instant(payload.get("start")), _instant(payload.get("end"))
    if begins is None or ends is None or ends <= begins:
        raise DraftRefused("the event is not a timed event")
    confirmed = _instant(state.get("scheduled_start"))
    if confirmed is None or confirmed != begins:
        raise DraftRefused(
            "the event's latest revision is not the ledger's confirmed slot"
        )
    zone = _time_zone(conn, source, payload)
    starts = _new_start(state, start_time, begins, zone)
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
