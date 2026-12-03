"""The executor's Gmail draft writer, offline: executor -> ``GmailDrafts`` -> a strict fake of the
Gmail Drafts API on loopback (``tests/olo/fake_gmail.py``).  No Google endpoint, credential or
OAuth flow is involved; the tokens are the fake's own.

What is held, through ``Executor.handle`` as the sockets deliver requests (status, execute and
the operator's reconcile included) and through real process deaths:

- one approved action makes at most one draft, exactly as approved, and nothing is ever sent
  (the fixture checks every call the fake received);
- a create that may have made a draft (lost answer, 5xx, malformed answer, a death after the
  dispatch) is never repeated: the request's draft is looked for, and with none visible the
  request waits in ``reconciliation_required`` for an operator; a create refused before or by
  Gmail (unreachable, 401, 403, 429, 400) leaves the approval to one retry;
- a found draft counts only if it is the whole approved action: an edited, duplicated,
  other-request or other-recipient draft is never adopted, and a credential for another
  mailbox is never written through;
- a reply in the customer's thread is refused before anything is sent (the ledger has no
  Message-ID to thread with).
"""

from __future__ import annotations

import base64
import email.policy
import json
import socket
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from email.parser import BytesParser
from pathlib import Path

import pytest

from olo.executor import gmail_drafts, server, store
from olo.executor.outbox import LocalOutbox, digest
from tests.olo.fake_gmail import COMPOSE, FakeGmailServer
from tests.olo.test_executor_recovery import PASS, ROOT, World

pytestmark = pytest.mark.platforms("linux")

MAILBOX = "frontdesk@example.com"
_ALLOWED = {("GET", "profile"), ("POST", "drafts"), ("GET", "drafts")}


class GmailWorld(World):
    """``World`` with its executor configured for the Gmail writer against the fake."""

    def __init__(self, tmp: Path, api: str, token: str, keys=("ORD-1",)) -> None:
        super().__init__(tmp, keys)
        self.credential = tmp / "credentials" / "gmail_compose.json"
        self.credential.parent.mkdir(mode=0o700)
        self.grant(token)
        self.configure(api)

    def grant(self, token: str, account: str = MAILBOX, scopes=(COMPOSE,)) -> None:
        expires = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        self.credential.write_text(
            json.dumps(
                {
                    "account": account,
                    "scopes": list(scopes),
                    "access_token": token,
                    "expires_at": expires,
                }
            )
        )
        self.credential.chmod(0o600)

    def configure(self, api: str) -> None:
        cfg = json.loads(self.cfg_path.read_text())
        cfg.update(
            draft_writer="gmail",
            gmail={"api": api, "account": MAILBOX},
            credential=str(self.credential),
        )
        self.cfg_path.write_text(json.dumps(cfg))
        self.cfg = server.Config.load(self.cfg_path)
        self.ex.db.close()
        self.ex = server.Executor(self.cfg)

    def reconcile(self, rid: str) -> dict:
        return self.call(
            {
                "op": "reconcile",
                "request_id": rid,
                "operator": "ops",
                "passphrase": PASS,
            }
        )

    def die_in_execute(self, rid: str, at: str) -> int:
        """``execute`` in a child executor that ends (``os._exit``) at *at*."""
        self.ex.db.close()
        done = subprocess.run(
            [sys.executable, "-c", CHILD, str(self.cfg_path), rid, at],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,  # the exit status is the result: 70 when it died at *at*
        )
        self.ex = server.Executor(self.cfg)
        return done.returncode


CHILD = r"""
import json, os, sys
from pathlib import Path
from olo.executor import gmail_drafts, server, store
cfg_path, rid, at = sys.argv[1:4]
cfg = server.Config.load(Path(cfg_path))
ex = server.Executor(cfg)
def die(*a, **k):
    os._exit(70)
if at == "recorded":  # after Gmail made the draft, before the executor records it
    set_state = store.set_state
    def record(conn, request_id, state, **kw):
        if state == "executed":
            die()
        return set_state(conn, request_id, state, **kw)
    store.set_state = record
elif at == "dispatched":  # after the dispatch is recorded, before the create is sent
    gmail_drafts.GmailDrafts.create = die
reply = ex.handle(json.dumps({"op": "execute", "business_id": cfg.business_id,
                              "request_id": rid}).encode(), 2000, server.OPERATOR)
print(json.dumps(reply))
"""


@pytest.fixture()
def gmail():
    srv = FakeGmailServer(MAILBOX)
    with srv as fake:
        fake.api = srv.api
        yield fake
    # Nothing was ever sent, and nothing but the writer's four calls was made.
    assert fake.sends == [] and fake.foreign_creates == []
    for method, path in fake.calls:
        rest = path.removeprefix("/gmail/v1/users/me/")
        assert (method, rest) in _ALLOWED or (
            method == "GET" and rest.startswith("drafts/") and rest.count("/") == 1
        ), (method, path)


@pytest.fixture()
def world(tmp_path, gmail) -> GmailWorld:
    return GmailWorld(tmp_path, gmail.api, gmail.token())


def _message(raw: bytes):
    return BytesParser(policy=email.policy.default).parsebytes(raw)


def _lost_and_hidden(world: GmailWorld, gmail, *, created: bool = True) -> str:
    """An approved request whose create's answer was lost, its draft (if any) not listed yet."""
    rid, _ = world.approved()
    gmail.hide(10_000)
    gmail.fail("create", "drop", created=created)
    reply = world.execute(rid)
    assert not reply["ok"] and reply["code"] == "reconciliation_required", reply
    return rid


def _show(gmail) -> None:
    for d in gmail.drafts.values():
        d.hidden_for = 0


def _later(monkeypatch, minutes: int) -> None:
    """The store's clock moves on (no sleep)."""
    now = datetime.now(UTC) + timedelta(minutes=minutes)
    monkeypatch.setattr(store, "now_utc", lambda: now)


# ── provider selection ──────────────────────────────────────────────────────


def test_the_local_outbox_stays_the_default_and_gmail_must_be_chosen(
    tmp_path, gmail
) -> None:
    for d in ("local/run", "local/op"):
        (tmp_path / d).mkdir(parents=True)
    local = World(tmp_path / "local")
    assert isinstance(local.ex.writer, LocalOutbox)
    cfg = json.loads(local.cfg_path.read_text())
    for bad in (
        {"draft_writer": "gmail", "gmail": {"api": gmail.api, "account": MAILBOX}},
        {
            "draft_writer": "gmail",
            "credential": "/x",
            "gmail": {"api": "http://evil.test", "account": MAILBOX},
        },
        {"draft_writer": "gmail", "credential": "/x", "gmail": {"api": gmail.api}},
        {"draft_writer": "smtp"},
    ):
        local.cfg_path.write_text(json.dumps({**cfg, **bad}))
        with pytest.raises(ValueError):
            server.Config.load(local.cfg_path)
    chosen = {
        **cfg,
        "draft_writer": "gmail",
        "credential": str(tmp_path / "none.json"),
        "gmail": {"account": MAILBOX},
    }
    local.cfg_path.write_text(json.dumps(chosen))
    loaded = server.Config.load(local.cfg_path)
    assert loaded.gmail_api == gmail_drafts.API  # Google's endpoint, nothing else
    assert any(
        "needs the executor's credential" in p for p in server.self_check(loaded)
    )


def test_the_writer_cannot_address_a_sending_endpoint(tmp_path, gmail) -> None:
    w = gmail_drafts.GmailDrafts(tmp_path / "c.json", MAILBOX, api=gmail.api)
    for method, route in (
        ("POST", "drafts/send"),
        ("POST", "messages/send"),
        ("PUT", "draft"),
        ("DELETE", "draft"),
    ):
        with pytest.raises(ValueError, match="not a Gmail call"):
            w._call(method, route, token="t", draft_id="r1")
    assert gmail.calls == []


# ── the draft, exactly as approved ──────────────────────────────────────────


def test_an_approved_draft_is_created_once_exactly_as_approved(world, gmail) -> None:
    rid, action_hash = world.approved()
    done = world.execute(rid)
    assert done["ok"] and not done["recovered"], done
    [draft] = gmail.drafts.values()
    assert done["draft_id"] == f"gmail:{draft.id}" and gmail.creates() == 1
    msg = _message(draft.raw)
    assert [a.addr_spec for a in msg["To"].addresses] == ["alice@example.com"]
    assert str(msg["Subject"]) == "Re: your delivery" and msg["Cc"] is None
    assert msg.get_payload(decode=True).decode().replace("\r\n", "\n") == (
        "Sure, the 12th works."
    )
    assert msg["X-Olo-Request-Id"] == rid and msg["X-Olo-Action-Hash"] == action_hash
    assert world.status(rid)["state"] == "executed"
    again = world.execute(rid)
    assert again["ok"] and again["duplicate"] and gmail.creates() == 1
    assert [e for e, _ in world.events(rid)].count("dispatched") == 1


@pytest.mark.parametrize(
    "subject, body",
    [
        ("Re: déménagement — vendredi 12 ✓", "Bonjour,\n\nLe 12 convient. Merci !"),
        ("R" * 200, "a"),
        ("", "a\n"),
        ("tabs\tand  spaces", "\tindented\n\n\nthree blank lines\n"),
    ],
)
def test_the_drafts_text_is_the_approved_text_to_the_character(
    tmp_path, gmail, subject: str, body: str
) -> None:
    action = {"recipient": "alice@example.com", "subject": subject, "body": body}
    raw = gmail_drafts.message_bytes("req_" + "0" * 32, action, "a" * 64)
    assert (
        gmail_drafts.mismatch(raw, "req_" + "0" * 32, action, "a" * 64, MAILBOX) == ""
    )
    for other in (
        {**action, "body": body + "\n"},
        {**action, "body": body.rstrip("\n")},
        {**action, "subject": subject + " "},
    ):
        if other != action:
            assert gmail_drafts.mismatch(
                raw, "req_" + "0" * 32, other, "a" * 64, MAILBOX
            )


# ── a create that may have made a draft is never repeated ───────────────────


def test_a_lost_answer_after_the_draft_was_made_is_recovered_not_repeated(
    world, gmail
) -> None:
    rid, _ = world.approved()
    gmail.fail("create", "drop", created=True)
    done = world.execute(rid)
    assert done["ok"] and done["recovered"], done
    assert gmail.creates() == 1 and len(gmail.drafts) == 1
    assert "outcome_unknown" in [e for e, _ in world.events(rid)]


def test_a_draft_not_yet_visible_waits_for_the_operator_then_is_recorded(
    world, gmail, monkeypatch
) -> None:
    rid = _lost_and_hidden(world, gmail)
    assert world.execute(rid)["code"] == "reconciliation_required"
    st = world.status(rid)
    assert st["state"] == "reconciliation_required"
    assert st["evidence"]["writer"] == "gmail" and st["evidence"]["outbox"] == "unknown"
    _later(monkeypatch, 30)  # even long after: never a second create on its own
    assert world.execute(rid)["code"] == "reconciliation_required"
    monkeypatch.undo()
    early = world.reconcile(rid)
    assert not early["ok"] and early["code"] == "unresolved"
    assert "may still appear" in early["evidence"]["why"]
    _show(gmail)
    done = world.reconcile(rid)
    assert done["ok"] and done["state"] == "executed", done
    assert done["draft_id"] == f"gmail:{next(iter(gmail.drafts))}"
    assert gmail.creates() == 1


def test_a_draft_that_never_appears_is_refused_only_after_settling(
    world, gmail, monkeypatch
) -> None:
    rid = _lost_and_hidden(world, gmail, created=False)
    assert world.reconcile(rid)["code"] == "unresolved"
    _later(monkeypatch, 20)
    done = world.reconcile(rid)
    assert done["ok"] and done["state"] == "refused", done
    assert gmail.creates() == 1 and gmail.drafts == {}
    assert world.execute(rid)["code"] == "not_approved"  # a new proposal is needed


@pytest.mark.parametrize(
    "kind, status, created",
    [
        ("status", 500, True),
        ("status", 503, False),
        ("malformed", 0, True),
        ("drop", 0, False),
    ],
)
def test_server_errors_and_unreadable_answers_are_never_retried_blindly(
    world, gmail, kind: str, status: int, created: bool
) -> None:
    rid, _ = world.approved()
    gmail.fail("create", kind, status, created=created)
    first = world.execute(rid)
    if created:  # the draft is visible: found and recorded
        assert first["ok"] and first["recovered"], first
    else:  # nothing visible after a create that reached Gmail: an operator decides
        assert first["code"] == "reconciliation_required", first
        assert world.execute(rid)["code"] == "reconciliation_required"
    assert gmail.creates() == 1 and len(gmail.drafts) == int(created)


# ── a create refused before or by Gmail leaves the approval to one retry ────


def _unreachable(world, gmail) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed = f"http://127.0.0.1:{s.getsockname()[1]}"
    world.configure(closed)


def _expired_token(world, gmail) -> None:
    world.grant(gmail.token())
    cred = json.loads(world.credential.read_text())
    cred["expires_at"] = "2020-01-01T00:00:00+00:00"
    world.credential.write_text(json.dumps(cred))


#: How each create is refused, before it leaves the host or by Gmail.
_REFUSALS = {
    "unreachable": _unreachable,
    "unauthenticated": lambda world, gmail: world.grant("revoked-or-unknown"),
    "insufficient_scope": lambda world, gmail: world.grant(
        gmail.token(scopes=("https://www.googleapis.com/auth/gmail.readonly",))
    ),
    "rate_limited": lambda world, gmail: gmail.fail("create", "status", 429),
    "bad_request": lambda world, gmail: gmail.fail("create", "status", 400),
    "expired_token": _expired_token,
}


@pytest.mark.parametrize("failure", sorted(_REFUSALS))
def test_a_create_refused_before_or_by_gmail_is_retried_once_while_approved(
    world, gmail, failure: str
) -> None:
    rid, _ = world.approved()
    _REFUSALS[failure](world, gmail)
    failed = world.execute(rid)
    assert not failed["ok"] and failed["code"] == "write_failed", failed
    assert gmail.drafts == {} and world.status(rid)["state"] == "claimed"
    assert "not_created" in [e for e, _ in world.events(rid)]
    world.configure(gmail.api)
    world.grant(gmail.token())
    done = world.execute(rid)
    assert done["ok"] and not done["recovered"], done
    assert len(gmail.drafts) == 1


@pytest.mark.parametrize("change", ["expired", "stale"])
def test_after_a_refused_create_the_retry_still_needs_the_approval_and_the_ledger(
    world, gmail, change: str
) -> None:
    rid, _ = world.approved()
    gmail.fail("create", "status", 429)
    assert world.execute(rid)["code"] == "write_failed"
    if change == "expired":
        world.expire(rid)
    else:
        world.revise_ledger()
    refused = world.execute(rid)
    assert not refused["ok"] and refused["code"] == change, refused
    assert gmail.creates() == 1 and gmail.drafts == {}


@pytest.mark.parametrize("change", ["expired", "stale"])
def test_after_an_unknown_outcome_a_lapsed_approval_never_leads_to_a_second_draft(
    world, gmail, change: str
) -> None:
    rid = _lost_and_hidden(world, gmail)
    if change == "expired":
        world.expire(rid)
    else:
        world.revise_ledger()
    assert world.execute(rid)["code"] == "reconciliation_required"
    _show(gmail)
    done = world.reconcile(rid)  # the effect happened: recorded whatever expired since
    assert done["ok"] and done["state"] == "executed"
    assert gmail.creates() == 1


# ── only the whole approved action counts ───────────────────────────────────


@pytest.mark.parametrize("change", ["edited", "edited_without_olo_headers", "deleted"])
def test_a_draft_edited_or_deleted_in_gmail_is_never_taken_for_the_approved_one(
    world, gmail, change: str
) -> None:
    rid = _lost_and_hidden(world, gmail)
    [draft] = gmail.drafts.values()
    original = draft.raw.split(b"\r\n", 1)[1]  # without the From Gmail added
    if change == "deleted":
        gmail.delete(draft.id)
    else:
        edited = original.replace(
            base64.encodebytes(b"Sure, the 12th works.").strip(),
            base64.encodebytes(b"Sure, the 14th works.").strip(),
        )
        if change == "edited_without_olo_headers":
            edited = b"".join(
                ln
                for ln in edited.splitlines(keepends=True)
                if not ln.startswith(b"X-Olo")
            )
        assert edited != original
        gmail.edit(draft.id, edited)
    _show(gmail)
    left = world.reconcile(rid)
    assert not left["ok"] and left["code"] == "unresolved", left
    assert left["evidence"]["outbox"] == (
        "invalid" if change == "edited" else "unknown"
    )
    assert world.status(rid)["state"] == "reconciliation_required"
    assert gmail.creates() == 1


@pytest.mark.parametrize("other", ["duplicate", "another_action", "another_recipient"])
def test_a_draft_that_is_not_exactly_this_requests_is_never_adopted(
    world, gmail, other: str
) -> None:
    """Another draft under the request's id once its create's answer was lost: a copy beside
    its own (two drafts), or, its own never made, one bound to another action (another
    business's or revision's hash) or addressed to another customer."""
    rid = _lost_and_hidden(world, gmail, created=other == "duplicate")
    row = store.get(world.ex.db, rid)
    action, action_hash = json.loads(row["action_json"]), row["action_hash"]
    if other == "duplicate":
        gmail.put(gmail_drafts.message_bytes(rid, action, action_hash))
    elif other == "another_action":
        gmail.put(gmail_drafts.message_bytes(rid, action, "b" * 64))
    else:
        moved = {**action, "recipient": "mallory@example.com"}
        gmail.put(gmail_drafts.message_bytes(rid, moved, action_hash))
    _show(gmail)
    assert world.status(rid)["evidence"]["outbox"] == "invalid"
    left = world.reconcile(rid)
    assert not left["ok"] and left["code"] == "unresolved", left
    assert world.execute(rid)["code"] == "reconciliation_required"
    assert (
        gmail.creates() == 1 and world.status(rid)["state"] == "reconciliation_required"
    )


def test_the_executor_never_writes_through_another_mailboxs_credential(
    world, gmail
) -> None:
    rid, _ = world.approved()
    world.grant(gmail.token(account="someone-else@example.com"))  # users/me is theirs
    reply = world.execute(rid)
    assert (
        reply["code"] == "write_failed"
        and "not for the business's mailbox" in (reply["error"])
    )
    world.grant(gmail.token(), account="someone-else@example.com")  # the file says so
    assert world.execute(rid)["code"] == "write_failed"
    assert gmail.creates() == 0 and gmail.foreign_creates == []


def test_a_reply_in_the_customers_thread_is_refused_before_anything_is_sent(
    world, gmail
) -> None:
    thread = "18c2f0a1b2c3d4e5"
    done = world._event(
        "ORD-T",
        "ORD-T-1",
        10,
        "business",
        "commit",
        confirmed_date="2026-12-10",
        thread_id=thread,
    )
    world._event(
        "ORD-T",
        "ORD-T-2",
        11,
        "customer",
        "request_change",
        thread_id=thread,
        proposed_date="2026-12-12",
        prior_confirmed_date="2026-12-10",
    )
    world.commitments.append(done.commitment_id)
    rid, _ = world.approved(1)
    reply = world.execute(rid)
    assert reply["code"] == "cannot_write" and "Message-ID" in reply["error"], reply
    assert world.status(rid)["state"] == "refused" and gmail.calls == []


# ── finding the draft: pages, limits, an unreadable mailbox ─────────────────


def test_the_requests_draft_is_found_among_many_and_an_unreadable_list_is_unknown(
    world, gmail, monkeypatch
) -> None:
    other = {"recipient": "bob@example.com", "subject": "s", "body": "b"}
    for n in range(gmail_drafts.PAGE + 30):
        gmail.put(gmail_drafts.message_bytes(f"req_{n:032x}", other, "c" * 64))
    rid, _ = world.approved()
    gmail.fail("create", "drop", created=True)
    done = world.execute(rid)
    assert done["ok"] and done["recovered"] and gmail.creates() == 1  # found among them
    monkeypatch.setattr(gmail_drafts, "MAX_DRAFTS", 50)
    row = store.get(world.ex.db, rid)
    assert (
        world.ex.writer.find(
            rid, row["action_hash"], json.loads(row["action_json"])
        ).state
        == "unknown"
    )
    monkeypatch.undo()
    gmail.fail("list", "status", 503)
    assert (
        world.ex.writer.find(
            rid, row["action_hash"], json.loads(row["action_json"])
        ).state
        == "unknown"
    )


# ── deaths of the executor process ──────────────────────────────────────────


def test_killed_between_the_remote_draft_and_its_record_it_is_recovered_at_start(
    world, gmail
) -> None:
    rid, _ = world.approved()
    assert world.die_in_execute(rid, "recorded") == 70
    assert len(gmail.drafts) == 1 and world.status(rid)["state"] == "claimed"
    assert world.restart() == {"swept": 0, "recovered": 1}
    st = world.status(rid)
    assert (
        st["state"] == "executed"
        and st["result"] == f"gmail:{next(iter(gmail.drafts))}"
    )
    assert gmail.creates() == 1


def test_killed_after_the_dispatch_the_create_is_never_repeated_on_its_own(
    world, gmail, monkeypatch
) -> None:
    rid, _ = world.approved()
    assert world.die_in_execute(rid, "dispatched") == 70
    assert world.restart() == {"swept": 0, "reconciliation_required": 1}
    assert world.execute(rid)["code"] == "reconciliation_required"
    _later(monkeypatch, 20)
    assert world.reconcile(rid)["state"] == "refused"
    assert gmail.creates() == 0 and gmail.drafts == {}
