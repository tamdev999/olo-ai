"""A Calendar move through the executor (ACTION_BOUNDARY §10): proposed by the business agent,
approved by an operator who holds ``calendar.move``, made once by the Calendar writer.

The ledger is real: the appointment comes from the Calendar path (GcalAdapter against the fake
Google API) and the customer's request from the Gmail commitment stage, into one olo.db (as in
``test_live_reschedule_extraction``).  The executor runs in-process over ``handle``, as the
sockets deliver requests, with its Calendar writer against the strict fake of the two calls
(``tests/olo/fake_calendar.py``).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from olo.executor import config, operator, protocol, server, store
from olo.executor.calendar_move import SCOPE
from olo.ledger import get_current_state
from tests.olo.fake_calendar import FakeCalendarServer
from tests.olo.test_calendar_commitments import ALICE, OWNER, calendar, event
from tests.olo.test_s5_pipeline import SOURCE
from tests.olo.test_live_reschedule_extraction import (
    APPOINTMENT,
    Business,
    request,
)

pytestmark = pytest.mark.platforms("linux")

AGENT, OPERATOR = 1000, 2000
PASS = "correct-horse-battery"
BIZ = "acme"
ZONE = "America/New_York"
FROM = ("2026-12-15T15:00:00-05:00", "2026-12-15T16:00:00-05:00")
TO = {"start": "2026-12-17T15:00:00-05:00", "end": "2026-12-17T16:00:00-05:00"}
#: The customer's request, as Gmail names a message.
GMAIL_ID = "18c0ffee0000a001"
#: The request, giving the new date but no time.
ASKED = (
    "I have an appointment with you on Tuesday, December 15, 2026. Could we move it to "
    "Thursday, December 17, 2026?"
)


class MoveWorld:
    """One business whose customer asked to move the appointment from Dec 15 to Dec 17."""

    def __init__(
        self, cal, gcal, tmp: Path, *, writer: bool = True, asked: str = ASKED,
        extraction: str = "", subject: str = "",
    ) -> None:
        self.cal, self.gcal, self.tmp = cal, gcal, tmp
        self.biz = Business(cal, tmp)
        row = self.biz.receive(
            GMAIL_ID, f"Hi, {asked} Thanks, Joe", extraction or request(asked),
            **({"subject": subject} if subject else {}),
        )
        assert row["commitment_outcome"] == "applied"
        self.commitment = self.biz.appointment
        conn = sqlite3.connect(cal.db, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO olo_bindings VALUES ('business_id', ?, '2026-12-01T00:00:00Z')",
            (BIZ,),
        )
        key = get_current_state(conn, self.commitment)["business_key"]
        conn.close()
        self.calendar_id = key.removeprefix("gcal:").rpartition(":")[0]
        gcal.put(self.calendar_id, APPOINTMENT, *FROM, time_zone=ZONE)
        self.cfg_path = tmp / "executor.json"
        self.configure(writer=writer)
        store.enroll(
            self.ex.db,
            BIZ,
            "ops",
            PASS,
            uid=OPERATOR,
            reach=frozenset({"calendar.move"}),
        )

    def configure(self, *, writer: bool = True, test_executor: bool = False) -> None:
        (self.tmp / "state" / "outbox").mkdir(parents=True, exist_ok=True)
        cfg = {
            "business_id": BIZ,
            "allowed_uids": [AGENT],
            "operator_uids": [OPERATOR],
            "socket": str(self.tmp / "run" / "b.sock"),
            "operator_socket": str(self.tmp / "op" / "o.sock"),
            "ledger": str(self.cal.db),
            "store": str(self.tmp / "state" / "exec.db"),
            "outbox": str(self.tmp / "state" / "outbox"),
            "approval_ttl_seconds": 600,
            "test_executor": test_executor,
            "gmail": {"account": OWNER, "source": SOURCE},
        }
        if writer:
            cfg.update(
                calendar={
                    "account": OWNER,
                    "calendars": [self.calendar_id],
                    "credential": str(self._credential()),
                },
                test_only_calendar_api=self.gcal.api,
            )
        self.cfg_path.write_text(json.dumps(cfg))
        if getattr(self, "ex", None) is not None:
            self.ex.db.close()
        self.cfg = config.Config.load(self.cfg_path)
        self.ex = server.Executor(self.cfg)

    def _credential(self) -> Path:
        home = self.tmp / "credentials"
        home.mkdir(mode=0o700, exist_ok=True)
        path = home / "calendar_events.json"
        expires = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        path.write_text(
            json.dumps(
                {
                    "account": OWNER,
                    "scopes": [SCOPE],
                    "access_token": self.gcal.token(),
                    "expires_at": expires,
                }
            )
        )
        path.chmod(0o600)
        return path

    # ── requests over handle(), as the sockets deliver them ─────────────────
    def call(self, payload: dict, uid: int = OPERATOR) -> dict:
        role = server.BUSINESS if uid == AGENT else server.OPERATOR
        return self.ex.handle(
            json.dumps({"business_id": BIZ, **payload}).encode(), uid, role
        )

    def propose(self, start_time: str = "15:00") -> dict:
        return self.call(
            {
                "op": "propose_move",
                "commitment_id": self.commitment,
                "start_time": start_time,
            },
            AGENT,
        )

    def approve(self, p: dict, who: str = "ops") -> dict:
        return self.call(
            {
                "op": "approve",
                "request_id": p["request_id"],
                "action_hash": p["action_hash"],
                "operator": who,
                "passphrase": PASS,
            }
        )

    def execute(self, rid: str) -> dict:
        return self.call({"op": "execute", "request_id": rid})

    def at(self) -> tuple[str, str]:
        return self.gcal.at(self.calendar_id, APPOINTMENT)


@pytest.fixture()
def world(tmp_path):
    with calendar(tmp_path) as cal, FakeCalendarServer(OWNER) as gcal:
        yield MoveWorld(cal, gcal, tmp_path)
        assert gcal.foreign == []  # nothing but the writer's two calls, ever


def _instants(slot) -> tuple[datetime, ...]:
    return tuple(datetime.fromisoformat(v) for v in slot)


# ── the move ─────────────────────────────────────────────────────────────────


def test_an_approved_move_is_made_once_and_emails_no_one(world) -> None:
    p = world.propose()
    assert p["ok"], p
    action = p["action"]
    assert action["operation"] == protocol.MOVE_OPERATION
    assert action["from"] == {"start": FROM[0], "end": FROM[1]} and action["to"] == TO
    assert action["time_zone"] == ZONE and action["event_id"] == APPOINTMENT
    # Proposing reads the ledger, and Calendar only to show the slot's availability (F2).
    assert [(m, path.rsplit("/", 1)[-1]) for m, path, _ in world.gcal.calls] == [
        ("GET", "events")
    ]
    assert world.approve(p)["ok"]
    done = world.execute(p["request_id"])
    assert done["ok"] and done["draft_id"] == f"gcal:{world.calendar_id}:{APPOINTMENT}"
    assert _instants(world.at()) == _instants((TO["start"], TO["end"]))
    assert world.gcal.count("PATCH") == 1
    assert {q for m, _, q in world.gcal.calls if m == "PATCH"} == {"sendUpdates=none"}
    again = world.execute(p["request_id"])
    assert again["duplicate"] and world.gcal.count("PATCH") == 1


def test_a_lost_answer_is_settled_by_reading_the_event_and_never_moves_twice(
    world,
) -> None:
    p = world.propose()
    assert world.approve(p)["ok"]
    world.gcal.fail("PATCH", "drop", applied=True)
    done = world.execute(p["request_id"])
    assert done["ok"] and done["recovered"], done
    assert world.gcal.count("PATCH") == 1 and len(world.gcal.patches) == 1


def test_an_event_moved_in_calendar_after_approval_is_never_moved(world) -> None:
    p = world.propose()
    assert world.approve(p)["ok"]
    world.gcal.move(
        world.calendar_id,
        APPOINTMENT,
        "2026-12-16T09:00:00-05:00",
        "2026-12-16T10:00:00-05:00",
    )
    refused = world.execute(p["request_id"])
    assert not refused["ok"] and world.gcal.count("PATCH") == 0, refused
    assert world.at()[0] == "2026-12-16T09:00:00-05:00"


def test_an_event_moved_and_ingested_after_approval_is_stale_before_any_call(
    world,
) -> None:
    """The business moved the event in Calendar itself, and the ledger has it: the approval
    was for another state of the ledger, and Calendar is not even read."""
    p = world.propose()
    assert world.approve(p)["ok"]
    world.cal.put(
        event(
            APPOINTMENT,
            "2026-12-16",
            updated="2026-12-05T02:00:00.000Z",
            guests=((ALICE, "needsAction"),),
            summary="Joe Apt",
        )
    )
    world.cal.run()
    proposed = list(world.gcal.calls)            # the proposal's availability read (F2)
    stale = world.execute(p["request_id"])
    assert stale.get("code") == "stale", stale
    assert world.gcal.calls == proposed


# ── who may approve it ───────────────────────────────────────────────────────


def test_a_move_needs_an_operator_who_holds_calendar_move(world) -> None:
    store.enroll(
        world.ex.db, BIZ, "drafts", PASS, uid=OPERATOR, reach=frozenset({"gmail.draft"})
    )
    p = world.propose()
    refused = world.approve(p, "drafts")
    assert not refused["ok"] and "calendar.move" in refused["error"], refused
    assert store.get(world.ex.db, p["request_id"])["state"] == "proposed"


def test_a_delegated_operator_moves_nothing_outside_a_test_executor(world) -> None:
    store.enroll(
        world.ex.db,
        BIZ,
        "dev",
        PASS,
        uid=OPERATOR,
        reach=frozenset({"calendar.move"}),
        delegated=True,
    )
    p = world.propose()
    refused = world.approve(p, "dev")
    assert not refused["ok"] and "test executor" in refused["error"], refused
    world.configure(test_executor=True)
    p = world.propose()
    assert world.approve(p, "dev")["ok"]
    assert world.execute(p["request_id"])["ok"]


# ── what is proposed, and beside what ────────────────────────────────────────


def test_the_time_the_customers_email_gives_is_the_moves_without_naming_it(
    tmp_path,
) -> None:
    asked = (
        "I have an appointment with you on Tuesday, December 15, 2026 at 3:00 PM. Could "
        "we move it to Thursday, December 17, 2026 at 4:30 PM instead?"
    )
    with calendar(tmp_path) as cal, FakeCalendarServer(OWNER) as gcal:
        world = MoveWorld(cal, gcal, tmp_path, asked=asked)
        p = world.propose(start_time="")
        assert p["action"]["to"] == {
            "start": "2026-12-17T16:30:00-05:00",
            "end": "2026-12-17T17:30:00-05:00",
        }
        refused = world.propose(start_time="15:00")
        assert refused["code"] == "ledger_refused"
        assert "asked for 16:30 in their email" in refused["error"]


def test_a_move_is_built_from_the_ledger_and_keeps_the_time_an_email_leaves_out(
    world,
) -> None:
    refused = world.propose(start_time="09:30")
    assert refused["code"] == "ledger_refused" and "keeps its time" in refused["error"]
    assert (
        world.call(
            {
                "op": "propose_move",
                "commitment_id": world.commitment,
                "start_time": "3pm",
            },
            AGENT,
        )["code"]
        == "bad_request"
    )


def test_a_move_and_a_reply_for_the_same_request_are_separate_proposals(world) -> None:
    move = world.propose()
    reply = world.call(
        {
            "op": "propose",
            "commitment_id": world.commitment,
            "subject": "Re: Reschedule my December 15 appointment",
            "body": "The 17th at 3pm works; see you then.",
        },
        AGENT,
    )
    assert move["ok"] and reply["ok"], reply
    assert reply["superseded"] == [] and reply["earlier_drafts"] == []
    assert world.approve(move)["ok"]
    # The approved move blocks a second move, never the reply.
    assert world.propose()["code"] == "approval_pending"
    again = world.call(
        {
            "op": "propose",
            "commitment_id": world.commitment,
            "subject": "Re: Reschedule my December 15 appointment",
            "body": "Confirmed: the 17th at 3pm.",
        },
        AGENT,
    )
    assert again["ok"] and again["superseded"] == [reply["request_id"]], again


# ── the reply confirming the move ────────────────────────────────────────────

SUBJECT = "Re: Reschedule my December 15 appointment"


def _reply(world: MoveWorld, body: str) -> dict:
    return world.call(
        {
            "op": "propose",
            "commitment_id": world.commitment,
            "subject": SUBJECT,
            "body": body,
        },
        AGENT,
    )


def _made(world: MoveWorld, p: dict, who: str) -> None:
    assert world.approve(p, who)["ok"]
    assert world.execute(p["request_id"])["ok"]


def _ingested(world: MoveWorld, day: str = "2026-12-17", **slot) -> None:
    """Calendar ingestion records the event where the business put it."""
    world.cal.put(
        event(
            APPOINTMENT,
            day,
            updated="2026-12-06T01:26:22.681Z",
            guests=((ALICE, "needsAction"),),
            summary="Joe Apt",
            **slot,
        )
    )
    world.cal.run()


def test_a_request_is_acknowledged_while_pending_and_confirmed_once_the_ledger_has_the_move(
    world, capsys
) -> None:
    store.enroll(
        world.ex.db, BIZ, "mail", PASS, uid=OPERATOR, reach=frozenset({"gmail.draft"})
    )
    ack = _reply(world, "We have your request; nothing is confirmed yet.")
    assert ack["ok"], ack
    _made(world, ack, "mail")
    # The request's one acknowledgement is made: nothing more for the same ledger state.
    assert _reply(world, "Confirmed: the 17th.")["code"] == "draft_exists"
    move = world.propose()
    _made(world, move, "ops")
    # Calendar has moved, but the ledger has not recorded it: still the same ledger state.
    assert _reply(world, "Confirmed: the 17th.")["code"] == "draft_exists"
    _ingested(world)
    confirm = _reply(world, "Confirmed: Thursday the 17th at 3pm.")
    assert confirm["ok"], confirm
    assert (
        confirm["action"]["reply"] == ack["action"]["reply"]
    )  # the request's own thread
    assert confirm["action"]["recipient"] == ack["action"]["recipient"]
    assert [d["request_id"] for d in confirm["earlier_drafts"]] == [ack["request_id"]]
    operator.show(world.call({"op": "status", "request_id": confirm["request_id"]}))
    assert (
        "Reschedule  DONE: the customer asked for 2026-12-17" in capsys.readouterr().out
    )
    _made(world, confirm, "mail")
    assert _reply(world, "Confirmed again.")["code"] == "draft_exists"


@pytest.mark.parametrize(
    "asked, day, slot, why",
    [
        (ASKED, "2026-12-16", {}, "not the 2026-12-17 the customer asked for"),
        (
            "I have an appointment with you on Tuesday, December 15, 2026 at 3:00 PM. Could "
            "we move it to Thursday, December 17, 2026 at 4:30 PM instead?",
            "2026-12-17",
            {},
            "not the 16:30 the customer asked for",
        ),
        (
            ASKED,
            "2026-12-17",
            {
                "start": {"dateTime": "2026-12-17T09:00:00-05:00", "timeZone": ZONE},
                "end": {"dateTime": "2026-12-17T10:00:00-05:00", "timeZone": ZONE},
            },
            None,  # the email gave the date alone: the time is the business's to choose
        ),
    ],
)
def test_a_confirmation_needs_the_ledger_to_hold_the_slot_the_customer_asked_for(
    tmp_path, asked, day, slot, why
) -> None:
    with calendar(tmp_path) as cal, FakeCalendarServer(OWNER) as gcal:
        world = MoveWorld(cal, gcal, tmp_path, asked=asked)
        _ingested(world, day, **slot)
        confirm = _reply(world, "Confirmed.")
        if why is None:
            assert confirm["ok"], confirm
        else:
            assert confirm["code"] == "ledger_refused" and why in confirm["error"], (
                confirm
            )


def test_an_executor_without_the_calendar_writer_refuses_moves(world) -> None:
    world.configure(writer=False)
    refused = world.propose()
    assert refused["code"] == "cannot_write", refused
    assert world.call({"op": "pending"}, AGENT)["operations"] == [protocol.OPERATION]


def test_the_executor_says_it_makes_moves(world) -> None:
    pending = world.call({"op": "pending"}, AGENT)
    assert pending["operations"] == sorted(
        [protocol.OPERATION, protocol.MOVE_OPERATION]
    )


# ── what the operator sees ───────────────────────────────────────────────────


def test_the_operator_sees_the_move_in_the_events_time_zone(world, capsys) -> None:
    p = world.propose()
    rv = world.call({"op": "status", "request_id": p["request_id"]})
    operator.show(rv)
    out = capsys.readouterr().out
    assert out.startswith(operator.MOVE_BANNER)
    assert "Google emails no one" in out
    assert "From        Tue 2026-12-15 15:00 (UTC-0500) to Tue 2026-12-15 16:00" in out
    assert "To          Thu 2026-12-17 15:00 (UTC-0500) to Thu 2026-12-17 16:00" in out
    assert f"Action hash {p['action_hash']}" in out
    assert "To          " + ALICE not in out


# ── the configuration ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "change, why",
    [
        ({"calendar": {"account": OWNER, "credential": "relative.json"}}, "absolute"),
        ({"calendar": {"account": OWNER, "credential": "/c.json", "api": "x"}}, "only"),
        ({"calendar": {"account": "nobody", "credential": "/c.json"}}, "malformed"),
        (
            {"calendar": {"account": OWNER, "credential": "/c.json", "calendars": []}},
            "list",
        ),
        (
            {
                "calendar": {"account": OWNER, "credential": "/c.json"},
                "test_only_calendar_api": "https://example.com",
            },
            "127.0.0.1",
        ),
        ({"test_only_calendar_api": "http://127.0.0.1:1"}, "only for the calendar"),
    ],
)
def test_a_calendar_writer_is_configured_exactly_or_not_at_all(
    world, change, why
) -> None:
    raw = {
        k: v
        for k, v in json.loads(world.cfg_path.read_text()).items()
        if k not in ("calendar", "test_only_calendar_api")
    }
    world.cfg_path.write_text(json.dumps({**raw, **change}))
    with pytest.raises(ValueError, match=why):
        config.Config.load(world.cfg_path)


def test_the_calendar_credential_is_held_to_the_executors_rules(world) -> None:
    for d in ("run", "op"):
        (world.tmp / d).mkdir(mode=0o700)
    credential = world.cfg.calendar.credential
    credential.chmod(0o644)
    assert any(
        "calendar credential" in p and "closed to group and others" in p
        for p in config.self_check(world.cfg)
    )
    credential.unlink()
    assert any(
        "needs its calendar credential" in p for p in config.self_check(world.cfg)
    )
