"""M4 closure: the defects the final independent audit found at a4a81190da.

M1  A period slot search or proposal held the executor's one provider slot under an empty
    tag, which every ``_busy`` guard reads as free: further searches, proposals and an
    operator's execute were let through while it ran, and its completion cleared whatever
    operation had started meanwhile.
M2  ``window_search`` read Calendar over the period with the two buffers swapped, so an event
    just before the first day (or just after the last) was missed when they differ.
L1  A standalone reply confirming the business's own Calendar change for a request naming a
    part of the day ("next week, mornings") was checked against the days only.
L3  A move Olo chose was checked against the business's rules again before it was made, but
    not against buffers grown since its proposal.

The ledger, executor, Calendar writer and sender are real, against the fakes of
``test_reschedule_executor``.  Nothing reaches Google.
"""

from __future__ import annotations

import json

import pytest

from olo.executor import server
from tests.olo.test_calendar_move_executor import AGENT, BIZ, OPERATOR, _ingested, _reply
from tests.olo.test_m4_period_reschedule import (
    MONDAY_9,
    RULES,
    _busy,
    _configure,
    _monday_9,
    _open,
    _propose,
    _slot,
    worlds,  # the fixture these tests take
)
from tests.olo.test_reschedule_executor import _sent

pytestmark = pytest.mark.platforms("linux")

MORNINGS = "Could we move it to next week, mornings if possible?"


def _begin(world, payload: dict, uid: int = AGENT):
    """One request taken as far as the socket loop takes it: its reply, or the ``Deferred``
    provider I/O it is waiting on, not yet run."""
    role = server.BUSINESS if uid == AGENT else server.OPERATOR
    return world.ex.begin(json.dumps({"business_id": BIZ, **payload}).encode(), uid, role)


def _slot_request(world) -> dict:
    return {"op": "reschedule_slot", "commitment_id": world.commitment}


# ── M1: one provider operation at a time ─────────────────────────────────────


def test_a_period_search_holds_the_writer_until_it_completes(worlds) -> None:
    world = worlds()
    search = _begin(world, _slot_request(world))
    assert isinstance(search, server.Deferred)
    proposal = {"op": "propose_reschedule", "commitment_id": world.commitment,
                "start_time": "", "subject": "Re: appointment", "body": "Confirmed."}
    for payload in (_slot_request(world), proposal):
        refused = _begin(world, payload)
        assert isinstance(refused, dict) and refused["code"] == "writer_busy", refused
    assert world.ex.advance() is None
    found = world.ex.complete(search, search.run())
    assert found["ok"] and found["slot"] == MONDAY_9
    again = _begin(world, _slot_request(world))  # free again once it completed
    assert isinstance(again, server.Deferred)
    assert world.ex.complete(again, again.run())["ok"]


def test_an_operator_execute_waits_for_a_period_search_in_flight(worlds) -> None:
    world = worlds()
    p = _propose(world)
    assert p["ok"], p
    assert world.approve_both(p)["ok"]
    search = _begin(world, _slot_request(world))
    assert isinstance(search, server.Deferred)
    busy = _begin(world, {"op": "execute", "request_id": p["request_id"]}, OPERATOR)
    assert isinstance(busy, dict) and busy["code"] == "writer_busy", busy
    assert world.ex.complete(search, search.run())["ok"]
    assert world.execute(p["request_id"])["ok"]
    assert world.gcal.count("PATCH") == 1


def test_a_completion_clears_only_its_own_operation(worlds) -> None:
    ex = worlds().ex
    with pytest.raises(ValueError):
        ex._defer("", lambda: None, lambda _: {"ok": True}, None)
    older = ex._defer("older", lambda: None, lambda _: {"ok": True}, None)
    newer = ex._defer("newer", lambda: None, lambda _: {"ok": True}, None)
    ex.complete(older, None)
    assert ex._busy == "newer"  # the newer operation still holds the writer
    ex.complete(newer, None)
    assert ex._busy == ""


# ── M2: Calendar read over the period with each buffer on its own side ───────


@pytest.mark.parametrize(
    "rules, busy, start",
    [
        # An hour kept clear before: Sunday's 23:30 event rules out Monday 00:00 and 00:30.
        (RULES | {"hours": {d: [["00:00", "24:00"]] for d in ("mon", "tue", "wed")},
                  "buffer_before_minutes": 60, "buffer_after_minutes": 0},
         ("06T23:30:00", "06T23:59:00"), "2026-12-07T01:00:00-05:00"),
        # An hour kept clear after: the next Monday's 00:30 event rules out Sunday 23:00,
        # the period's only slot.
        (RULES | {"hours": {"sun": [["23:00", "24:00"]]},
                  "buffer_before_minutes": 0, "buffer_after_minutes": 60},
         ("14T00:30:00", "14T01:00:00"), None),
    ],
)
def test_an_event_across_the_periods_edge_is_kept_clear_by_its_own_buffer(
    worlds, rules, busy, start
) -> None:
    world = worlds(rules=rules)
    _busy(world, "edge", *busy)
    found = _slot(world)
    assert found["ok"], found
    assert (found["slot"] or {}).get("start") == start


# ── L1: a confirmation keeps the part of the day asked for ───────────────────


@pytest.mark.parametrize(
    "hour, rules, why",
    [
        (10, RULES, None),
        (14, RULES, "outside the morning (00:00-12:00)"),
        # The business's own morning ends at 10:00.
        (10, RULES | {"day_parts": {"morning": ["08:00", "10:00"]}},
         "outside the morning (08:00-10:00)"),
        (14, None, "outside the morning (00:00-12:00)"),  # no rules: the usual morning
    ],
)
def test_a_change_the_business_made_is_confirmed_only_in_the_part_of_day_asked_for(
    worlds, hour, rules, why
) -> None:
    world = worlds(asked=MORNINGS, rules=rules)
    _ingested(world, "2026-12-08", **_monday_9("2026-12-08", hour))
    confirm = _reply(world, "Confirmed: your appointment is now Tuesday, December 8, 2026.")
    if why is None:
        assert confirm["ok"], confirm
    else:
        assert confirm["code"] == "ledger_refused" and why in confirm["error"], confirm
        assert _open(world) == []


def test_olo_still_proposes_a_morning_slot_for_a_morning_request(worlds) -> None:
    world = worlds(asked=MORNINGS)
    p = _propose(world)
    assert p["ok"], p
    assert p["move"]["action"]["to"] == MONDAY_9


# ── L3: buffers grown since the proposal ─────────────────────────────────────


@pytest.mark.parametrize(
    "buffers, made",
    [
        ({"buffer_before_minutes": 60}, False),
        ({"buffer_after_minutes": 30}, False),
        ({"buffer_before_minutes": 0, "buffer_after_minutes": 0}, True),  # narrower: kept
    ],
)
def test_a_move_is_made_only_if_its_approved_span_covers_the_buffers_now(
    worlds, buffers, made
) -> None:
    world = worlds()
    p = _propose(world)
    assert p["ok"], p
    _configure(world, RULES | buffers)
    assert world.approve_both(p)["ok"]
    out = world.execute(p["request_id"])
    if made:
        assert out["ok"] and world.gcal.count("PATCH") == 1, out
        return
    assert out["code"] == "outside_rules" and "more than when it was proposed" in out["error"]
    assert world.gcal.count("PATCH") == 0
    _ingested(world, "2026-12-07", **_monday_9())
    world.step()
    assert _sent(world) == []
