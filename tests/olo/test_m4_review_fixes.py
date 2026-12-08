"""The M4 review's findings on the business agent and the approval of its proposals.

F3  a triggered turn answers one customer's one request: its tools read and propose for that
    customer and commitment only, and a confirming reply must write the move it confirms;
F4  a delegated operator decides nothing (approve, reject, reconcile, close) outside a test
    executor;
F6  a confirming reply waits for Calendar ingestion to record its move, whatever else the
    ledger records meanwhile;
F7  one rejection ends both halves of a reschedule approved as one.

The executor tests run the real executor, ledger and Calendar path against the fakes of
``test_reschedule_executor``; the tool tests load the Olo plugin through Hermes's own discovery
(``test_customer_context_tool``).  Nothing reaches Google.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from olo import agent_scope
from olo import hermes_plugin as plugin
from olo.executor import config, store
from tests.olo import test_customer_context_tool as context_tool
from tests.olo import test_reschedule_executor as reschedule_world
from tests.olo.test_calendar_authority import message
from tests.olo.test_calendar_move_executor import PASS, _ingested
from tests.olo.test_live_reschedule_extraction import request
from tests.olo.test_reschedule_executor import _sent
from tests.olo.test_s5_pipeline import answer

pytestmark = pytest.mark.platforms("linux")

business = context_tool.business
world = reschedule_world.world
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


# ── F3: the turn's scope ─────────────────────────────────────────────────────


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    return tmp_path


def test_a_turns_scope_admits_its_customer_and_commitment_only_while_it_lasts(home) -> None:
    assert agent_scope.refusal(contact_id="cid_b", now=NOW) == ""      # no turn: no scope
    with agent_scope.held("cid_a", "c1", timedelta(minutes=5), clock=lambda: NOW) as turn:
        assert agent_scope.active(NOW)
        assert agent_scope.refusal(contact_id="cid_a", commitment_id="c1", now=NOW) == ""
        assert "customer cid_a only" in agent_scope.refusal(contact_id="cid_b", now=NOW)
        assert "commitment c1 only" in agent_scope.refusal(commitment_id="c2", now=NOW)
        later = NOW + timedelta(minutes=6)                             # past its bound
        assert not agent_scope.active(later)
        assert agent_scope.refusal(contact_id="cid_b", now=later) == ""
        turn.ended()
    assert not agent_scope.scope_path().exists()


def test_a_scope_that_cannot_be_read_refuses_everything(home) -> None:
    agent_scope.scope_path().write_text("{not json", encoding="utf-8")
    assert agent_scope.active(NOW)
    assert agent_scope.refusal(contact_id="cid_a", now=NOW)
    assert agent_scope.refusal(commitment_id="c1", now=NOW)




def test_a_triggered_turns_tools_never_reach_another_customer(business) -> None:
    home, _ = business
    alice, bob = context_tool.contact(home, "alice@x.com"), context_tool.contact(home, "bob@y.com")
    with agent_scope.held(alice, "c-alice", timedelta(minutes=5)) as turn:
        assert set(context_tool.by_key(context_tool.call("alice@x.com"))) == {"ORD-1", "ORD-2"}
        for other in ("bob@y.com", bob):
            refused = context_tool.call(other)
            assert refused["code"] == "out_of_scope" and "current" not in refused
            assert "ORD-9" not in json.dumps(refused)
        for tool in (plugin.propose_reply_tool, plugin.propose_move_tool,
                     plugin.propose_reschedule_tool):
            refused = json.loads(tool({"commitment_id": "c-bob", "start_time": "10:00",
                                       "subject": "s", "body": "b"}))
            assert refused["code"] == "out_of_scope", (tool, refused)
        turn.ended()
    assert set(context_tool.by_key(context_tool.call("bob@y.com"))) == {"ORD-9"}


# ── F3: the confirming reply writes the move it confirms ─────────────────────


@pytest.mark.parametrize("body, why", [
    ("Confirmed: your appointment is now Friday, December 18, 2026, 3:00-4:00 PM.",
     "must write the new date"),
    ("Confirmed: your appointment is now Thursday, December 17, 2026, 3:00-4:00 PM."
     " December 29 is also free.", "neither the new slot's nor the old one's"),
    ("Confirmed: your appointment is now Wednesday, December 17, 2026, 3:00-4:00 PM.",
     "must write the new date"),
    ("Confirmed: your appointment is now Thursday, December 17, 2026, at 9:30 AM.",
     "gives 09:30"),
])
def test_a_reply_that_does_not_confirm_the_approved_slot_is_never_proposed(
        world, body, why) -> None:
    refused = world.reschedule(body)
    assert not refused["ok"] and why in refused["error"], refused
    assert world.ex.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0


def test_a_reply_naming_both_the_old_and_the_new_slot_is_proposed(world) -> None:
    p = world.reschedule("Your appointment has been moved from Tuesday, December 15 to"
                         " Thursday, December 17 at 3:00 PM.")
    assert p["ok"], p


# ── F4: a delegated operator decides on a test executor only ─────────────────


def _test_executor(world, on: bool) -> None:
    cfg = json.loads(world.cfg_path.read_text())
    cfg["test_executor"] = on
    world.cfg_path.write_text(json.dumps(cfg))
    world.ex.db.close()
    world.cfg = config.Config.load(world.cfg_path)
    world.ex = type(world.ex)(world.cfg)


def _state(world, rid: str) -> str:
    return store.get(world.ex.db, rid)["state"]


def test_a_delegated_operator_rejects_reconciles_and_closes_nothing_outside_a_test_executor(
        world) -> None:
    store.enroll(world.ex.db, "acme", "dev", PASS, uid=2000,
                 reach=frozenset({"calendar.move", "gmail.send"}), delegated=True)
    p = world.reschedule()
    move, reply = p["request_id"], p["confirmation"]["request_id"]
    who = {"operator": "dev", "passphrase": PASS}
    decisions = [
        {"op": "reject", "request_id": move, "reason": "x"},
        {"op": "close", "request_id": move, "reason": "x"},
        {"op": "reconcile", "request_id": move},
        {"op": "reconcile_sent", "request_id": reply, "message_id": "18c0ffee0000b001",
         "thread_id": "18c0ffee0000a001", "reason": "x"},
    ]
    for decision in decisions:
        refused = world.call({**decision, **who})
        assert not refused["ok"] and "test executor" in refused["error"], (decision, refused)
    assert (_state(world, move), _state(world, reply)) == ("proposed", "proposed")
    _test_executor(world, True)
    assert world.call({**decisions[0], **who})["ok"]


# ── F7: one rejection ends the pair ──────────────────────────────────────────


def _reject(world, rid: str) -> dict:
    return world.call({"op": "reject", "request_id": rid, "operator": "boss",
                       "passphrase": PASS, "reason": "the customer phoned"})


@pytest.mark.parametrize("half", ["move", "reply"])
@pytest.mark.parametrize("approved", [False, True])
def test_rejecting_either_half_rejects_both(world, half, approved) -> None:
    p = world.reschedule()
    move, reply = p["request_id"], p["confirmation"]["request_id"]
    if approved:
        assert world.approve_both(p)["ok"]
    mine, pair = (move, reply) if half == "move" else (reply, move)
    rejected = _reject(world, mine)
    assert rejected["ok"] and rejected["also_rejected"] == [pair], rejected
    assert (_state(world, move), _state(world, reply)) == ("rejected", "rejected")
    assert not world.execute(move)["ok"]
    assert world.step() is None and _sent(world) == [] and world.gmail.sends == []
    assert world.at()[0].startswith("2026-12-15")                 # never moved


def test_rejecting_the_reply_after_the_move_was_made_leaves_the_move_made(world) -> None:
    p = world.reschedule()
    move, reply = p["request_id"], p["confirmation"]["request_id"]
    assert world.approve_both(p)["ok"] and world.execute(move)["ok"]
    rejected = _reject(world, reply)
    assert rejected["ok"] and rejected["also_rejected"] == [], rejected
    assert (_state(world, move), _state(world, reply)) == ("executed", "rejected")
    _ingested(world)
    assert world.step() is None and _sent(world) == []


# ── F6: the reply waits for the Calendar ingestion, not for a still ledger ───


def _business_writes(world) -> None:
    """The business emails the customer about the move itself (its Sent mail, read by Gmail)."""
    said = ("your appointment has moved from Tuesday, December 15, 2026 to Thursday,"
            " December 17, 2026")
    world.biz.mail.model.routes["all set"] = answer(
        "confirm_change", said, event_type="meeting", confirmed="2026-12-17",
        prior="2026-12-15", confidence=0.95)
    world.biz.mail.run(message("biz1", f"Hi Joe, all set: {said}.", sent=True,
                               at=datetime(2026, 12, 6, 9, 0, tzinfo=UTC), thread="biz1"),
                       projection=False)
    assert world.biz.mail.resolution()["c:biz1"]["commitment_outcome"] == "calendar_authoritative"


def _earlier_email_recorded_late(world) -> None:
    """An email the customer sent before their request, recorded only now (a Gmail backlog,
    or an operator's retry): a new version of the commitment, older than the request."""
    asked = "Could we move my December 15 appointment to Thursday, December 17, 2026?"
    world.biz.mail.model.routes["Earlier"] = request(asked)
    world.biz.mail.run(message("old1", f"Earlier note. {asked}", sent=False,
                               at=datetime(2026, 12, 4, 9, 0, tzinfo=UTC), thread="old1"),
                       projection=False)
    row = world.biz.mail.resolution()["c:old1"]
    assert (row["commitment_outcome"], row["commitment_id"]) == ("applied", world.commitment)


@pytest.mark.parametrize("meanwhile", [_business_writes, _earlier_email_recorded_late])
def test_the_reply_waits_through_other_ledger_changes_until_calendar_records_the_move(
        world, meanwhile) -> None:
    p = world.reschedule()
    move, reply = p["request_id"], p["confirmation"]["request_id"]
    assert world.approve_both(p)["ok"] and world.execute(move)["ok"]
    meanwhile(world)                    # before the next Calendar ingestion
    waiting = world.execute(reply)
    assert waiting["code"] == "waiting" and _state(world, reply) == "approved", waiting
    assert world.step() is None and _sent(world) == []
    _ingested(world)
    sent = world.step()
    assert sent is not None and sent["ok"], sent
    assert len(_sent(world)) == 1 and _state(world, reply) == "executed"
