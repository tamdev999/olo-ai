"""A calendar commitment's slot comes from the calendar event only (M4 review F1).

Live, 2026-12-07: the business moved "Joe Apt" from December 21 to December 23, 10:00 in
Calendar (ledger v8, start 10:00).  Olo then sent the customer the approved confirmation,
"Your appointment has been moved from Monday, December 21 to Wednesday, December 23 at
10:00 AM", and the Gmail stage read that sent message as the business confirming the change:
v9 (email.content, no start time) replaced v8 as the slot in force, and scheduled_start became
NULL.  The ledger now refuses a confirmed state from anywhere but the event itself for a
commitment that is a calendar event, and ``restore_calendar_slot`` re-applies the event's
latest revision, read live, to a commitment such a version already overrode, keeping history.

The appointment and its move come through the real Calendar stage into olo.db.  No commitment is
read from an email any more: the customer's request and the confirmation read back from Sent
mail are the events the retired email extraction recorded (no key).  X0.5 removed the operator
link (``apply_to_commitment``) that once applied such an event to the appointment: through
``apply_event`` an email event cannot reach a provider record at all (it names no key, and a
provider key is carried by calendar events only), and the ledger's write step, which every path
goes through, still refuses it (``CALENDAR_AUTHORITATIVE``).  The v8 -> v9 history that
``restore_calendar_slot`` repairs is written as the ledger wrote it before that guard existed.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from olo import ledger
from olo.calendar_commitments import SLOT_RESTORED, restore_calendar_slot
from olo.ledger import LedgerEvent, OutcomeKind, get_all_versions, get_current_state
from olo.store import connect
from tests.olo.test_calendar_commitments import ALICE, calendar, event

pytestmark = pytest.mark.not_integration

APPOINTMENT = "joeapt"
AT_10_ON_23 = "2026-12-23T10:00:00-05:00"
MOVED = "2026-12-07T08:07:31.944Z"


def appointment(day: str, updated: str) -> dict:
    return event(APPOINTMENT, day, updated=updated, guests=((ALICE, "needsAction"),),
                 summary="Joe Apt",
                 start={"dateTime": f"{day}T10:00:00-05:00", "timeZone": "America/New_York"},
                 end={"dateTime": f"{day}T11:00:00-05:00", "timeZone": "America/New_York"})


def email_event(contact: str, msg_id: str, *, at: datetime, **kw) -> LedgerEvent:
    """The ledger event the email extraction recorded from message *msg_id* (thread ask1)."""
    return LedgerEvent(event_type="meeting", contact_id=contact, business_key="",
                       source_doc_id=f"gmail:{msg_id}",
                       source_kind="email.content", occurred_at=at.isoformat(),
                       thread_id="ask1", notes=f"sig:c:{msg_id}", **kw)


class Business:
    """The appointment, the customer's request, and the business's move in Calendar."""

    def __init__(self, cal) -> None:
        self.cal = cal
        cal.put(appointment("2026-12-21", "2026-12-06T20:24:40.530Z"))
        cal.run()
        self.cid = cal.commitment(APPOINTMENT)
        [(self.contact,)] = cal.query("SELECT contact_id FROM commitments WHERE id=?", (self.cid,))
        self.apply(email_event(self.contact, "ask1", at=datetime(2026, 12, 7, 3, 15, 53, tzinfo=UTC),
                               actor_role="customer", action="request_change",
                               proposed_date="2026-12-23", prior_confirmed_date="2026-12-21"))
        cal.put(appointment("2026-12-23", MOVED))          # the approved move
        cal.run()

    def apply(self, event: LedgerEvent) -> ledger.ApplyResult:
        """The event on the appointment's record, through the ledger's write step."""
        conn = connect(self.cal.db)
        try:
            result = ledger._append(conn, self.cid, event, event.occurred_at)
            conn.commit()
            return result
        finally:
            conn.close()

    def apply_event(self, event: LedgerEvent) -> ledger.ApplyResult:
        conn = connect(self.cal.db)
        try:
            result = ledger.apply_event(conn, event, recorded_at=event.occurred_at)
            conn.commit()
            return result
        finally:
            conn.close()

    def confirmation_sent(self) -> ledger.ApplyResult:
        """Olo's own confirming reply, read back from the business's Sent mail."""
        return self.apply(email_event(
            self.contact, "sent1", at=datetime(2026, 12, 7, 8, 19, 52, tzinfo=UTC),
            actor_role="business", action="confirm_change", confirmed_date="2026-12-23",
            prior_confirmed_date="2026-12-21"))

    def state(self) -> dict:
        conn = connect(self.cal.db)
        try:
            return get_current_state(conn, self.cid)
        finally:
            conn.close()

    def versions(self) -> list[tuple]:
        conn = connect(self.cal.db)
        try:
            return [(v["action"], v["confirmed_date"], v["confirmed_start"], v["source_kind"])
                    for v in get_all_versions(conn, self.cid)]
        finally:
            conn.close()


@pytest.fixture()
def biz(tmp_path):
    with calendar(tmp_path) as cal:
        yield Business(cal)


CALENDAR_23 = ("confirm_change", "2026-12-23", AT_10_ON_23, "calendar.event.changed")


def test_olos_own_confirmation_email_never_replaces_the_calendar_slot(biz) -> None:
    assert biz.versions()[-1] == CALENDAR_23
    [(key,)] = biz.cal.query("SELECT business_key FROM commitments WHERE id=?", (biz.cid,))
    sent = email_event(biz.contact, "sent1", at=datetime(2026, 12, 7, 8, 19, 52, tzinfo=UTC),
                       actor_role="business", action="confirm_change",
                       confirmed_date="2026-12-23", prior_confirmed_date="2026-12-21")
    for named in (sent, replace(sent, business_key=key)):     # no key, or the provider key
        refused = biz.apply_event(named)
        assert refused.outcome == OutcomeKind.INVALID and refused.version is None
    assert biz.versions()[-1] == CALENDAR_23
    row = biz.confirmation_sent()
    assert row.outcome == OutcomeKind.CALENDAR_AUTHORITATIVE
    assert row.commitment_id == biz.cid and row.version is None
    assert biz.versions()[-1] == CALENDAR_23                       # no v9
    state = biz.state()
    assert (state["status"], state["scheduled_date"], state["scheduled_start"]) == (
        "scheduled", "2026-12-23", AT_10_ON_23)
    assert state["source_kind"] == "calendar.event.changed"


@pytest.fixture()
def corrupted(biz, monkeypatch):
    """The live v8 -> v9 failure, as the ledger wrote it before it refused such versions."""
    with monkeypatch.context() as before:
        before.setattr(ledger, "_calendar_held", lambda *a: None)
        assert biz.confirmation_sent().outcome == OutcomeKind.UPDATED
    assert biz.versions()[-1] == ("confirm_change", "2026-12-23", None, "email.content")
    assert biz.state()["scheduled_start"] is None
    return biz


def restore(biz, live: dict, now: str = "2026-12-07T09:00:00Z") -> dict:
    conn = connect(biz.cal.db)
    try:
        return restore_calendar_slot(conn, biz.cid, live, now, actor="olo_hs")
    finally:
        conn.close()


def audit(biz) -> list[dict]:
    conn = connect(biz.cal.db)
    try:
        return [json.loads(r[0]) for r in conn.execute(
            "SELECT detail FROM audit_events WHERE action=? AND subject_id=?",
            (SLOT_RESTORED, biz.cid))]
    finally:
        conn.close()


def test_the_overridden_slot_is_restored_from_the_live_event_and_history_kept(corrupted) -> None:
    biz = corrupted
    done = restore(biz, appointment("2026-12-23", MOVED))
    versions = biz.versions()
    assert versions[-3:] == [CALENDAR_23,
                             ("confirm_change", "2026-12-23", None, "email.content"),
                             ("reaffirm", "2026-12-23", AT_10_ON_23, "calendar.event.changed")]
    state = biz.state()
    assert (state["scheduled_date"], state["scheduled_start"], state["version"]) == (
        "2026-12-23", AT_10_ON_23, len(versions))
    assert done["replaced"]["source_doc_id"] == "gmail:sent1"
    assert done["replaced"]["scheduled_start"] is None
    assert audit(biz) == [done]
    with pytest.raises(ValueError, match="event's own; nothing to restore"):
        restore(biz, appointment("2026-12-23", MOVED))
    assert len(biz.versions()) == len(versions) and audit(biz) == [done]
    # The calendar keeps its authority: the business's next move applies as usual.
    biz.cal.put(appointment("2026-12-28", "2026-12-07T10:00:00.000Z"))
    biz.cal.run()
    assert biz.state()["scheduled_start"] == "2026-12-28T10:00:00-05:00"


@pytest.mark.parametrize("live, why", [
    (appointment("2026-12-24", "2026-12-07T08:30:00.000Z"), "Calendar now holds revision"),
    ({**appointment("2026-12-23", MOVED), "id": "another"}, "Calendar now holds revision"),
    (appointment("2026-12-24", MOVED), "slot differs from its stored revision"),
])
def test_nothing_is_restored_unless_the_live_event_is_the_revision_applied(
        corrupted, live, why) -> None:
    before = corrupted.versions()
    with pytest.raises(ValueError, match=why):
        restore(corrupted, live)
    assert corrupted.versions() == before and audit(corrupted) == []
