"""The executor's execution safeguards for a Calendar move, kept from the M4 hardening (closure L3,
period phase F, recheck F2 and F6, review F4) when the proposals that exercised them were cut.

A move approved for a slot is made only if, when it is made: the business's scheduling rules as
they stand still allow the slot (notice counted to the move, rules changed or removed since),
the span it keeps clear still covers the business's buffers, nothing in Calendar now occupies
the slot or its buffers, and the operator may decide outside a test executor.  A move whose
answer was lost is settled by an operator's reconcile even after Calendar ingestion recorded
it first.  Also kept: a Hermes turn is over only when its stream carries the gateway's result
(``olo.agent_trigger.parse_stream``).

The ledger and the Calendar writer are real (``test_calendar_move_executor.MoveWorld``: the
appointment from the Calendar path, the move proposed with the test-only
``fixture_propose_move``), against ``tests/olo/fake_calendar.py``.  Nothing reaches Google.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from olo.agent_trigger import parse_stream
from olo.executor import config, store
from tests.olo.fake_calendar import FakeCalendarServer
from tests.olo.test_calendar_commitments import OWNER, calendar
from tests.olo.test_calendar_move_executor import (
    BIZ,
    PASS,
    TO,
    ZONE,
    MoveWorld,
    _ingested,
)

pytestmark = pytest.mark.platforms("linux")

RULES = {
    "time_zone": ZONE,
    "hours": {d: [["09:00", "17:00"]] for d in ("mon", "tue", "wed", "thu", "fri")},
    "min_notice_minutes": 1440,
    "buffer_before_minutes": 15,
    "buffer_after_minutes": 15,
    "slot_step_minutes": 30,
}
#: Friday, December 4, 2026, 8 PM in New York: when the move is proposed.
NOW = datetime(2026, 12, 5, 1, 0, tzinfo=UTC)
#: Monday, December 7, 9:00-10:00 AM in New York, and the span kept clear around it: the
#: earliest slot ``RULES`` allow after ``NOW``.
MONDAY_9 = {"start": "2026-12-07T09:00:00-05:00", "end": "2026-12-07T10:00:00-05:00"}
CLEAR = {"start": "2026-12-07T08:45:00-05:00", "end": "2026-12-07T10:15:00-05:00"}


def _configure(world: MoveWorld, rules) -> None:
    """The executor restarted with *rules* as its ``scheduling`` (None: no block)."""
    cfg = json.loads(world.cfg_path.read_text())
    cfg.pop("scheduling", None)
    if rules is not None:
        cfg["scheduling"] = rules
    world.cfg_path.write_text(json.dumps(cfg))
    world.ex.db.close()
    world.cfg = config.Config.load(world.cfg_path)
    world.ex = type(world.ex)(world.cfg)


@pytest.fixture()
def worlds(tmp_path, monkeypatch):
    """Make a world with ``RULES`` (or *rules*), the executor's clock at ``NOW``."""
    monkeypatch.setattr(store, "now_utc", lambda: NOW)
    with calendar(tmp_path) as cal, FakeCalendarServer(OWNER) as gcal:

        def make(*, rules=RULES) -> MoveWorld:
            world = MoveWorld(cal, gcal, tmp_path)
            if rules is not None:
                _configure(world, rules)
            return world

        yield make
        assert gcal.foreign == []


@pytest.fixture()
def world(tmp_path):
    with calendar(tmp_path) as cal, FakeCalendarServer(OWNER) as gcal:
        yield MoveWorld(cal, gcal, tmp_path)
        assert gcal.foreign == []


def _busy(world: MoveWorld, event_id: str, start: str, end: str) -> None:
    """Another event on the business's calendar, New York time."""
    world.gcal.put(world.calendar_id, event_id, f"2026-12-{start}-05:00",
                   f"2026-12-{end}-05:00", time_zone=ZONE)


def _proposed(world: MoveWorld) -> dict:
    p = world.propose(MONDAY_9, CLEAR)
    assert p["ok"], p
    return p


# ── the approved span must still cover the business's buffers (closure L3) ───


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
    p = _proposed(world)
    _configure(world, RULES | buffers)
    assert world.approve(p)["ok"]
    out = world.execute(p["request_id"])
    if made:
        assert out["ok"] and world.gcal.count("PATCH") == 1, out
        return
    assert out["code"] == "outside_rules" and "more than when it was proposed" in out["error"]
    assert world.gcal.count("PATCH") == 0


# ── a buffer conflict stops the move; a slot the rules no longer allow is never moved to ─


def test_a_conflict_in_the_buffer_before_the_move_is_made_stops_it(worlds) -> None:
    world = worlds()
    p = _proposed(world)
    assert world.approve(p)["ok"]
    _busy(world, "late", "07T10:05:00", "07T10:30:00")  # inside the 15 minutes after
    made = world.execute(p["request_id"])
    assert not made["ok"] and world.gcal.count("PATCH") == 0, made


@pytest.mark.parametrize(
    "at, rules, why",
    [
        # Approved Monday at 8:30 AM: the 9:00 slot is now inside the day's notice.
        (datetime(2026, 12, 7, 13, 30, tzinfo=UTC), RULES, "within the business's 1440-minute"),
        # The business closed on Mondays meanwhile.
        (NOW, RULES | {"hours": {"tue": [["09:00", "17:00"]]}}, "outside the business's working"),
        (NOW, None, "no scheduling rules now"),
    ],
)
def test_a_slot_the_rules_no_longer_allow_is_never_moved_to(
    worlds, monkeypatch, at, rules, why
) -> None:
    world = worlds()
    p = _proposed(world)
    _configure(world, rules)
    monkeypatch.setattr(store, "now_utc", lambda: at)
    assert world.approve(p)["ok"]
    made = world.execute(p["request_id"])
    assert made["code"] == "outside_rules" and why in made["error"], made
    assert world.gcal.count("PATCH") == 0


# ── a busy slot is refused at execution (recheck F2) ─────────────────────────


def test_a_busy_slot_is_refused_at_execution(world) -> None:
    world.gcal.put(world.calendar_id, "dentist", TO["start"], TO["end"])
    p = world.propose()
    assert p["ok"], p
    assert world.approve(p)["ok"]
    refused = world.execute(p["request_id"])
    assert not refused["ok"] and world.gcal.count("PATCH") == 0, refused


# ── a move reconciled after Calendar ingestion recorded it (recheck F6) ──────


def test_a_move_reconciled_after_calendar_ingestion_recorded_it_is_executed(world) -> None:
    p = world.propose()
    move = p["request_id"]
    assert world.approve(p)["ok"]
    # The PATCH is applied but its answer lost, and so is the lookup that follows.
    world.gcal.fail("PATCH", "drop", applied=True)
    world.gcal.before_patch = lambda: world.gcal.fail("GET", "drop")
    unsettled = world.execute(move)
    assert store.get(world.ex.db, move)["state"] == "reconciliation_required", unsettled
    _ingested(world)                             # Calendar ingestion records the move first
    world.gcal.before_patch = None
    done = world.call({"op": "reconcile", "request_id": move, "operator": "ops",
                       "passphrase": PASS})
    assert done["ok"] and store.get(world.ex.db, move)["state"] == "executed", done
    assert world.gcal.count("PATCH") == 1


# ── a delegated operator decides nothing outside a test executor (review F4) ──


def test_a_delegated_operator_rejects_reconciles_and_closes_nothing_outside_a_test_executor(
        world) -> None:
    store.enroll(world.ex.db, BIZ, "dev", PASS, uid=2000,
                 reach=frozenset({"calendar.move"}), delegated=True)
    move = world.propose()["request_id"]
    who = {"operator": "dev", "passphrase": PASS}
    decisions = [
        {"op": "reject", "request_id": move, "reason": "x"},
        {"op": "close", "request_id": move, "reason": "x"},
        {"op": "reconcile", "request_id": move},
    ]
    for decision in decisions:
        refused = world.call({**decision, **who})
        assert not refused["ok"] and "test executor" in refused["error"], (decision, refused)
    assert store.get(world.ex.db, move)["state"] == "proposed"
    world.configure(test_executor=True)
    assert world.call({**decisions[0], **who})["ok"]


# ── a turn is over only when the gateway says so (recheck F3) ────────────────


def test_a_turn_is_over_only_when_its_stream_carries_the_gateways_result() -> None:
    started = json.dumps({"type": "system", "session_id": "s1"})
    result = json.dumps({"type": "result", "session_id": "s1"})
    assert parse_stream([started, result], 0).ended
    assert not parse_stream([started], 0).ended
