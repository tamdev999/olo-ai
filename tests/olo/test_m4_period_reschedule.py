"""A customer who asks for a period, not a date (M4 Resolution Hardening, phases B-F).

The live request: "Hey, can I reschedule my appointment? Any day any time next week is good."
It names no appointment and no date.  The verified customer's only upcoming appointment is
the one they mean (phase B); the trigger sends the request to the agent (C); the executor
chooses the earliest slot the business's scheduling rules allow, free in Calendar now (D),
and records the move with its confirming reply for one approval, the reply confirming exactly
that slot (E); the move is checked against Calendar again before it is made, and the reply is
sent once, only after the ledger shows the move inside the period asked for (F).

The ledger, executor, Calendar writer and sender are real, against the fakes of
``test_reschedule_executor``; the executor's clock is fixed at the evening the email was sent.
Nothing reaches Google.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

import pytest

from olo.adapters.gmail_full import build_email_content_signal
from olo.executor import config, protocol, store
from tests.olo.fake_calendar import FakeCalendarServer
from tests.olo.fake_gmail import FakeGmailServer
from tests.olo.test_agent_trigger import Rig, _looked, _stream
from tests.olo.test_calendar_commitments import ALICE, OWNER, calendar
from tests.olo.test_calendar_move_executor import (
    AGENT,
    GMAIL_ID,
    SUBJECT,
    ZONE,
    _ingested,
    _reply,
)
from tests.olo.test_live_reschedule_extraction import key, request
from tests.olo.test_reschedule_executor import RescheduleWorld, _sent
from tests.olo.test_s5_pipeline import SOURCE, _raw

pytestmark = pytest.mark.platforms("linux")

#: The live request, word for word: no appointment, no date.
LIVE = "Hey, can I reschedule my appointment? Any day any time next week is good."
RULES = {
    "time_zone": ZONE,
    "hours": {d: [["09:00", "17:00"]] for d in ("mon", "tue", "wed", "thu", "fri")},
    "min_notice_minutes": 1440,
    "buffer_before_minutes": 15,
    "buffer_after_minutes": 15,
    "slot_step_minutes": 30,
}
#: Friday, December 4, 2026, 8 PM in New York: the evening the customer wrote.
NOW = datetime(2026, 12, 5, 1, 0, tzinfo=UTC)
#: The earliest slot next week: Monday, December 7, 9:00-10:00 AM in New York.
MONDAY_9 = {"start": "2026-12-07T09:00:00-05:00", "end": "2026-12-07T10:00:00-05:00"}
CONFIRM = "Confirmed: your appointment is now Monday, December 7, 2026, 9:00-10:00 AM."


def _world(cal, gcal, gmail, tmp, *, asked: str = LIVE, rules=RULES) -> RescheduleWorld:
    world = RescheduleWorld(cal, gcal, gmail, tmp, asked=asked,
                            extraction=request(asked, proposed=None, prior=None))
    if rules is not None:
        _configure(world, rules)
    return world


def _configure(world: RescheduleWorld, rules) -> None:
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
    """Make a world (``_world``'s options) with the executor's clock at ``NOW``."""
    monkeypatch.setattr(store, "now_utc", lambda: NOW)
    srv = FakeGmailServer(OWNER)
    with calendar(tmp_path) as cal, FakeCalendarServer(OWNER) as gcal, srv as gmail:
        gmail.api, gmail.allow_send = srv.api, True
        yield lambda **kw: _world(cal, gcal, gmail, tmp_path, **kw)
        assert gcal.foreign == [] and gmail.foreign_creates == []


def _slot(world) -> dict:
    return world.call({"op": "reschedule_slot", "commitment_id": world.commitment}, AGENT)


def _propose(world, body: str = CONFIRM, start_time: str = "") -> dict:
    p = world.call({"op": "propose_reschedule", "commitment_id": world.commitment,
                    "start_time": start_time, "subject": SUBJECT, "body": body}, AGENT)
    if p["ok"]:  # the customer's email is in the mailbox, in its thread
        reply = p["confirmation"]["action"]["reply"]
        world.gmail.add_thread(reply["thread_id"], SUBJECT, reply["in_reply_to"])
    return p


def _busy(world, event_id: str, start: str, end: str) -> None:
    """Another event on the business's calendar, New York time."""
    world.gcal.put(world.calendar_id, event_id, f"2026-12-{start}-05:00",
                   f"2026-12-{end}-05:00", time_zone=ZONE)


def _open(world) -> list[dict]:
    return world.call({"op": "pending"}, AGENT)["requests"]


def _monday_9(day: str = "2026-12-07", hour: int = 9) -> dict:
    return {
        "start": {"dateTime": f"{day}T{hour:02d}:00:00-05:00", "timeZone": ZONE},
        "end": {"dateTime": f"{day}T{hour + 1:02d}:00:00-05:00", "timeZone": ZONE},
    }


# ── B, C: the request reaches the agent ──────────────────────────────────────


def test_the_live_request_is_recorded_on_the_only_appointment_and_reaches_the_agent(
    worlds, tmp_path
) -> None:
    world = worlds()
    rig = Rig(world, tmp_path / "agent_trigger.db")
    rig.agent = lambda r, item: _stream(_looked(item))
    report = rig.run()
    key = f"request:{world.commitment}:gmail:{GMAIL_ID}"
    assert report.outcomes == {key: "no_proposal"}, rig.row(key)
    assert len(rig.prompts) == 1 and world.commitment in rig.prompts[0]


@pytest.mark.parametrize(
    "asked, why",
    [
        ("Can I reschedule my appointment? Early next week would be best.", "narrows"),
        ("Can I reschedule my appointment? Next week, ideally Wednesday.", "weekday"),
        ("Can I reschedule my appointment? Next week after 3pm please.", "bounds"),
    ],
)
def test_a_period_olo_cannot_schedule_goes_to_a_person_with_why(
    worlds, tmp_path, asked, why
) -> None:
    world = worlds(asked=asked)
    rig = Rig(world, tmp_path / "agent_trigger.db")
    report = rig.run()
    key = f"request:{world.commitment}:gmail:{GMAIL_ID}"
    assert report.outcomes == {key: "review"} and rig.prompts == []
    reason = rig.row(key)["reason"]
    assert reason.startswith("the customer asked for a change in a period Olo cannot schedule")
    assert why in reason


def test_a_request_from_an_ambiguous_sender_records_nothing(worlds) -> None:
    world = worlds()
    before = world.biz.versions()
    msg = "18c0ffee0000a0aa"
    body = "Hi, can we move it to next week instead? Any day works. Joe and Bob"
    world.biz.mail.model.routes[key(body)] = request(body, proposed=None, prior=None)
    raw = _raw(msg, sent=False, body=body, day=5, to=OWNER, subject="Next week",
               frm=f"Joe <{ALICE}>, Bob <bob@other.example>", thread=msg)
    world.biz.mail.run(build_email_content_signal(SOURCE, raw, "1"), projection=False)
    conn = sqlite3.connect(world.cal.db)
    try:
        status = conn.execute("SELECT identity_status FROM signal_resolution"
                              " WHERE signal_id LIKE ?", (f"%{msg}%",)).fetchall()
    finally:
        conn.close()
    assert status and {s for (s,) in status} == {"ambiguous"}, status
    assert world.biz.versions() == before


# ── D: the slot Olo chooses ──────────────────────────────────────────────────


def test_olo_chooses_the_earliest_slot_and_says_why_proposing_nothing(worlds) -> None:
    world = worlds()
    found = _slot(world)
    assert found["ok"], found
    assert found["slot"] == MONDAY_9
    assert (found["first_day"], found["last_day"]) == ("2026-12-07", "2026-12-13")
    assert found["period"]["window"] == "next_week"
    assert "earliest free 60-minute slot" in found["why"]
    assert found["rules"]["hours"]["mon"] == [["09:00", "17:00"]]
    assert _open(world) == []  # read-only
    assert [m for m, _, _ in world.gcal.calls] == ["GET"]


@pytest.mark.parametrize(
    "busy, start",
    [
        # 9:30-10:30 is taken: 11:00 is the first start clear of it by the buffers.
        ([("other", "07T09:30:00", "07T10:30:00")], "2026-12-07T11:00:00-05:00"),
        # Monday is full: Tuesday morning.
        ([("allday", "07T00:00:00", "08T00:00:00")], "2026-12-08T09:00:00-05:00"),
    ],
)
def test_a_calendar_conflict_moves_the_slot_later(worlds, busy, start) -> None:
    world = worlds()
    for event_id, begins, ends in busy:
        _busy(world, event_id, begins, ends)
    assert _slot(world)["slot"]["start"] == start


def test_with_no_free_slot_olo_proposes_no_move(worlds) -> None:
    world = worlds()
    _busy(world, "week", "07T00:00:00", "14T00:00:00")
    found = _slot(world)
    assert found["ok"] and found["slot"] is None
    assert found["why"].startswith("no free 60-minute slot from Monday, December 7")
    refused = _propose(world)
    assert refused["code"] == "ledger_refused" and "other days" in refused["error"]
    assert _open(world) == []


def test_without_scheduling_rules_olo_chooses_no_slot(worlds) -> None:
    world = worlds(rules=None)
    for refused in (_slot(world), _propose(world)):
        assert refused["code"] == "no_scheduling_rules", refused
    assert _open(world) == [] and world.gcal.calls == []


# ── E: one approval for exactly that slot ────────────────────────────────────


def test_the_agent_names_no_start_time_for_a_period(worlds) -> None:
    world = worlds()
    refused = _propose(world, start_time="09:00")
    assert refused["code"] == "ledger_refused" and "name no start time" in refused["error"]
    assert _open(world) == []


@pytest.mark.parametrize(
    "body",
    [
        "Confirmed: your appointment is now Monday, December 7, 2026 at 10:00 AM.",
        "Confirmed: your appointment is now Tuesday, December 8, 2026, 9:00-10:00 AM.",
        "Confirmed for next week! We will send you a calendar invitation.",
    ],
)
def test_a_reply_that_does_not_confirm_the_chosen_slot_is_refused(worlds, body) -> None:
    world = worlds()
    refused = _propose(world, body)
    assert refused["code"] == "ledger_refused", refused
    assert _open(world) == [] and world.gcal.count("PATCH") == 0


def test_one_approval_moves_the_event_to_the_chosen_slot_and_confirms_it_once(
    worlds,
) -> None:
    world = worlds()
    p = _propose(world)
    assert p["ok"], p
    move, reply = p["move"]["action"], p["confirmation"]["action"]
    assert move["to"] == MONDAY_9
    assert move["clear"] == {"start": "2026-12-07T08:45:00-05:00",
                             "end": "2026-12-07T10:15:00-05:00"}
    assert (reply["slot"], reply["asked"]) == (MONDAY_9, "2026-12-07")
    assert p["availability"] == "free"
    assert world.approve_both(p)["ok"]
    assert world.execute(p["request_id"])["ok"]
    assert world.gcal.count("PATCH") == 1
    assert {q for m, _, q in world.gcal.calls if m == "PATCH"} == {"sendUpdates=none"}
    assert world.step() is None and _sent(world) == []  # the ledger has not seen it yet
    _ingested(world, "2026-12-07", **_monday_9())
    sent = world.step()
    assert sent["ok"] and sent["operation"] == protocol.SEND_OPERATION, sent
    assert len(_sent(world)) == 1
    # Exactly once: no second send, no second reply for the same request.
    assert world.step() is None and len(_sent(world)) == 1
    again = world.execute(p["confirmation"]["request_id"])
    assert again.get("duplicate") and len(_sent(world)) == 1
    assert not _reply(world, CONFIRM)["ok"]


def test_a_conflict_in_the_buffer_before_the_move_is_made_stops_it(worlds) -> None:
    world = worlds()
    p = _propose(world)
    assert p["ok"], p
    assert world.approve_both(p)["ok"]
    _busy(world, "late", "07T10:05:00", "07T10:30:00")  # inside the 15 minutes after
    made = world.execute(p["request_id"])
    assert not made["ok"] and world.gcal.count("PATCH") == 0, made
    _ingested(world, "2026-12-07", **_monday_9())
    world.step()
    assert _sent(world) == []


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
    p = _propose(world)
    assert p["ok"], p
    _configure(world, rules)
    monkeypatch.setattr(store, "now_utc", lambda: at)
    assert world.approve_both(p)["ok"]
    made = world.execute(p["request_id"])
    assert made["code"] == "outside_rules" and why in made["error"], made
    assert world.gcal.count("PATCH") == 0
    _ingested(world, "2026-12-07", **_monday_9())
    world.step()
    assert _sent(world) == []


# ── F: a reply to a request naming a period ──────────────────────────────────


def test_the_request_can_be_acknowledged_while_pending(worlds) -> None:
    world = worlds()
    ack = _reply(world, "Thanks, we have your request and will confirm a time shortly.")
    assert ack["ok"], ack


@pytest.mark.parametrize(
    "day, hour, why",
    [
        ("2026-12-08", 14, None),
        ("2026-12-17", 15, "outside the period the customer asked for"),
    ],
)
def test_a_change_the_business_made_is_confirmed_only_inside_the_period(
    worlds, day, hour, why
) -> None:
    world = worlds()
    _ingested(world, day, **_monday_9(day, hour))
    weekday = datetime.fromisoformat(day).strftime("%A, %B %-d, %Y")
    confirm = _reply(world, f"Confirmed: your appointment is now {weekday}.")
    if why is None:
        assert confirm["ok"], confirm
    else:
        assert confirm["code"] == "ledger_refused" and why in confirm["error"], confirm
