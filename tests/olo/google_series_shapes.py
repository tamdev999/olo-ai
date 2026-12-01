"""Sanitized Google Calendar API shapes from the A2 recurring-series probe.

Run ``acc20261130t213429bce8`` (2026-11-30, the two dedicated test accounts):
the customer organised a weekly series of four occurrences (``COUNT=4``,
from 2026-12-11 16:00 UTC) inviting the business; the business accepted the
series; the customer moved the second occurrence a day; the customer ended
the series early and continued it as a new series (the Calendar API's form
of "this and following": the first master's RRULE takes an ``UNTIL``, and a
new series is created); the customer cancelled the continuation's first
occurrence; the business accepted the continuation.  These are the business
calendar's revisions in the order Olo's incremental sync received them
(``singleEvents=false``, ``showDeleted=true``; archive
``m3_calendar_live_a1_a2``, ``olo_r_*.json``).

Kept exactly: the resource keys of a master and of an occurrence, ``status``,
``sequence``, ``updated``, ``start``/``end`` (UTC, ``timeZone`` UTC as the
business copy reports them), ``recurrence``, ``recurringEventId`` and
``originalStartTime``, the organiser being the customer, the business as the
only attendee with ``self`` and its ``responseStatus``, and which revisions
arrived together.  Replaced: both addresses (this suite's placeholders), the
event ids and iCalUIDs (synthetic ids of the same shape), titles, ``etag``
(not recorded) and ``htmlLink``.

Limits of the evidence, kept rather than repaired:
* The probe's split took effect at the fourth occurrence (its driver read
  Google's instance list, which puts exceptions last, as date order), so the
  first series was shortened to three occurrences and the continuation's two
  occurrences start 2027-01-01 18:00 UTC.  Google's web "this and following"
  was not exercised.
* The business never re-accepted the moved occurrence: the probe stopped at
  its own read limit after accepting the continuation.  That transition is
  tested offline only (``revision`` below), not as observed behaviour.
"""
from __future__ import annotations

import copy

OWNER = "owner@biz.example"
CUSTOMER = "alice@customer.example"
S1 = "a2s1probe0series0shape0xyz"           # 26 chars, like Google's
S2 = "a2s2probe0series0shape0xyz"
UNTIL_RULE = "RRULE:FREQ=WEEKLY;UNTIL=20270101T155959Z"


def _times(start: str) -> tuple[dict, dict]:
    day, hour = start[:10], int(start[11:13])
    return ({"dateTime": f"{day}T{hour:02d}:00:00Z", "timeZone": "UTC"},
            {"dateTime": f"{day}T{hour + 1:02d}:00:00Z", "timeZone": "UTC"})


def master(sid: str, *, updated: str, response: str, start: str, rule: str,
           created: str) -> dict:
    """A series master as events.list returned it to the business."""
    begin, end = _times(start)
    return {
        "kind": "calendar#event", "etag": '"0"', "id": sid, "status": "confirmed",
        "htmlLink": "https://www.google.com/calendar/event?eid=REDACTED",
        "created": created, "updated": updated, "summary": "Weekly series probe",
        "creator": {"email": CUSTOMER}, "organizer": {"email": CUSTOMER},
        "start": begin, "end": end, "recurrence": [rule], "iCalUID": f"{sid}@google.com",
        "sequence": 0, "attendees": [{"email": OWNER, "self": True, "responseStatus": response}],
        "reminders": {"useDefault": True}, "eventType": "default",
    }


def occurrence(sid: str, original: str, *, updated: str, response: str, start: str,
               created: str, status: str = "confirmed", sequence: int = 1) -> dict:
    """An occurrence Google returned as its own event (moved or cancelled)."""
    begin, end = _times(start)
    orig, _ = _times(original)
    return {
        "kind": "calendar#event", "etag": '"0"',
        "id": f"{sid}_{original[:10].replace('-', '')}T{original[11:13]}0000Z",
        "status": status, "htmlLink": "https://www.google.com/calendar/event?eid=REDACTED",
        "created": created, "updated": updated, "summary": "Weekly series probe",
        "creator": {"email": CUSTOMER}, "organizer": {"email": CUSTOMER},
        "start": begin, "end": end, "recurringEventId": sid, "originalStartTime": orig,
        "iCalUID": f"{sid}@google.com", "sequence": sequence,
        "attendees": [{"email": OWNER, "self": True, "responseStatus": response}],
        "reminders": {"useDefault": True}, "eventType": "default",
    }


_C1, _C2 = "2026-11-30T21:39:24.000Z", "2026-11-30T21:41:20.000Z"
_S1_START, _S2_START = "2026-12-11T16", "2027-01-01T18"

#: (step, revisions delivered by one incremental sync), in the observed order.
STEPS: list[tuple[str, list[dict]]] = [
    ("invited", [master(S1, updated="2026-11-30T21:39:33.482Z", response="needsAction",
                        start=_S1_START, rule="RRULE:FREQ=WEEKLY;COUNT=4", created=_C1)]),
    ("accepted", [master(S1, updated="2026-11-30T21:40:09.263Z", response="accepted",
                         start=_S1_START, rule="RRULE:FREQ=WEEKLY;COUNT=4", created=_C1)]),
    ("moved", [master(S1, updated="2026-11-30T21:40:38.392Z", response="accepted",
                      start=_S1_START, rule="RRULE:FREQ=WEEKLY;COUNT=4", created=_C1),
               occurrence(S1, "2026-12-18T16", updated="2026-11-30T21:40:38.392Z",
                          response="needsAction", start="2026-12-19T16", created=_C1)]),
    ("shortened", [master(S1, updated="2026-11-30T21:41:24.595Z", response="accepted",
                          start=_S1_START, rule=UNTIL_RULE, created=_C1),
                   occurrence(S1, "2026-12-18T16", updated="2026-11-30T21:41:24.595Z",
                              response="needsAction", start="2026-12-19T16", created=_C1)]),
    ("continued", [master(S2, updated="2026-11-30T21:41:28.104Z", response="needsAction",
                          start=_S2_START, rule="RRULE:FREQ=WEEKLY;COUNT=2", created=_C2)]),
    ("continuation_cancelled", [
        master(S2, updated="2026-11-30T21:42:36.468Z", response="needsAction",
               start=_S2_START, rule="RRULE:FREQ=WEEKLY;COUNT=2", created=_C2),
        occurrence(S2, _S2_START, updated="2026-11-30T21:42:36.468Z", response="needsAction",
                   start=_S2_START, created=_C2, status="cancelled")]),
    ("continuation_accepted", [
        master(S2, updated="2026-11-30T21:43:34.187Z", response="accepted",
               start=_S2_START, rule="RRULE:FREQ=WEEKLY;COUNT=2", created=_C2),
        # Accepting the series flipped the cancelled occurrence's response.
        occurrence(S2, _S2_START, updated="2026-11-30T21:43:34.187Z", response="accepted",
                   start=_S2_START, created=_C2, status="cancelled")]),
]

#: The moment the probe's last revision had arrived.
AFTER = "2026-11-30T21:45:00+00:00"


def step(name: str) -> list[dict]:
    return copy.deepcopy(dict(STEPS)[name])


def revision(base: dict, *, updated: str, response: str | None = None,
             start: str | None = None, **changes) -> dict:
    """A further revision of a probe shape (offline variations, not observed)."""
    out = copy.deepcopy(base)
    out["updated"] = updated
    if response is not None:
        out["attendees"][0]["responseStatus"] = response
    if start is not None:
        out["start"], out["end"] = _times(start)
    out.update(changes)
    return out
