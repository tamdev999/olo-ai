"""Sanitized Google Calendar API shapes from the genuine authority probe.

Run ``acc20261130t08494351a1`` (2026-11-30, two dedicated test accounts):
the customer organised one appointment inviting the business, the business
accepted it, the customer moved it (date and time, ``sendUpdates=all``) and,
after the pre-response evidence was preserved, the business accepted again.
These are the business calendar's copies of the event as ``events.get``
returned them at each step (archive
``m3_calendar_authority_probe/evidence/probe_acc20261130t08494351a1.json``).

Kept exactly: the resource's keys, ``status``, ``sequence``, ``created``,
``updated``, ``etag``, ``start``/``end`` (UTC, as the business copy reports
them), the organiser/creator being the customer (no ``self``), the business
as the only attendee with ``self`` and its ``responseStatus``.  Replaced:
both addresses (by this suite's placeholders), the event id and iCalUID (a
synthetic id of the same shape), the title (it carried the run marker) and
``htmlLink``.
"""
from __future__ import annotations

import copy

OWNER = "owner@biz.example"
CUSTOMER = "alice@customer.example"
EVENT_ID = "a1probe0authority0shape0x"          # 26 chars, like Google's
ICAL_UID = f"{EVENT_ID}@google.com"


def _copy(updated: str, etag: str, sequence: int, response: str, day: str, hour: int) -> dict:
    return {
        "kind": "calendar#event",
        "etag": f'"{etag}"',
        "id": EVENT_ID,
        "status": "confirmed",
        "htmlLink": "https://www.google.com/calendar/event?eid=REDACTED",
        "created": "2026-11-30T08:50:13.000Z",
        "updated": updated,
        "summary": "Authority probe",
        "creator": {"email": CUSTOMER},
        "organizer": {"email": CUSTOMER},
        "start": {"dateTime": f"{day}T{hour:02d}:00:00Z", "timeZone": "UTC"},
        "end": {"dateTime": f"{day}T{hour + 1:02d}:00:00Z", "timeZone": "UTC"},
        "iCalUID": ICAL_UID,
        "sequence": sequence,
        "attendees": [{"email": OWNER, "self": True, "responseStatus": response}],
        "reminders": {"useDefault": True},
        "eventType": "default",
    }


#: The four observed business-copy revisions, in order.
INVITED = _copy("2026-11-30T08:50:22.981Z", "3592057245962526", 0, "needsAction", "2026-12-10", 14)
ACCEPTED = _copy("2026-11-30T08:51:01.386Z", "3592057322773822", 0, "accepted", "2026-12-10", 14)
MOVED = _copy("2026-11-30T08:51:32.432Z", "3592057384864030", 1, "needsAction", "2026-12-11", 16)
REACCEPTED = _copy("2026-11-30T08:52:36.297Z", "3592057512594750", 1, "accepted", "2026-12-11", 16)


def revision(base: dict, *, updated: str, response: str | None = None,
             start: str | None = None, **changes) -> dict:
    """A further revision of a probe shape (offline variations, not observed)."""
    out = copy.deepcopy(base)
    out["updated"] = updated
    if response is not None:
        out["attendees"][0]["responseStatus"] = response
    if start is not None:
        day, hour = start[:10], int(start[11:13])
        out["start"] = {"dateTime": f"{day}T{hour:02d}:00:00Z", "timeZone": "UTC"}
        out["end"] = {"dateTime": f"{day}T{hour + 1:02d}:00:00Z", "timeZone": "UTC"}
    out.update(changes)
    return out
