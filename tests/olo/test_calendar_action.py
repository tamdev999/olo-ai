"""The ledger's side of a Calendar move (olo.calendar_action; ACTION_BOUNDARY §10.1).

The appointment comes from the real Calendar path (GcalAdapter against the fake Google API)
and the customer's request from the real Gmail commitment stage, into one olo.db, as in
test_live_reschedule_extraction.py.  The move's every fact is the ledger's: the event, where
it is, its time zone, the requested date and the time the customer wrote with it in the
request's own email; the proposal adds a start time only when that email gives none.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from datetime import time
from pathlib import Path

import pytest

import olo
from olo.calendar_action import move_proposal
from olo.draft_action import DraftRefused, ledger_basis
from olo.extractor import stated_times
from olo.signal_content import PREP_READY, PreparedSignal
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
#: The live customer's second email (2026-12-05), word for word.
LIVE_18 = ("I have an appointment with you on Tuesday, December 15, 2026 at 10:00 AM. Could we "
           "move it to Friday, December 18, 2026 at 10:00 AM instead?")
DATE_ONLY = ("I have an appointment with you on Tuesday, December 15, 2026. Could we move it to "
             "Thursday, December 17, 2026?")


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


def _requested(biz, body: str = LIVE_BODY, passage: str = BOTH, **kw) -> None:
    row = biz.receive("r1", body, request(passage, **kw))   # Dec 15 -> Dec 17, by email
    assert row["commitment_outcome"] == "applied"


def test_a_move_to_the_customers_request_is_built_from_the_ledger(biz) -> None:
    _requested(biz, f"Hi, {DATE_ONLY} Thanks, Joe", DATE_ONLY)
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


def test_a_request_by_email_that_gives_no_time_keeps_the_events_time(biz) -> None:
    """M4 review F3: with no time in the customer's email, no time but the event's own is
    grounded; the agent may not choose one."""
    _requested(biz, f"Hi, {DATE_ONLY} Thanks, Joe", DATE_ONLY)
    conn = _ledger(biz)
    kept = {"start": "2026-12-17T15:00:00-05:00", "end": "2026-12-17T16:00:00-05:00"}
    assert move_proposal(conn, biz.appointment)["to"] == kept
    assert move_proposal(conn, biz.appointment, start_time="15:00")["to"] == kept
    with pytest.raises(DraftRefused, match="the event keeps its time 15:00; ask them"):
        move_proposal(conn, biz.appointment, start_time="09:30")
    for bad in ("3pm", "25:00", "15:00:00", "9:00"):
        with pytest.raises(DraftRefused, match="HH:MM"):
            move_proposal(conn, biz.appointment, start_time=bad)


def test_the_time_the_customer_wrote_with_the_date_is_the_moves(biz) -> None:
    """The live request: the new slot's time is read from the customer's own email, on the
    event's clock; a proposal may repeat it but never change it."""
    _requested(biz, f"Hi,\n{LIVE_18}\nThanks, Joe", LIVE_18, proposed="2026-12-18")
    conn = _ledger(biz)
    want = {"start": "2026-12-18T10:00:00-05:00", "end": "2026-12-18T11:00:00-05:00"}
    assert move_proposal(conn, biz.appointment)["to"] == want
    assert move_proposal(conn, biz.appointment, start_time="10:00")["to"] == want
    with pytest.raises(DraftRefused, match="asked for 10:00 in their email, not 15:00"):
        move_proposal(conn, biz.appointment, start_time="15:00")


#: The executor's view: ``python -I -S`` with a copy of the ``olo`` package alone on its path,
#: as olo.executor.install deploys it (no Hermes, no site-packages).
_AS_DEPLOYED = """
import json, sqlite3, sys
sys.path.insert(0, sys.argv[1])
from olo.calendar_action import move_proposal
import olo.executor.calendar_move, olo.executor.config, olo.executor.server
conn = sqlite3.connect(f"file:{sys.argv[2]}?mode=ro", uri=True)
print(json.dumps(move_proposal(conn, sys.argv[3])["to"]))
"""


def test_the_executor_builds_the_move_from_its_own_copy_of_olo(biz, tmp_path) -> None:
    _requested(biz, f"Hi,\n{LIVE_18}\nThanks, Joe", LIVE_18, proposed="2026-12-18")
    conn = _ledger(biz)
    conn.commit()
    conn.close()
    code = tmp_path / "code"
    shutil.copytree(Path(olo.__file__).parent, code / "olo",
                    ignore=shutil.ignore_patterns("__pycache__"))
    out = subprocess.run(
        [sys.executable, "-I", "-S", "-c", _AS_DEPLOYED, str(code), str(biz.cal.db),
         biz.appointment],
        capture_output=True, text=True, cwd=tmp_path, env={"PATH": "/usr/bin:/bin"},
        timeout=60, check=False,
    )
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["start"] == "2026-12-18T10:00:00-05:00"


def test_the_same_time_restated_with_the_new_date_is_read(biz) -> None:
    """The first live email: "Thursday, December 17, 2026 at the same time, 10:00 AM"."""
    _requested(biz)
    to = move_proposal(_ledger(biz), biz.appointment)["to"]
    assert to["start"] == "2026-12-17T10:00:00-05:00"


def test_an_email_naming_no_definite_time_is_asked_again(biz) -> None:
    body = ("Could we move my December 15, 2026 appointment to Thursday, December 17, 2026 at "
            "10 or 11am?")
    _requested(biz, body, body)
    with pytest.raises(DraftRefused, match="no single definite time"):
        move_proposal(_ledger(biz), biz.appointment, start_time="10:00")


def _said(text: str, iso: str = "2026-12-18") -> frozenset:
    signal = PreparedSignal(kind="email.content", status=PREP_READY, full_text=text,
                            authored_text=text, occurred_at="2026-12-05T00:12:13Z")
    return stated_times(signal, iso)


@pytest.mark.parametrize("text, said", [
    (LIVE_18, {time(10)}),
    ("Can we do 3pm on Friday, December 18, 2026?", {time(15)}),
    ("Friday, December 18, 2026, 15:30 works for me.", {time(15, 30)}),
    ("How about December 18 at 12:15 p.m.?", {time(12, 15)}),     # year from the email's date
    ("Could we move it to Friday, December 18, 2026?", set()),
    ("On December 15, 2026 at 10:00 AM I can't; December 18, 2026 suits me.", set()),
    ("Move it to December 18, 2026, instead of December 17, 2026 at 9am.", set()),
    ("December 18, 2026 at 10", {None}),
    ("December 18, 2026 at 10am or 2pm", {None}),
    ("10 or 11am on December 18, 2026", {None}),
    ("December 18, 2026 at 13pm", {None}),
    ("December 18, 2026 at 10am, or else December 18, 2026 at 2pm", {time(10), time(14)}),
])
def test_the_time_stated_with_a_date(text, said) -> None:
    assert _said(text) == frozenset(said)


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
