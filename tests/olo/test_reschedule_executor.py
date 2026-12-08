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

from olo.executor import config, gmail_send, operator, protocol, reschedule, store
from olo.executor.gmail_drafts import mismatch
from olo.executor.outbox import Effect
from tests.olo.fake_calendar import FakeCalendarServer
from tests.olo.fake_gmail import COMPOSE, READONLY, FakeGmailServer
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

    def __init__(self, cal, gcal, gmail, tmp, **world) -> None:
        self.gmail = gmail
        super().__init__(cal, gcal, tmp, **world)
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

    def thread(self, rid: str) -> str:
        action = json.loads(store.get(self.ex.db, rid)["action_json"])
        return action["reply"]["thread_id"]

    def reconcile_sent(
        self, rid: str, message, *, thread: str = "", passphrase: str = PASS, uid=None
    ) -> dict:
        """The operator records *message*, as seen in the mailbox's Sent folder."""
        return self.call(
            {
                "op": "reconcile_sent",
                "request_id": rid,
                "operator": "boss",
                "passphrase": passphrase,
                "message_id": message.id,
                "thread_id": thread or message.thread_id,
                "reason": "seen in Sent: recipient, subject and body as approved",
            },
            **({"uid": uid} if uid is not None else {}),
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
        # Nothing but the sender's two calls: never a draft, and never a read of what was
        # sent, which its gmail.compose grant cannot make.
        for method, path in gmail.calls:
            rest = path.removeprefix("/gmail/v1/users/me/")
            assert (method, rest) in {("GET", "profile"), ("POST", "messages/send")}, (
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
    # Gmail's answer to the send is the evidence, recorded as it came.
    row = store.get(world.ex.db, reply["request_id"])
    assert (row["state"], row["result"]) == ("executed", f"gmail:{message.id}")
    assert _events(world, reply["request_id"])[-1] == (
        "executed",
        f"created: Gmail accepted the send: message {message.id} in thread"
        f" {message.thread_id}",
    )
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
    # The one decision is withdrawn whole: the reply is rejected with its move (M4 review F7).
    rid = p["confirmation"]["request_id"]
    assert rejected["ok"] and rejected["also_rejected"] == [rid], rejected
    assert store.get(world.ex.db, rid)["state"] == "rejected"
    _ingested(world)  # even were the ledger to show the change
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


def _events(world: RescheduleWorld, rid: str) -> list[tuple[str, str]]:
    return [
        (e["event"], e["detail"])
        for e in world.ex.db.execute(
            "SELECT event, detail FROM events WHERE request_id=? ORDER BY id", (rid,)
        )
    ]


def _sending(world: RescheduleWorld) -> str:
    """The reschedule approved, the move made and ingested: the reply is next."""
    p = world.reschedule()
    assert world.approve_both(p)["ok"]
    assert world.execute(p["request_id"])["ok"]
    _ingested(world)
    return p["confirmation"]["request_id"]


def _unsettled(world: RescheduleWorld, rid: str, sent: int) -> None:
    """Left for an operator, and never sent again: on the executor's own step or on execute."""
    assert store.get(world.ex.db, rid)["state"] == "reconciliation_required"
    assert world.step() is None
    assert not world.execute(rid)["ok"]
    assert len(_sent(world)) == sent and len(world.gmail.sends) == 1


def test_the_senders_grant_cannot_read_what_it_sent() -> None:
    """The fake refuses a gmail.compose token what Gmail refused it live (2026-12-06)."""
    import urllib.error
    import urllib.request

    srv = FakeGmailServer(OWNER)
    with srv as gmail:
        gmail.allow_send = True
        for scopes, status in (((COMPOSE,), 403), ((READONLY,), 404)):
            token = gmail.token(scopes=scopes)
            for path in ("messages/0a1b?format=minimal", "threads/0a1b?format=minimal"):
                req = urllib.request.Request(
                    f"{srv.api}/gmail/v1/users/me/{path}",
                    headers={"Authorization": f"Bearer {token}"},
                )
                with pytest.raises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(req, timeout=5)
                assert err.value.code == status, (scopes, path)


def test_a_send_whose_answer_is_lost_after_gmail_had_it_is_never_repeated(
    world,
) -> None:
    rid = _sending(world)
    world.gmail.fail("send", "drop", created=True)
    unsettled = world.step()
    assert unsettled["code"] == "reconciliation_required", unsettled
    assert gmail_send.UNREADABLE in unsettled["error"]
    _unsettled(world, rid, sent=1)
    # Gmail gave no message id for it: no message in Sent can be recorded as its own.
    seen = world.reconcile_sent(rid, _sent(world)[0])
    assert seen["code"] == "no_send_answer", seen
    assert store.get(world.ex.db, rid)["state"] == "reconciliation_required"


def test_an_error_after_gmail_sent_it_is_never_repeated(world) -> None:
    rid = _sending(world)
    world.gmail.fail("send", "status", 500, created=True)
    assert world.step()["code"] == "reconciliation_required"
    _unsettled(world, rid, sent=1)


def test_a_reply_gmail_put_in_another_thread_is_not_recorded_as_approved(world) -> None:
    rid = _sending(world)
    world.gmail.misthread = True
    unsettled = world.step()
    assert "not the customer's" in unsettled["error"], unsettled
    _unsettled(world, rid, sent=1)
    [message] = _sent(world)
    for thread in (message.thread_id, world.thread(rid)):
        refused = world.reconcile_sent(rid, message, thread=thread)
        assert refused["code"] in ("different_thread", "not_as_approved"), refused
    assert store.get(world.ex.db, rid)["state"] == "reconciliation_required"


@pytest.mark.parametrize(
    "answer, state",
    [
        ({"id": "1a", "threadId": "t1", "labelIds": ["SENT"]}, "valid"),
        ({"id": "1a", "threadId": "t1"}, "valid"),  # labels are not always returned
        ({"id": "1a", "threadId": "t2", "labelIds": ["SENT"]}, "invalid"),
        ({"id": "1a", "threadId": "t1", "labelIds": ["DRAFT"]}, "invalid"),
        ({"id": "1a", "labelIds": ["SENT"]}, "unknown"),
    ],
)
def test_gmails_answer_to_the_send_is_the_evidence(answer, state) -> None:
    effect = gmail_send.accepted("1a", answer, {"reply": {"thread_id": "t1"}})
    assert (effect.state, effect.draft_id) == (state, "gmail:1a")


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


@pytest.mark.parametrize("status", [400, 403, 429])
def test_a_definite_refusal_sends_nothing_and_is_retried_only_by_an_operator(
    world, status
) -> None:
    rid = _sending(world)
    world.gmail.fail("send", "status", status)
    assert world.step()["code"] == "write_failed"
    assert world.step() is None and _sent(world) == []
    retried = world.execute(rid)
    assert retried["ok"] and len(_sent(world)) == 1
    assert store.get(world.ex.db, rid)["state"] == "executed"


# ── the reply sent live on 2026-12-06, before the send's answer was the evidence ──
#
# Gmail answered messages.send with the message id; the executor then read the message back,
# which its gmail.compose grant may not, got 403 and left the request reconciliation_required.
# The reply was sent once, in the customer's thread; an operator saw it in Sent.

LIVE_403 = (
    "sent; Gmail could not be read: 403 PERMISSION_DENIED Request had insufficient"
    " authentication scopes."
)


def _live(world: RescheduleWorld, monkeypatch) -> tuple[str, object]:
    rid = _sending(world)
    with monkeypatch.context() as earlier:
        earlier.setattr(
            gmail_send,
            "accepted",
            lambda message_id, _data, _action: Effect(
                "unknown", f"gmail:{message_id}", LIVE_403
            ),
        )
        assert world.step()["code"] == "reconciliation_required"
    _unsettled(world, rid, sent=1)
    return rid, _sent(world)[0]


def test_the_live_reply_is_reconciled_from_the_sent_folder_once(
    world, monkeypatch
) -> None:
    rid, message = _live(world, monkeypatch)
    before = _events(world, rid)
    # The executor itself still cannot tell.
    looked = world.call(
        {"op": "reconcile", "request_id": rid, "operator": "boss", "passphrase": PASS}
    )
    assert looked["code"] == "unresolved", looked
    done = world.reconcile_sent(rid, message)
    assert done == {
        "ok": True,
        "request_id": rid,
        "state": "executed",
        "draft_id": f"gmail:{message.id}",
    }
    row = store.get(world.ex.db, rid)
    assert (row["state"], row["result"]) == ("executed", f"gmail:{message.id}")
    after = _events(world, rid)
    assert after[: len(before)] == before  # the audit trail is kept, and added to
    assert after[-1][0] == "executed" and "reconciled by boss" in after[-1][1]
    assert world.thread(rid) in after[-1][1] and "seen in Sent" in after[-1][1]
    # Once: nothing to reconcile again, nothing sent again, no second reply for the change.
    assert world.reconcile_sent(rid, message)["code"] == "not_unresolved"
    assert world.step() is None and world.execute(rid)["duplicate"]
    assert len(_sent(world)) == 1 and len(world.gmail.sends) == 1
    assert _reply(world, "Confirmed again.")["code"] == "confirmation_exists"


def test_only_the_message_gmail_answered_its_send_with_is_reconciled(
    world, monkeypatch
) -> None:
    rid, message = _live(world, monkeypatch)
    other = type(message)("0f0f0f0f0f0f0f0f", message.thread_id, message.raw)
    refusals = {
        "different_message": world.reconcile_sent(rid, other),
        "different_thread": world.reconcile_sent(
            rid, message, thread="0e0e0e0e0e0e0e0e"
        ),
        "denied": world.reconcile_sent(rid, message, passphrase="wrong"),
    }
    for code, reply in refusals.items():
        assert reply["code"] == code, reply
    assert world.reconcile_sent(rid, message, uid=AGENT)["code"] == "not_permitted"
    assert store.get(world.ex.db, rid)["state"] == "reconciliation_required"
    assert len(_sent(world)) == 1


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
