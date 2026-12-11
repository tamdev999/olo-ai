"""A reply Olo sends itself (``gmail.send_reply``): approved once by an operator who holds
``gmail.send``, sent at most once by the executor's own step (``Executor.advance``), and never
sent again whatever happens to Gmail's answer.

Kept from the reschedule's confirming reply (ACTION_BOUNDARY §11) when the move it was paired
with was cut: a send is now its own proposal and its own approval.  The reply is proposed with
the test-only ``fixture_propose_send`` (tests/olo/executor_fixture.py) in the customer's own
Gmail thread (``test_reply_threading``'s conversation); the sender runs against
``tests/olo/fake_gmail.py`` with sending allowed.  Nothing reaches Google.
"""

from __future__ import annotations

import json

import pytest

from olo.executor import config, gmail_send, operator, protocol, server, store
from olo.executor.gmail_drafts import mismatch
from olo.executor.outbox import Effect
from tests.olo.fake_gmail import COMPOSE, READONLY, FakeGmailServer
from tests.olo.test_executor_recovery import AGENT, BIZ, OPERATOR, PASS
from tests.olo.test_gmail_draft_writer import MAILBOX, GmailWorld
from tests.olo.test_reply_threading import REPLY, T_B, _conversation, _email, _gid

pytestmark = pytest.mark.platforms("linux")

BODY = "Confirmed: your delivery is now Saturday, December 12, 2026."


class SendWorld(GmailWorld):
    """``GmailWorld`` whose executor also sends replies; "boss" may send them."""

    def __init__(self, tmp, gmail) -> None:
        self.gmail = gmail
        super().__init__(tmp, gmail.api, gmail.token(), keys=())
        self.sending()
        store.enroll(
            self.ex.db, BIZ, "boss", PASS, uid=OPERATOR, reach=frozenset({"gmail.send"})
        )
        self.commitment, self.asked, _ = _conversation(self, gmail)

    def sending(self, *, on: bool = True) -> None:
        cfg = json.loads(self.cfg_path.read_text()) | {"send_confirmations": on}
        self.cfg_path.write_text(json.dumps(cfg))
        self.ex.db.close()
        self.cfg = config.Config.load(self.cfg_path)
        self.ex = server.Executor(self.cfg)

    def propose_send(self, body: str = BODY) -> dict:
        return self.call(
            {
                "op": "fixture_propose_send",
                "commitment_id": self.commitment,
                "subject": REPLY,
                "body": body,
            },
            AGENT,
        )

    def approve(self, p: dict, who: str = "boss") -> dict:
        return self.call(
            {
                "op": "approve",
                "request_id": p["request_id"],
                "action_hash": p["action_hash"],
                "operator": who,
                "passphrase": PASS,
            }
        )

    def thread(self, rid: str) -> str:
        action = json.loads(store.get(self.ex.db, rid)["action_json"])
        return action["reply"]["thread_id"]

    def reconcile_sent(
        self, rid: str, message, *, thread: str = "", passphrase: str = PASS,
        uid=None, who: str = "boss",
    ) -> dict:
        """The operator records *message*, as seen in the mailbox's Sent folder."""
        return self.call(
            {
                "op": "reconcile_sent",
                "request_id": rid,
                "operator": who,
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
    srv = FakeGmailServer(MAILBOX)
    with srv as gmail:
        gmail.api, gmail.allow_send = srv.api, True
        yield SendWorld(tmp_path, gmail)
        assert gmail.foreign_creates == []
        # Nothing but the sender's two calls: never a draft, and never a read of what was
        # sent, which its gmail.compose grant cannot make.
        for method, path in gmail.calls:
            rest = path.removeprefix("/gmail/v1/users/me/")
            assert (method, rest) in {("GET", "profile"), ("POST", "messages/send")}, (
                method,
                path,
            )


def _sent(world: SendWorld) -> list:
    return list(world.gmail.sent.values())


def _events(world: SendWorld, rid: str) -> list[tuple[str, str]]:
    return [
        (e["event"], e["detail"])
        for e in world.ex.db.execute(
            "SELECT event, detail FROM events WHERE request_id=? ORDER BY id", (rid,)
        )
    ]


def _sending(world: SendWorld) -> str:
    """A reply approved: the executor's step sends it next."""
    p = world.propose_send()
    assert p["ok"], p
    assert world.approve(p)["ok"]
    return p["request_id"]


def _unsettled(world: SendWorld, rid: str, sent: int) -> None:
    """Left for an operator, and never sent again: on the executor's own step or on execute."""
    assert store.get(world.ex.db, rid)["state"] == "reconciliation_required"
    assert world.step() is None
    assert not world.execute(rid)["ok"]
    assert len(_sent(world)) == sent and len(world.gmail.sends) == 1


# ── sent once, and never again ───────────────────────────────────────────────


def test_an_approved_reply_is_sent_once_in_the_customers_thread(world, capsys) -> None:
    p = world.propose_send()
    assert p["ok"], p
    action = p["action"]
    assert action["operation"] == protocol.SEND_OPERATION
    assert action["answers"] == f"gmail:{world.asked}"
    assert action["reply"]["mode"] == "thread"
    operator.show(world.call({"op": "status", "request_id": p["request_id"]}))
    shown = capsys.readouterr().out
    assert shown.startswith(operator.REPLY_BANNER)
    assert BODY in shown and p["action_hash"] in shown
    # Nothing is sent before it is approved.
    assert world.step() is None and _sent(world) == []
    assert world.approve(p)["ok"]
    sent = world.step()
    assert sent["ok"] and sent["operation"] == protocol.SEND_OPERATION, sent
    [message] = _sent(world)
    assert message.thread_id == action["reply"]["thread_id"]
    assert mismatch(message.raw, action, MAILBOX) == ""
    # Gmail's answer to the send is the evidence, recorded as it came.
    row = store.get(world.ex.db, p["request_id"])
    assert (row["state"], row["result"]) == ("executed", f"gmail:{message.id}")
    assert _events(world, p["request_id"])[-1] == (
        "executed",
        f"created: Gmail accepted the send: message {message.id} in thread"
        f" {message.thread_id}",
    )
    assert world.gmail.drafts == {}
    # Once only: nothing more to do, and a repeated execute writes nothing.
    assert world.step() is None
    assert world.execute(p["request_id"])["duplicate"]
    assert len(_sent(world)) == 1 and len(world.gmail.sends) == 1


def test_a_rejected_reply_is_never_sent(world) -> None:
    rid = _sending(world)
    rejected = world.call(
        {
            "op": "reject",
            "request_id": rid,
            "operator": "boss",
            "passphrase": PASS,
            "reason": "the customer phoned",
        }
    )
    assert rejected["ok"], rejected
    assert store.get(world.ex.db, rid)["state"] == "rejected"
    assert world.step() is None and _sent(world) == [] and world.gmail.sends == []


def test_a_ledger_changed_since_approval_never_sends_the_reply(world) -> None:
    rid = _sending(world)
    # The customer asks again: the reply answers a request that is no longer the latest.
    _email(world, _gid(40), T_B, received=True, subject=REPLY,
           rfc="<CAagain@x.example>", day=3)
    world._event("ORD-T", f"gmail:{_gid(40)}", 12, "customer", "request_change",
                 proposed_date="2026-12-14", prior_confirmed_date="2026-12-10", thread_id=T_B)
    refused = world.step()
    assert refused["code"] == "stale", refused
    assert store.get(world.ex.db, rid)["state"] == "refused"
    assert _sent(world) == [] and world.gmail.sends == []


def test_the_senders_grant_cannot_read_what_it_sent() -> None:
    """The fake refuses a gmail.compose token what Gmail refused it live (2026-12-06)."""
    import urllib.error
    import urllib.request

    srv = FakeGmailServer(MAILBOX)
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


# ── a send whose outcome is not known is never repeated ──────────────────────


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
    rid = _sending(world)
    world.gmail.fail("send", "drop")
    unsettled = world.step()
    assert unsettled["code"] == "reconciliation_required", unsettled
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


def _live(world: SendWorld, monkeypatch) -> tuple[str, object]:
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
    # Once: nothing to reconcile again, nothing sent again.
    assert world.reconcile_sent(rid, message)["code"] == "not_unresolved"
    assert world.step() is None and world.execute(rid)["duplicate"]
    assert len(_sent(world)) == 1 and len(world.gmail.sends) == 1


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


def test_a_delegated_operator_reconciles_no_send_outside_a_test_executor(
    world, monkeypatch
) -> None:
    """M4 review F4, for the send: a delegated operator records nothing from Sent."""
    rid, message = _live(world, monkeypatch)
    store.enroll(world.ex.db, BIZ, "dev", PASS, uid=OPERATOR,
                 reach=frozenset({"gmail.send"}), delegated=True)
    refused = world.reconcile_sent(rid, message, who="dev")
    assert not refused["ok"] and "test executor" in refused["error"], refused
    assert store.get(world.ex.db, rid)["state"] == "reconciliation_required"


# ── who may approve it, and until when ──────────────────────────────────────


def test_a_reply_not_sent_within_its_approval_never_is(world) -> None:
    rid = _sending(world)
    world.expire(rid)
    assert world.step()["code"] == "expired"
    assert _sent(world) == [] and world.gmail.sends == []


def test_a_send_needs_an_operator_who_holds_gmail_send_when_it_is_sent(world) -> None:
    p = world.propose_send()
    # "ops" may write drafts but not send mail: not approved, and the reply stays open.
    refused = world.approve(p, "ops")
    assert refused["code"] == "local_only" and "gmail.send" in refused["error"]
    assert store.get(world.ex.db, p["request_id"])["state"] == "proposed"
    assert world.approve(p)["ok"]
    # The approver's grant is withdrawn before the executor sends it: it is never sent.
    store.enroll(world.ex.db, BIZ, "boss", PASS, uid=OPERATOR,
                 reach=frozenset({"gmail.draft"}))
    out = world.step()
    assert out["code"] == "local_only" and "gmail.send" in out["error"], out
    assert _sent(world) == [] and world.gmail.sends == []


# ── the configuration ────────────────────────────────────────────────────────


def test_an_executor_that_does_not_send_proposes_no_reply_to_send(world) -> None:
    world.sending(on=False)
    p = world.propose_send()
    assert p["code"] == "cannot_write" and protocol.SEND_OPERATION in p["error"], p
    assert world.step() is None
    assert _sent(world) == [] and world.gmail.sends == []
    cfg = json.loads(world.cfg_path.read_text()) | {"send_confirmations": True}
    world.cfg_path.write_text(json.dumps(cfg))
    assert config.Config.load(world.cfg_path).send_confirmations
    gmail_writer = ("draft_writer", "credential", "test_only_gmail_api")
    for bad in (
        {k: v for k, v in cfg.items() if k not in gmail_writer},  # the local outbox
        cfg | {"gmail": {"account": MAILBOX}},  # no mailbox source: no thread to reply in
    ):
        world.cfg_path.write_text(json.dumps(bad))
        with pytest.raises(ValueError, match="send_confirmations"):
            config.Config.load(world.cfg_path)
