"""A reschedule approved once (ACTION_BOUNDARY §11): the Calendar move and the reply confirming it,
proposed together by the business agent, approved in one decision, the move made by the
Calendar writer and the reply sent by the executor itself only once the ledger shows the move.

The ledger is real (``test_calendar_move_executor.MoveWorld``: the appointment from the Calendar
path, the customer's request from the Gmail commitment stage), the Calendar writer runs against
``tests/olo/fake_calendar.py`` and the sender against ``tests/olo/fake_gmail.py`` with sending
allowed.  Nothing reaches Google.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from olo.executor import config, operator, protocol, reschedule, store
from olo.executor.gmail_drafts import mismatch
from tests.olo.fake_calendar import FakeCalendarServer
from tests.olo.fake_gmail import COMPOSE, FakeGmailServer
from tests.olo.test_calendar_commitments import OWNER, calendar
from tests.olo.test_calendar_move_executor import (
    AGENT,
    BIZ,
    PASS,
    SUBJECT,
    TO,
    MoveWorld,
    _ingested,
    _reply,
)

pytestmark = pytest.mark.platforms("linux")

BODY = "Confirmed: your appointment is now Thursday, December 17, 2026, 3:00-4:00 PM."


class RescheduleWorld(MoveWorld):
    """``MoveWorld`` whose executor also writes to Gmail and sends confirming replies."""

    def __init__(self, cal, gcal, gmail, tmp) -> None:
        self.gmail = gmail
        super().__init__(cal, gcal, tmp)
        credential = tmp / "credentials" / "gmail_compose.json"
        expires = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        credential.write_text(
            json.dumps(
                {
                    "account": OWNER,
                    "scopes": [COMPOSE],
                    "access_token": gmail.token(),
                    "expires_at": expires,
                }
            )
        )
        credential.chmod(0o600)
        self.sending(credential)
        store.enroll(
            self.ex.db,
            BIZ,
            "boss",
            PASS,
            uid=2000,
            reach=frozenset({"calendar.move", "gmail.send"}),
        )

    def sending(self, credential, *, on: bool = True) -> None:
        cfg = json.loads(self.cfg_path.read_text())
        cfg.update(
            draft_writer="gmail",
            credential=str(credential),
            test_only_gmail_api=self.gmail.api,
            send_confirmations=on,
        )
        self.cfg_path.write_text(json.dumps(cfg))
        self.ex.db.close()
        self.cfg = config.Config.load(self.cfg_path)
        self.ex = type(self.ex)(self.cfg)

    def reschedule(self, body: str = BODY) -> dict:
        p = self.call(
            {
                "op": "propose_reschedule",
                "commitment_id": self.commitment,
                "start_time": "15:00",
                "subject": SUBJECT,
                "body": body,
            },
            AGENT,
        )
        if p["ok"]:  # the customer's email is in the mailbox, in its thread
            reply = p["confirmation"]["action"]["reply"]
            self.gmail.add_thread(reply["thread_id"], SUBJECT, reply["in_reply_to"])
        return p

    def approve_both(self, p: dict, who: str = "boss") -> dict:
        return self.approve(
            {"request_id": p["request_id"], "action_hash": p["approval_hash"]}, who
        )

    def step(self) -> dict | None:
        """The executor's own step, its provider I/O run inline."""
        out = self.ex.advance()
        if out is None or isinstance(out, dict):
            return out
        return self.ex.complete(out, out.run())


@pytest.fixture()
def world(tmp_path):
    srv = FakeGmailServer(OWNER)
    with calendar(tmp_path) as cal, FakeCalendarServer(OWNER) as gcal, srv as gmail:
        gmail.api, gmail.allow_send = srv.api, True
        yield RescheduleWorld(cal, gcal, gmail, tmp_path)
        assert gcal.foreign == [] and gmail.foreign_creates == []
        # Nothing but the sender's calls, and never a draft.
        for method, path in gmail.calls:
            rest = path.removeprefix("/gmail/v1/users/me/")
            assert (method, rest) in {
                ("GET", "profile"),
                ("POST", "messages/send"),
            } or (method == "GET" and rest.split("/")[0] in ("messages", "threads")), (
                method,
                path,
            )


def _sent(world: RescheduleWorld) -> list:
    return list(world.gmail.sent.values())


def test_one_approval_moves_the_event_then_sends_the_reply_once_the_ledger_shows_it(
    world, capsys
) -> None:
    p = world.reschedule()
    assert p["ok"], p
    move, reply = p["move"], p["confirmation"]
    assert move["action"]["confirmation"] == reply["request_id"]
    assert reply["action"]["after"] == p["request_id"]
    assert reply["action"]["operation"] == protocol.SEND_OPERATION
    assert reply["action"]["slot"] == TO and reply["action"]["asked"] == "2026-12-17"
    assert reply["action"]["reply"]["mode"] == "thread"
    # Neither half is approved alone.
    alone = world.approve({"request_id": reply["request_id"], **reply}, "boss")
    assert alone["code"] == "approve_with_move"
    assert world.approve(p | {"action_hash": move["action_hash"]}, "boss")["code"] == (
        "different_action"
    )
    operator.show(world.call({"op": "status", "request_id": p["request_id"]}))
    shown = capsys.readouterr().out
    assert shown.startswith(operator.RESCHEDULE_BANNER)
    assert BODY in shown and p["approval_hash"] in shown
    approved = world.approve_both(p)
    assert approved["ok"] and approved["confirmation"] == reply["request_id"]
    # The move first; Calendar ingestion has not recorded it yet, so nothing is sent.
    assert world.execute(p["request_id"])["ok"]
    assert world.step() is None and _sent(world) == []
    waiting = world.execute(reply["request_id"])
    assert waiting["code"] == "waiting" and _sent(world) == []
    _ingested(world)
    sent = world.step()
    assert sent["ok"] and sent["operation"] == protocol.SEND_OPERATION, sent
    [message] = _sent(world)
    assert message.thread_id == reply["action"]["reply"]["thread_id"]
    assert mismatch(message.raw, reply["action"], OWNER) == ""
    assert world.gmail.drafts == {}
    # Once only: nothing more to do, and a repeated execute writes nothing.
    assert world.step() is None
    assert world.execute(reply["request_id"])["duplicate"]
    assert len(_sent(world)) == 1 and len(world.gmail.sends) == 1
    # The customer is not answered a second time for the same change.
    assert _reply(world, "Confirmed again.")["code"] == "confirmation_exists"


def test_a_move_that_is_not_made_never_sends_the_reply(world) -> None:
    p = world.reschedule()
    assert world.approve_both(p)["ok"]
    rejected = world.call(
        {
            "op": "reject",
            "request_id": p["request_id"],
            "operator": "boss",
            "passphrase": PASS,
            "reason": "the customer phoned",
        }
    )
    assert rejected["ok"]
    _ingested(world)  # even were the ledger to show the change
    refused = world.step()
    assert refused["code"] == "move_not_made", refused
    rid = p["confirmation"]["request_id"]
    assert store.get(world.ex.db, rid)["state"] == "refused"
    assert world.step() is None and _sent(world) == [] and world.gmail.sends == []


def test_a_ledger_showing_another_slot_never_sends_the_reply(world) -> None:
    p = world.reschedule()
    assert world.approve_both(p)["ok"]
    assert world.execute(p["request_id"])["ok"]
    _ingested(
        world, day="2026-12-16"
    )  # someone moved it on again, to a day not asked for
    refused = world.step()
    assert refused["code"] == "stale" and "2026-12-17" in refused["error"], refused
    assert _sent(world) == [] and world.gmail.sends == []


def test_a_send_whose_answer_is_lost_is_looked_for_and_never_repeated(world) -> None:
    p = world.reschedule()
    assert world.approve_both(p)["ok"]
    assert world.execute(p["request_id"])["ok"]
    _ingested(world)
    world.gmail.fail("send", "drop", created=True)
    found = world.step()
    assert found["ok"] and found["recovered"], found
    assert len(_sent(world)) == 1 and len(world.gmail.sends) == 1


def test_a_send_lost_before_gmail_had_it_waits_for_an_operator(world) -> None:
    p = world.reschedule()
    assert world.approve_both(p)["ok"]
    assert world.execute(p["request_id"])["ok"]
    _ingested(world)
    world.gmail.fail("send", "drop")
    unsettled = world.step()
    assert unsettled["code"] == "reconciliation_required", unsettled
    rid = p["confirmation"]["request_id"]
    # Not found is not "not sent": nothing sends it again, on its own or on execute.
    assert world.step() is None
    assert not world.execute(rid)["ok"]
    assert _sent(world) == [] and len(world.gmail.sends) == 1


def test_a_definite_refusal_sends_nothing_and_is_retried_only_by_an_operator(
    world,
) -> None:
    p = world.reschedule()
    assert world.approve_both(p)["ok"]
    assert world.execute(p["request_id"])["ok"]
    _ingested(world)
    world.gmail.fail("send", "status", 429)
    assert world.step()["code"] == "write_failed"
    assert world.step() is None and _sent(world) == []
    retried = world.execute(p["confirmation"]["request_id"])
    assert retried["ok"] and len(_sent(world)) == 1


def test_a_reply_not_sent_within_its_window_never_is(world, monkeypatch) -> None:
    p = world.reschedule()
    assert world.approve_both(p)["ok"]
    assert world.execute(p["request_id"])["ok"]
    _ingested(world)
    later = datetime.now(UTC) + reschedule.CONFIRM_WINDOW + timedelta(minutes=1)
    monkeypatch.setattr(store, "now_utc", lambda: later)
    assert world.step()["code"] == "expired"
    assert _sent(world) == [] and world.gmail.sends == []


def test_one_decision_needs_both_grants(world) -> None:
    p = world.reschedule()
    # "ops" may move events but not send mail: the pair is not approved, and stays open.
    refused = world.approve_both(p, "ops")
    assert refused["code"] == "local_only" and "gmail.send" in refused["error"]
    assert store.get(world.ex.db, p["request_id"])["state"] == "proposed"
    assert world.approve_both(p)["ok"]


def test_an_executor_that_does_not_send_proposes_no_reschedule(world, tmp_path) -> None:
    world.sending(tmp_path / "credentials" / "gmail_compose.json", on=False)
    p = world.reschedule()
    assert p["code"] == "cannot_write" and "send confirming replies" in p["error"]
    cfg = json.loads(world.cfg_path.read_text()) | {"send_confirmations": True}
    world.cfg_path.write_text(json.dumps(cfg))
    assert config.Config.load(world.cfg_path).send_confirmations
    gmail_writer = ("draft_writer", "credential", "test_only_gmail_api")
    for bad in (
        {k: v for k, v in cfg.items() if k not in gmail_writer},  # the local outbox
        {
            k: v
            for k, v in cfg.items()
            if not k.startswith(("calendar", "test_only_cal"))
        },
        cfg | {"gmail": {"account": OWNER}},  # no mailbox source: no thread to reply in
    ):
        world.cfg_path.write_text(json.dumps(bad))
        with pytest.raises(ValueError, match="send_confirmations"):
            config.Config.load(world.cfg_path)
