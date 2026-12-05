"""The ledger's side of a Calendar move (olo.calendar_action; ACTION_BOUNDARY §10.1).

The appointment comes from the real Calendar path (GcalAdapter against the fake Google API)
and the customer's request from the real Gmail commitment stage, into one olo.db, as in
test_live_reschedule_extraction.py.  The move's every fact is the ledger's: the event, where
it is, its time zone and the requested date; the proposal adds only the start time a request
made by email does not carry.
"""

from __future__ import annotations

import sqlite3

import pytest

from olo.calendar_action import move_proposal
from olo.draft_action import DraftRefused, ledger_basis
from olo.store import connect
from tests.olo.test_calendar_commitments import ALICE, calendar, event
from tests.olo.test_executor_recovery import World
from tests.olo.test_live_reschedule_extraction import (
    APPOINTMENT,
    BOTH,
    LIVE_BODY,
    Business,
    request,
)
from tests.olo.test_s5_pipeline import Pipeline

pytestmark = pytest.mark.not_integration

FROM = {"start": "2026-12-15T15:00:00-05:00", "end": "2026-12-15T16:00:00-05:00"}


class _Organised(Business):
    """The appointment, organised as *organiser_self* says, accepted by the business."""

    def __init__(self, cal, tmp_path, *, organiser_self: bool) -> None:
        cal.put(event(APPOINTMENT, "2026-12-15", updated="2026-12-04T23:43:05.037Z",
                      organiser_self=organiser_self, guests=((ALICE, "accepted"),),
                      summary="Joe Apt"))
        cal.run()
        self.cal = cal
        self.appointment = cal.commitment(APPOINTMENT)
        self.mail = Pipeline(tmp_path, routes={})


@pytest.fixture()
def biz(tmp_path):
    with calendar(tmp_path) as cal:
        yield Business(cal, tmp_path)


def _ledger(biz) -> sqlite3.Connection:
    conn = connect(biz.cal.db)
    conn.execute(
        "INSERT OR IGNORE INTO olo_bindings VALUES ('business_id', 'biz-test', '2026-12-01T00:00:00Z')"
    )
    return conn


def _requested(biz) -> None:
    row = biz.receive("r1", LIVE_BODY, request(BOTH))       # Dec 15 -> Dec 17, by email
    assert row["commitment_outcome"] == "applied"


def test_a_move_to_the_customers_request_is_built_from_the_ledger(biz) -> None:
    _requested(biz)
    conn = _ledger(biz)
    fields = move_proposal(conn, biz.appointment, start_time="15:00")
    assert fields == {
        "business_id": fields["business_id"],
        "contact_id": fields["contact_id"],
        "commitment_id": biz.appointment,
        "basis": ledger_basis(conn, biz.appointment),
        "calendar_id": fields["calendar_id"],
        "event_id": APPOINTMENT,
        "time_zone": "America/New_York",
        "from": FROM,
        "to": {"start": "2026-12-17T15:00:00-05:00", "end": "2026-12-17T16:00:00-05:00"},
    }
    assert fields["business_id"] == "biz-test" and fields["calendar_id"]
    assert fields["contact_id"]


def test_the_time_a_request_by_email_does_not_carry_must_be_named(biz) -> None:
    _requested(biz)
    conn = _ledger(biz)
    with pytest.raises(DraftRefused, match="name the start time"):
        move_proposal(conn, biz.appointment)
    for bad in ("3pm", "25:00", "15:00:00", "9:00"):
        with pytest.raises(DraftRefused, match="HH:MM"):
            move_proposal(conn, biz.appointment, start_time=bad)
    later = move_proposal(conn, biz.appointment, start_time="09:30")["to"]
    assert later == {"start": "2026-12-17T09:30:00-05:00", "end": "2026-12-17T10:30:00-05:00"}


def test_without_a_pending_request_there_is_nothing_to_move_to(biz) -> None:
    with pytest.raises(DraftRefused, match="no pending request"):
        move_proposal(_ledger(biz), biz.appointment, start_time="15:00")


def test_an_event_already_moved_in_calendar_is_not_moved_again(biz) -> None:
    """The business moved the event in Calendar itself after the request: nothing is left to move."""
    _requested(biz)
    biz.cal.put(event(APPOINTMENT, "2026-12-17", updated="2026-12-05T01:00:00.000Z",
                      guests=((ALICE, "needsAction"),), summary="Joe Apt"))
    biz.cal.run()
    with pytest.raises(DraftRefused, match="no pending request"):
        move_proposal(_ledger(biz), biz.appointment, start_time="15:00")


def test_an_event_the_business_does_not_organise_is_never_moved(tmp_path) -> None:
    with calendar(tmp_path) as cal:
        biz = _Organised(cal, tmp_path, organiser_self=False)
        _requested(biz)
        with pytest.raises(DraftRefused, match="does not organise"):
            move_proposal(_ledger(biz), biz.appointment, start_time="15:00")


def test_a_commitment_made_by_email_has_no_event_to_move(tmp_path) -> None:
    world = World(tmp_path)
    conn = sqlite3.connect(world.ledger)
    with pytest.raises(DraftRefused, match="not a Calendar event"):
        move_proposal(conn, world.commitments[0], start_time="10:00")
