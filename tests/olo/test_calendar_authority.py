"""A calendar event's slot comes from its Calendar revisions only (M4 review F1, X1).

Live, 2026-12-07: the business moved "Joe Apt" from December 21 to December 23, 10:00 in
Calendar (ledger v8, start 10:00).  Olo then sent the customer the approved confirmation,
"Your appointment has been moved from Monday, December 21 to Wednesday, December 23 at
10:00 AM", and the Gmail stage read that sent message as the business confirming the change:
v9 (email.content, no start time) replaced v8 as the slot in force, and scheduled_start became
NULL.

Since X1 the record is a provider record: every version is a Calendar revision, and the write
step (``olo.ledger.record``) refuses any other source kind outright, whatever change it states
and whether or not it names the event's provider key.  No email can write to the record, so
no slot can be overridden and nothing needs repairing (the X0.5 ``restore_calendar_slot`` repair
and its tests were removed with it).

The appointment and its move come through the real Calendar stage into olo.db.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from olo.ledger import (
    PROVIDER_SOURCE_KINDS,
    OutcomeKind,
    ProviderRevision,
    get_all_versions,
    get_current_state,
    reassign,
    record,
)
from olo.store import connect
from tests.olo.test_calendar_commitments import ALICE, calendar, event

pytestmark = pytest.mark.not_integration

APPOINTMENT = "joeapt"
AT_10_ON_23 = "2026-12-23T10:00:00-05:00"
MOVED = "2026-12-07T08:07:31.944Z"
SENT_AT = datetime(2026, 12, 7, 8, 19, 52, tzinfo=UTC).isoformat()


def appointment(day: str, updated: str) -> dict:
    return event(APPOINTMENT, day, updated=updated, guests=((ALICE, "needsAction"),),
                 summary="Joe Apt",
                 start={"dateTime": f"{day}T10:00:00-05:00", "timeZone": "America/New_York"},
                 end={"dateTime": f"{day}T11:00:00-05:00", "timeZone": "America/New_York"})


class Business:
    """The appointment and the business's move in Calendar."""

    def __init__(self, cal) -> None:
        self.cal = cal
        cal.put(appointment("2026-12-21", "2026-12-06T20:24:40.530Z"))
        cal.run()
        self.cid = cal.record(APPOINTMENT)
        [(self.contact, self.key)] = cal.query(
            "SELECT contact_id, provider_key FROM provider_records WHERE id=?", (self.cid,))
        cal.put(appointment("2026-12-23", MOVED))          # the approved move
        cal.run()

    def record(self, rev: ProviderRevision):
        conn = connect(self.cal.db)
        try:
            result = record(conn, rev, recorded_at=rev.occurred_at)
            conn.commit()
            return result
        finally:
            conn.close()

    def state(self) -> dict:
        conn = connect(self.cal.db)
        try:
            return get_current_state(conn, self.cid)
        finally:
            conn.close()

    def versions(self) -> list[tuple]:
        conn = connect(self.cal.db)
        try:
            return [(v["change"], v["slot_date"], v["slot_start"], v["source_kind"])
                    for v in get_all_versions(conn, self.cid)]
        finally:
            conn.close()


@pytest.fixture()
def biz(tmp_path):
    with calendar(tmp_path) as cal:
        yield Business(cal)


CALENDAR_23 = ("rescheduled", "2026-12-23", AT_10_ON_23, "calendar.event.changed")


def _from_email(biz, *, key: str, change: str, kind: str) -> ProviderRevision:
    """Olo's own confirming reply (or the customer's request), read back from Gmail and stated
    as if it were a revision of the appointment."""
    return ProviderRevision(provider_key=key, contact_id=biz.contact, change=change,
                            source_doc_id="gmail:sent1", source_kind=kind,
                            occurred_at=SENT_AT, slot_date="2026-12-23",
                            notes="sig:c:sent1")


@pytest.mark.parametrize("change", ["rescheduled", "response_awaited", "cancelled"])
@pytest.mark.parametrize("kind", ["email.content", "email.sent"])
def test_no_email_ever_writes_to_the_calendar_record(biz, change, kind) -> None:
    assert biz.versions()[-1] == CALENDAR_23
    for key in (biz.key, ""):                       # the provider key, or none
        refused = biz.record(_from_email(biz, key=key, change=change, kind=kind))
        assert refused.outcome == OutcomeKind.INVALID
        assert (refused.record_id, refused.version) == (None, None)
    assert biz.versions()[-1] == CALENDAR_23                       # no v9
    assert biz.cal.query("SELECT COUNT(*) FROM provider_records") == [(1,)]


def test_the_slot_in_force_is_the_calendar_events(biz) -> None:
    biz.record(_from_email(biz, key=biz.key, change="rescheduled", kind="email.content"))
    state = biz.state()
    assert (state["status"], state["scheduled_date"], state["scheduled_start"]) == (
        "scheduled", "2026-12-23", AT_10_ON_23)
    assert state["source_kind"] == "calendar.event.changed"
    assert {v[3] for v in biz.versions()} <= PROVIDER_SOURCE_KINDS
    # Nor can an email change the record's counterparty.
    conn = connect(biz.cal.db)
    try:
        moved = reassign(conn, biz.cid, "", source_doc_id="gmail:sent1",
                         source_kind="email.content", occurred_at=SENT_AT, recorded_at=SENT_AT)
    finally:
        conn.close()
    assert moved.outcome == OutcomeKind.INVALID
    # The calendar keeps its authority: the business's next move applies as usual.
    biz.cal.put(appointment("2026-12-28", "2026-12-07T10:00:00.000Z"))
    biz.cal.run()
    assert biz.state()["scheduled_start"] == "2026-12-28T10:00:00-05:00"
    assert biz.versions()[-1] == (
        "rescheduled", "2026-12-28", "2026-12-28T10:00:00-05:00", "calendar.event.changed")
