"""The executor's side of the context-first agent (olo.executor.agent_slots).

The business agent names the days, reads every slot the business's rules allow and Calendar
shows free, chooses one, and proposes the move with its confirming reply for one approval.
The executor checks what is checkable without reading the customer's words: the rules,
Calendar now, that the move changes something, that the reply confirms exactly the slot.  The
reply is sent once the ledger shows the request carried out at that slot, whatever words the
customer used (on the deployed baseline it waited for the phrase grammar, which reads few).

The ledger, executor, Calendar writer and sender are real, against the fakes; the executor's
clock is fixed at the evening the email was sent.  Nothing reaches Google.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from olo.executor import protocol, store
from tests.olo.test_calendar_move_executor import AGENT, SUBJECT, _ingested
from tests.olo.test_m4_period_reschedule import (  # the fixture
    _busy,
    _configure,
    _monday_9,
    worlds,
)
from tests.olo.test_reschedule_executor import _sent

pytestmark = pytest.mark.platforms("linux")

#: Wording the phrase grammar never read: relative to the appointment itself.
DAY_AFTER = ("Something came up and I can't make our appointment. Could we move it to the "
             "day after instead? Afternoons are best.")
#: The appointment (Tuesday, December 15, 3-4 PM New York) moved one day on.
WEDNESDAY_3 = {"start": "2026-12-16T15:00:00-05:00", "end": "2026-12-16T16:00:00-05:00"}
CONFIRM_WED = ("No problem: your appointment is now Wednesday, December 16, 2026, "
               "3:00 PM - 4:00 PM.")


def _find(world, first: str = "2026-12-14", last: str = "2026-12-18") -> dict:
    return world.call({"op": "find_slots", "commitment_id": world.commitment,
                       "first_day": first, "last_day": last}, AGENT)


def _to(world, start: str = WEDNESDAY_3["start"], body: str = CONFIRM_WED,
        note: str = "") -> dict:
    p = world.call({"op": "propose_reschedule_to", "commitment_id": world.commitment,
                    "start": start, "subject": SUBJECT, "body": body, "note": note}, AGENT)
    if p["ok"]:  # the customer's email is in the mailbox, in its thread
        reply = p["confirmation"]["action"]["reply"]
        world.gmail.add_thread(reply["thread_id"], SUBJECT, reply["in_reply_to"])
    return p


def test_the_rules_the_executor_enforces_are_what_the_agent_reads(worlds) -> None:
    world = worlds(asked=DAY_AFTER)
    out = world.call({"op": "business_rules"}, AGENT)
    assert out["ok"], out
    assert out["rules"]["time_zone"] == "America/New_York"
    assert out["rules"]["hours"]["mon"] == [["09:00", "17:00"]]
    assert "sat" not in out["rules"]["hours"]
    _configure(world, None)
    refused = world.call({"op": "business_rules"}, AGENT)
    assert (refused["ok"], refused["code"]) == (False, "no_scheduling_rules")


def test_every_free_slot_is_listed_the_current_one_and_busy_ones_never(worlds) -> None:
    world = worlds(asked=DAY_AFTER)
    _busy(world, "lunch", "16T12:00:00", "16T13:00:00")
    out = _find(world)
    assert out["ok"], out
    starts = [s["start"] for s in out["slots"]]
    assert starts == sorted(starts) and not out["truncated"]
    # Monday 9:00 through Friday's last hour, on the 30-minute grid, 60 minutes long.
    assert starts[0] == "2026-12-14T09:00:00-05:00"
    assert starts[-1] == "2026-12-18T16:00:00-05:00"
    # The appointment's own slot is never offered: a move there changes nothing.
    assert "2026-12-15T15:00:00-05:00" not in starts
    assert "2026-12-15T14:30:00-05:00" in starts  # its own event is not busy
    # 15 minutes clear around the lunch event: no slot from 11:00 to 13:30 on Wednesday.
    for blocked in ("11:00", "11:30", "12:00", "12:30", "13:00"):
        assert f"2026-12-16T{blocked}:00-05:00" not in starts
    assert "2026-12-16T10:30:00-05:00" in starts  # clear until 11:45, before lunch
    assert "2026-12-16T13:30:00-05:00" in starts
    assert out["current"] == {"start": "2026-12-15T15:00:00-05:00",
                              "end": "2026-12-15T16:00:00-05:00"}


def test_the_weekend_and_the_notice_period_have_no_slots(worlds) -> None:
    world = worlds(asked=DAY_AFTER)
    out = _find(world, "2026-12-05", "2026-12-07")  # Sat, Sun, and Monday after the notice
    assert out["ok"], out
    assert [s["start"][:10] for s in out["slots"]] == ["2026-12-07"] * 15


@pytest.mark.parametrize("first, last, code", [
    ("2026-12-18", "2026-12-14", "bad_range"),
    ("2026-12-01", "2027-01-31", "bad_range"),
])
def test_a_range_backwards_or_too_long_is_refused(worlds, first, last, code) -> None:
    world = worlds(asked=DAY_AFTER)
    out = _find(world, first, last)
    assert (out["ok"], out["code"]) == (False, code)


def test_no_rules_no_slots(worlds) -> None:
    world = worlds(asked=DAY_AFTER, rules=None)
    out = _find(world)
    assert (out["ok"], out["code"]) == (False, "no_scheduling_rules")
    p = _to(world)
    assert (p["ok"], p["code"]) == (False, "no_scheduling_rules")


def test_the_agents_slot_is_moved_to_and_confirmed_once_whatever_the_customer_wrote(
    worlds,
) -> None:
    world = worlds(asked=DAY_AFTER)
    p = _to(world, note='{"basis": [{"quote": "the day after"}]}')
    assert p["ok"], p
    move, reply = p["move"]["action"], p["confirmation"]["action"]
    assert move["to"] == WEDNESDAY_3
    assert move["clear"] == {"start": "2026-12-16T14:45:00-05:00",
                             "end": "2026-12-16T16:15:00-05:00"}
    assert (reply["slot"], reply["asked"], reply["chosen"]) == (WEDNESDAY_3, "2026-12-16",
                                                                 "agent")
    assert p["availability"] == "free"
    notes = [e["detail"] for e in world.ex.db.execute(
        "SELECT detail FROM events WHERE event='agent_basis' AND request_id=?",
        (p["request_id"],))]
    assert notes == ['[1/1] {"basis": [{"quote": "the day after"}]}']
    assert world.approve_both(p)["ok"]
    assert world.execute(p["request_id"])["ok"]
    assert world.step() is None and _sent(world) == []  # the ledger has not seen it yet
    _ingested(world, "2026-12-16", **_monday_9("2026-12-16", 15))
    sent = world.step()
    assert sent and sent["ok"] and sent["operation"] == protocol.SEND_OPERATION, sent
    assert world.step() is None and len(_sent(world)) == 1


def test_the_reply_waits_for_the_ledger_to_show_the_approved_slot(worlds) -> None:
    world = worlds(asked=DAY_AFTER)
    p = _to(world)
    assert world.approve_both(p)["ok"] and world.execute(p["request_id"])["ok"]
    _ingested(world, "2026-12-16", **_monday_9("2026-12-16", 14))  # moved elsewhere since
    world.step()
    assert _sent(world) == []
    row = store.get(world.ex.db, p["confirmation"]["request_id"])
    assert row["state"] != "executed"


@pytest.mark.parametrize("start, why", [
    ("2026-12-15T15:00:00-05:00", "already at that slot"),
    ("2026-12-16T15:10:00-05:00", "off the business's 30-minute grid"),
    ("2026-12-16T16:30:00-05:00", "outside the business's working hours"),
    ("2026-12-19T15:00:00-05:00", "outside the business's working hours"),  # Saturday
    ("2026-12-05T15:00:00-05:00", "within the business's 1440-minute notice"),
])
def test_a_slot_the_rules_refuse_or_that_changes_nothing_is_not_proposed(
    worlds, start, why
) -> None:
    world = worlds(asked=DAY_AFTER)
    body = CONFIRM_WED
    p = _to(world, start=start, body=body)
    assert not p["ok"] and why in p["error"], p
    assert world.call({"op": "pending"}, AGENT)["requests"] == []


def test_a_slot_taken_in_calendar_is_refused_when_proposed(worlds) -> None:
    world = worlds(asked=DAY_AFTER)
    _busy(world, "other", "16T16:05:00", "16T16:30:00")  # inside the 15 minutes after
    p = _to(world)
    assert not p["ok"] and "no longer free" in p["error"], p


def test_a_slot_taken_after_approval_is_not_moved_to_and_nothing_is_sent(worlds) -> None:
    world = worlds(asked=DAY_AFTER)
    p = _to(world)
    assert world.approve_both(p)["ok"]
    _busy(world, "late", "16T15:30:00", "16T16:30:00")
    made = world.execute(p["request_id"])
    assert not made["ok"] and world.gcal.count("PATCH") == 0, made
    world.step()
    assert _sent(world) == []


@pytest.mark.parametrize("body", [
    "Your appointment is now Thursday, December 17, 2026, 3:00 PM - 4:00 PM.",
    "Your appointment is now Wednesday, December 16, 2026, 2:00 PM.",
    "Your appointment is moved; we've sent you a new calendar invitation.",
])
def test_a_reply_that_does_not_confirm_exactly_the_slot_is_refused(worlds, body) -> None:
    world = worlds(asked=DAY_AFTER)
    p = _to(world, body=body)
    assert not p["ok"] and p["code"] == "ledger_refused", p


def test_the_chosen_marker_is_part_of_what_the_operator_approves(worlds) -> None:
    world = worlds(asked=DAY_AFTER)
    p = _to(world)
    reply = store.get(world.ex.db, p["confirmation"]["request_id"])
    action = json.loads(reply["action_json"])
    assert action["chosen"] == "agent"
    assert reply["action_hash"] == hashlib.sha256(
        protocol.canonical_json(action).encode("utf-8")).hexdigest()


def test_the_new_requests_are_refused_on_the_operator_socket(worlds) -> None:
    world = worlds(asked=DAY_AFTER)
    out = world.call({"op": "find_slots", "commitment_id": world.commitment,
                      "first_day": "2026-12-14", "last_day": "2026-12-18"})
    assert out["ok"] is False and out["code"] in ("not_permitted", "peer_refused"), out
