"""The M4 recheck's findings on revision 6078e5f2d4 (Neon, 2026-12-07), each as it failed.

F3  a confirming reply writes the new slot's exact time, and no other: "10:00 PM" for a 10:00 AM
    move, no time at all, a wrong time in the next sentence and "10 or 11am" were accepted;
    a turn's scope that cannot be read let an unknown customer and an empty commitment through;
    the scope was removed when the turn's client returned, while the gateway may still run it;
F6  a move whose Calendar ingestion was recorded before the executor recorded it executed (a
    reconciliation, or the sub-second race) starved its approved reply until it expired;
F2  a move's slot availability was read only at execution: the agent and the operator now see
    what Calendar showed at the proposal, and the check at execution still decides.

The executor tests run the real executor, ledger and Calendar path against the fakes of
``test_reschedule_executor``; nothing reaches Google.
"""

from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta

import pytest

from olo import agent_scope
from olo.agent_trigger import parse_stream
from olo.calendar_action import _reply_disagrees
from olo.executor import operator, store
from tests.olo import test_reschedule_executor as reschedule_world
from tests.olo.test_calendar_move_executor import PASS, TO, _ingested
from tests.olo.test_reschedule_executor import _sent

pytestmark = pytest.mark.platforms("linux")

world = reschedule_world.world
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


# ── F3: the reply writes the approved slot's exact time ──────────────────────

ON_17 = "Confirmed: your appointment is now Thursday, December 17, 2026"


@pytest.mark.parametrize("body, why", [
    (f"{ON_17} at 3:00 AM.", "gives 03:00"),                               # am for pm
    (f"{ON_17}, 3:00-4:00 AM.", "gives 03:00, 03:00-04:00, 04:00"),
    (f"{ON_17}.", "must write the new start time, 3:00 PM"),                # no time
    (f"{ON_17}. See you at 4:30 PM!", "gives 16:30"),                       # detached
    (f"{ON_17} at 3 or 4pm.", "not one exact clock time (3 or 4pm"),       # alternatives
    (f"{ON_17} at 3.", "not one exact clock time (3)"),                     # no am/pm
    (f"{ON_17} at 3:00 PM. Please arrive by noon.", "not one exact clock time (noon)"),
])
def test_a_reply_that_misstates_or_omits_the_approved_time_is_never_proposed(
        world, body, why) -> None:
    refused = world.reschedule(body)
    assert not refused["ok"] and why in refused["error"], refused
    assert world.ex.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0


@pytest.mark.parametrize("body", [
    reschedule_world.BODY,                                                  # 3:00-4:00 PM
    f"{ON_17} at 15:00.",
    f"{ON_17}, 3:00 PM to 4:00 PM.",
    "Your appointment has moved from Tuesday, December 15 at 3:00 PM to Thursday, December 17"
    " at 3 p.m.",
])
def test_a_reply_writing_the_approved_time_exactly_is_proposed(world, body) -> None:
    assert world.reschedule(body)["ok"]


def _move(start: str, end: str) -> dict:
    return {"from": {"start": "2026-12-21T12:00:00-05:00", "end": "2026-12-21T13:00:00-05:00"},
            "to": {"start": start, "end": end}}


@pytest.mark.parametrize("written, agrees", [("12:00 PM", True), ("12:00 AM", False)])
def test_noon_and_midnight_are_told_apart(written, agrees) -> None:
    moving = _move("2026-12-23T12:00:00-05:00", "2026-12-23T13:00:00-05:00")
    why = _reply_disagrees(f"Moved to Wednesday, December 23 at {written}.", moving,
                           "2026-12-07T08:00:00Z")
    assert (why == "") is agrees, why


# ── F3: the turn's scope ─────────────────────────────────────────────────────


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    (tmp_path / "home" / "olo").mkdir(parents=True)
    return tmp_path


def test_a_scope_that_cannot_be_read_refuses_an_unknown_customer_and_an_empty_commitment(
        home) -> None:
    agent_scope.scope_path().write_text("{not json", encoding="utf-8")
    assert agent_scope.refusal(contact_id="", now=NOW)
    assert agent_scope.refusal(commitment_id="", now=NOW)


def test_the_scope_outlasts_a_turn_whose_client_returned_before_the_gateway_ended(
        home) -> None:
    with agent_scope.held("cid_a", "c1", timedelta(minutes=5), clock=lambda: NOW):
        pass                                     # the client was killed, or crashed
    later = NOW + timedelta(minutes=4)           # the gateway may still be running the turn
    assert "customer cid_a only" in agent_scope.refusal(contact_id="cid_b", now=later)
    after = NOW + timedelta(minutes=6)
    assert not agent_scope.active(after)
    with agent_scope.held("cid_a", "c1", timedelta(minutes=5), clock=lambda: after) as turn:
        turn.ended()                             # the client saw the gateway finish it
    assert not agent_scope.active(after)


def test_the_next_turn_waits_out_a_scope_still_in_force(home) -> None:
    t = [NOW]
    waited: list[float] = []

    def sleep(seconds: float) -> None:
        waited.append(seconds)
        t[0] += timedelta(seconds=seconds)

    with agent_scope.held("cid_a", "c1", timedelta(minutes=5), clock=lambda: t[0]):
        pass
    with agent_scope.held("cid_b", "c2", timedelta(minutes=5), clock=lambda: t[0],
                          sleep=sleep):
        assert sum(waited) >= 300 and t[0] >= NOW + timedelta(minutes=5)
        assert agent_scope.refusal(contact_id="cid_b", commitment_id="c2", now=t[0]) == ""


def test_a_turn_is_over_only_when_its_stream_carries_the_gateways_result() -> None:
    started = json.dumps({"type": "system", "session_id": "s1"})
    result = json.dumps({"type": "result", "session_id": "s1"})
    assert parse_stream([started, result], 0).ended
    assert not parse_stream([started], 0).ended


# ── F6: a move reconciled after its Calendar ingestion still has its reply sent ─


def _drop_the_patchs_answer_and_its_lookup(world) -> None:
    """The PATCH is applied but its answer lost, and so is the lookup that follows."""
    world.gcal.fail("PATCH", "drop", applied=True)
    world.gcal.before_patch = lambda: world.gcal.fail("GET", "drop")


def test_a_move_reconciled_after_calendar_ingestion_recorded_it_sends_its_reply(world) -> None:
    p = world.reschedule()
    move, reply = p["request_id"], p["confirmation"]["request_id"]
    assert world.approve_both(p)["ok"]
    _drop_the_patchs_answer_and_its_lookup(world)
    unsettled = world.execute(move)
    assert store.get(world.ex.db, move)["state"] == "reconciliation_required", unsettled
    _ingested(world)                             # Calendar ingestion records the move first
    world.gcal.before_patch = None
    done = world.call({"op": "reconcile", "request_id": move, "operator": "boss",
                       "passphrase": PASS})
    assert done["ok"] and store.get(world.ex.db, move)["state"] == "executed", done
    sent = world.step()
    assert sent is not None and sent["ok"], sent
    assert len(_sent(world)) == 1 and store.get(world.ex.db, reply)["state"] == "executed"


# ── F2: the slot's availability, as Calendar showed it at the proposal ───────


def _status(world, rid: str) -> dict:
    return world.call({"op": "status", "request_id": rid})


def _shown(rv: dict) -> str:
    out = io.StringIO()
    with redirect_stdout(out):
        operator.show(rv)
    return out.getvalue()


def test_the_agent_and_the_operator_see_the_slot_is_free(world) -> None:
    p = world.reschedule()
    assert p["availability"] == "free", p
    for rid in (p["request_id"], p["confirmation"]["request_id"]):
        seen = _status(world, rid)["availability"]
        assert seen["found"] == "free" and seen["checked_at"], seen
    pending = world.call({"op": "pending"})["requests"]
    assert {r["availability"]["found"] for r in pending} == {"free"}
    assert "Slot        free (Calendar," in _shown(_status(world, p["request_id"]))


def test_a_busy_slot_is_shown_at_the_proposal_and_the_move_still_refused_at_execution(
        world) -> None:
    world.gcal.put(world.calendar_id, "dentist", TO["start"], TO["end"])
    p = world.reschedule()
    assert p["ok"] and p["availability"].startswith("the approved slot is not free"), p
    shown = _shown(_status(world, p["request_id"]))
    assert "1 other event(s)" in shown and "CHECK BEFORE APPROVING" in shown
    assert world.approve_both(p)["ok"]
    refused = world.execute(p["request_id"])
    assert not refused["ok"] and world.gcal.count("PATCH") == 0, refused
    assert world.step() is None and _sent(world) == [] and world.gmail.sends == []


def test_an_unreadable_availability_is_shown_as_unknown_and_proposes_all_the_same(
        world) -> None:
    world.gcal.fail("LIST", "status", 503)
    p = world.reschedule()
    assert p["ok"] and p["availability"].startswith("unknown:"), p
    assert _status(world, p["request_id"])["availability"]["found"].startswith("unknown:")
