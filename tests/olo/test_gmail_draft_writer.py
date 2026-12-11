"""The executor's Gmail draft writer, offline: executor -> ``GmailDrafts`` -> a strict fake of the
Gmail Drafts API on loopback (``tests/olo/fake_gmail.py``).  No Google endpoint, credential or
OAuth flow is involved; the tokens are the fake's own.

What is held, through ``Executor.handle`` as the sockets deliver requests (and, for the remote
lane, through the real ``Server`` loop) and through real process deaths:

- one approved action makes at most one draft, exactly as approved, and nothing is ever sent
  (the fixture checks every call the fake received);
- a create that may have made a draft (lost answer, 408, 5xx, malformed answer, a death after
  the dispatch) is never repeated: the request's draft is looked for, and with none visible
  the request waits for an operator however much time passes; nothing found is never recorded
  as "no draft exists" (independent audit G1).  An operator may ``close`` it
  (``closed_unresolved``: a draft may exist), and a draft found later is still recorded;
- a create Gmail definitely refused (unreachable, 400, 401, 403, 429) may be tried again while
  the approval stands, three times in all (G6);
- ``status`` and ``pending`` never call Gmail; a lookup is bounded in time, calls and pages, and
  a spent budget, a repeated page token or an endless listing is unknown, never absent (G2,
  G5); the remote writer runs off the socket loop, one at a time;
- a found draft counts only if it is the whole approved action, compared as a provider stores
  it (re-encoded, re-folded, with its own headers) (G3); an edited, stripped, sent, deleted,
  duplicated, other-request or other-recipient draft is never adopted, and a credential for
  another mailbox is never written through;
- the draft carries no internal identifier a customer would see (G7), and Google's API is the
  only production endpoint; the fake is reachable only through ``test_only_gmail_api`` (G8).

Threading a reply into the customer's conversation is in test_reply_threading.py.
"""

from __future__ import annotations

import email.policy
import json
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from email.parser import BytesParser
from pathlib import Path

import pytest

from olo.executor import config, gmail_drafts, google_api, protocol, server, store
from olo.executor.client import request
from olo.executor.outbox import LocalOutbox, digest
from tests.olo.fake_gmail import COMPOSE, FakeGmailServer
from tests.olo.test_executor_recovery import AGENT, OPERATOR, PASS, ROOT, World
from tests.waiting import wait_until

pytestmark = pytest.mark.platforms("linux")

MAILBOX = "frontdesk@example.com"
SOURCE = "gmail_frontdesk"
_ALLOWED = {("GET", "profile"), ("POST", "drafts"), ("GET", "drafts")}
BODY = "Sure, the 12th works."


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

    def configure(self, api: str, source: str = SOURCE) -> None:
        cfg = json.loads(self.cfg_path.read_text())
        cfg.update(
            draft_writer="gmail",
            gmail={"account": MAILBOX, "source": source},
            test_only_gmail_api=api,
            credential=str(self.credential),
        )
        self.cfg_path.write_text(json.dumps(cfg))
        self.cfg = config.Config.load(self.cfg_path)
        self.ex.db.close()
        self.ex = server.Executor(self.cfg)

    def operator_op(self, op: str, rid: str, **extra: str) -> dict:
        return self.call(
            {
                "op": op,
                "request_id": rid,
                "operator": "ops",
                "passphrase": PASS,
                **extra,
            }
        )

    def reconcile(self, rid: str) -> dict:
        return self.operator_op("reconcile", rid)

    def close(self, rid: str, reason: str = "cannot settle it") -> dict:
        return self.operator_op("close", rid, reason=reason)

    def action(self, rid: str) -> tuple[dict, str]:
        row = store.get(self.ex.db, rid)
        return json.loads(row["action_json"]), row["action_hash"]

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
from olo.executor import config, gmail_drafts, google_api, server, store
cfg_path, rid, at = sys.argv[1:4]
cfg = config.Config.load(Path(cfg_path))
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


def strict_fake():
    """The fake Gmail for one test; on teardown, asserts nothing was sent and only the writer's
    four calls were made (the ``gmail`` fixture here and in ``test_reply_threading``)."""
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
def gmail():
    yield from strict_fake()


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


def _created_unread(world: GmailWorld, gmail) -> tuple[str, str]:
    """An approved request whose draft Gmail made and named, but could not be read back."""
    rid, _ = world.approved()
    gmail.fail("get", "status", 503)
    reply = world.execute(rid)
    assert reply["code"] == "reconciliation_required", reply
    [draft] = gmail.drafts.values()
    return rid, draft.id


def _show(gmail) -> None:
    for d in gmail.drafts.values():
        d.hidden_for = 0


def _later(monkeypatch, minutes: int) -> None:
    """The store's clock moves on (no sleep)."""
    now = datetime.now(UTC) + timedelta(minutes=minutes)
    monkeypatch.setattr(store, "now_utc", lambda: now)


# ── provider selection and the endpoint (audit G8) ──────────────────────────


def test_the_local_outbox_stays_the_default_and_gmail_must_be_chosen(
    tmp_path, gmail
) -> None:
    for d in ("local/run", "local/op"):
        (tmp_path / d).mkdir(parents=True)
    local = World(tmp_path / "local")
    assert isinstance(local.ex.writers[protocol.OPERATION], LocalOutbox)
    cfg = json.loads(local.cfg_path.read_text())
    gm = {"draft_writer": "gmail", "credential": "/x", "gmail": {"account": MAILBOX}}
    for bad in (
        {"draft_writer": "gmail", "gmail": {"account": MAILBOX}},  # no credential
        {
            **gm,
            "gmail": {"account": MAILBOX, "api": gmail.api},
        },  # the API is not settable
        {**gm, "test_only_gmail_api": "http://evil.test"},
        {**gm, "test_only_gmail_api": "https://gmail.googleapis.com.evil.test"},
        {**gm, "test_only_gmail_api": "http://127.0.0.1:0"},
        {**gm, "test_only_gmail_api": "http://localhost:8080"},
        {**gm, "gmail": {}},
        {**gm, "gmail": {"account": MAILBOX, "source": "a b"}},
        {"test_only_gmail_api": gmail.api},  # the local outbox takes no API
        {"draft_writer": "smtp"},
    ):
        local.cfg_path.write_text(json.dumps({**cfg, **bad}))
        with pytest.raises(ValueError):
            config.Config.load(local.cfg_path)
    chosen = {
        **cfg,
        "draft_writer": "gmail",
        "credential": str(tmp_path / "none.json"),
        "gmail": {"account": MAILBOX, "source": SOURCE},
    }
    local.cfg_path.write_text(json.dumps(chosen))
    loaded = config.Config.load(local.cfg_path)
    assert loaded.gmail_api == gmail_drafts.API  # Google's endpoint, nothing else
    assert loaded.gmail_source == SOURCE
    assert any(
        "needs the executor's credential" in p for p in config.self_check(loaded)
    )


def test_the_writer_cannot_address_a_sending_endpoint(tmp_path, gmail) -> None:
    w = gmail_drafts.GmailDrafts(tmp_path / "c.json", MAILBOX, api=gmail.api)
    budget = google_api.Budget(5, 5)
    for method, route in (
        ("POST", "drafts/send"),
        ("POST", "messages/send"),
        ("PUT", "draft"),
        ("DELETE", "draft"),
    ):
        with pytest.raises(ValueError, match="not a Gmail call"):
            w._call(method, route, token="t", budget=budget, draft_id="r1")
    with pytest.raises(ValueError):
        gmail_drafts.GmailDrafts(tmp_path / "c.json", MAILBOX, api="http://evil.test")
    assert gmail.calls == []


@pytest.mark.skipif(
    os.geteuid() == 0, reason="ownership checks need a non-root executor"
)
def test_a_linked_or_exposed_credential_path_stops_the_executor(world) -> None:
    for d in ("run", "op"):
        (world.tmp / d).mkdir(mode=0o700)
    assert google_api.credential_problems(world.credential, os.geteuid()) == []
    real = world.credential.with_name("real.json")
    world.credential.rename(real)
    world.credential.symlink_to(real)
    assert any("symbolic link" in p for p in config.self_check(world.cfg))
    world.credential.unlink()
    real.rename(world.credential)
    exposed = world.tmp
    exposed.chmod(0o777)
    try:
        assert any(
            "writable by group or others" in p
            for p in google_api.credential_problems(world.credential, os.geteuid())
        )
    finally:
        exposed.chmod(0o700)


def _linked_ancestor(tmp: Path, cred: Path) -> Path:
    """A link two levels above the credential's directory."""
    (tmp / "real" / "deep").mkdir(parents=True)
    cred.parent.rename(tmp / "real" / "deep" / "credentials")
    (tmp / "alias").symlink_to(tmp / "real")
    return tmp / "alias" / "deep" / "credentials" / cred.name


def _link_chain(tmp: Path, cred: Path) -> Path:
    """A link to a link to the credential's directory."""
    (tmp / "l2").symlink_to(cred.parent)
    (tmp / "l1").symlink_to(tmp / "l2")
    return tmp / "l1" / cred.name


def _linked_file(tmp: Path, cred: Path) -> Path:
    cred.rename(cred.parent / "real.json")
    cred.symlink_to(cred.parent / "real.json")
    return cred


def _opened(mode: int, *, directory: bool):
    def place(tmp: Path, cred: Path) -> Path:
        (cred.parent if directory else cred).chmod(mode)
        return cred

    return place


def _under(mode: int, owner: int | None = None):
    """An ancestor directory with *mode*, of uid *owner* (the executor's when None)."""

    def place(tmp: Path, cred: Path) -> Path:
        (tmp / "above").mkdir()
        cred.parent.rename(tmp / "above" / "credentials")
        (tmp / "above").chmod(mode)
        if owner is not None:
            os.chown(tmp / "above", owner, owner)
        return tmp / "above" / "credentials" / cred.name

    return place


_PLACES = {
    "linked_ancestor": _linked_ancestor,
    "link_chain": _link_chain,
    "linked_file": _linked_file,
    "open_file": _opened(0o640, directory=False),
    "open_directory": _opened(0o750, directory=True),
    "world_writable": _under(0o777),
    "group_writable": _under(0o770),
    "foreign_owner": _under(0o755, 65534),
    "sticky_shared": _under(0o1777),
}


def _move_credential(world: GmailWorld, gmail, shape: str) -> Path:
    """Puts the credential where *shape* says, and configures the executor with the path as
    written (no link resolved)."""
    world.credential = _PLACES[shape](world.tmp, world.credential)
    world.configure(gmail.api)
    return world.credential


_ROOT_ONLY = pytest.mark.skipif(
    os.geteuid() != 0, reason="giving a directory away needs root"
)


@pytest.mark.parametrize(
    "shape, why",
    [
        ("linked_ancestor", "alias, on the credential's path, is a symbolic link"),
        ("link_chain", "l1, on the credential's path, is a symbolic link"),
        (
            "linked_file",
            "gmail_compose.json, on the credential's path, is a symbolic link",
        ),
        (
            "world_writable",
            "above, above the credential, is writable by group or others",
        ),
        (
            "group_writable",
            "above, above the credential, is writable by group or others",
        ),
        pytest.param(
            "foreign_owner",
            "above, above the credential, belongs to uid 65534",
            marks=_ROOT_ONLY,
        ),
        ("open_file", "must be a regular file of uid"),
        ("open_directory", "must belong to uid"),
    ],
)
def test_a_credential_anyone_else_could_swap_or_read_is_never_read(
    world, gmail, monkeypatch, shape: str, why: str
) -> None:
    """Audit B11, on real paths: the credential's path is walked as written, every component
    with lstat, before the file is opened; an untrusted path stops the start-up check, and a
    create is refused with nothing read and no call made to Gmail."""
    _move_credential(world, gmail, shape)
    for d in ("run", "op"):
        (world.tmp / d).mkdir(mode=0o700)
    assert any(why in problem for problem in config.self_check(world.cfg)), why
    rid, _ = world.approved()
    read: list[str] = []
    read_text = Path.read_text

    def spy(self: Path, *a, **k) -> str:
        read.append(self.name)
        return read_text(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", spy)
    failed = world.execute(rid)
    monkeypatch.undo()
    assert failed["code"] == "write_failed" and why in failed["error"], failed
    assert not {"gmail_compose.json", "real.json"} & set(read)
    assert gmail.calls == [] and world.status(rid)["remote"]["outcome"] == "not_created"


def test_a_shared_sticky_directory_above_the_credential_is_trusted(
    world, gmail
) -> None:
    """Audit B11, the positive control: a sticky world-writable ancestor (as /tmp is) lets no
    one else rename what is in it, so the executor writes."""
    path = _move_credential(world, gmail, "sticky_shared")
    assert google_api.credential_problems(path, os.geteuid()) == []
    rid, _ = world.approved()
    assert world.execute(rid)["ok"] and gmail.creates() == 1


def test_a_request_the_writer_cannot_carry_is_refused_at_proposal(world, gmail) -> None:
    """A reply bound to another mailbox's email, or an executor that does not know its own
    mailbox's source, cannot put a reply in a thread: refused before any operator sees it."""
    world.configure(gmail.api, source="gmail_elsewhere")
    w = world.ex.writers[protocol.OPERATION]
    thread = {
        "mode": "thread",
        "source": SOURCE,
        "message_id": "a1",
        "thread_id": "b1",
        "in_reply_to": "<x@y>",
        "references": ["<x@y>"],
    }
    assert "not this executor's" in w.refusal({"reply": thread})
    assert w.refusal({"reply": {"mode": "new_thread", "why": "w"}}) == ""
    assert "recorded before replies" in w.refusal({"thread_id": ""})
    world.configure(gmail.api, source="")
    assert "gmail.source" in world.ex.writers[protocol.OPERATION].refusal(
        {"reply": thread}
    )
    assert gmail.calls == []


# ── the draft, exactly as approved ──────────────────────────────────────────


def test_an_approved_draft_is_created_once_exactly_as_approved(world, gmail) -> None:
    rid, _ = world.approved()
    done = world.execute(rid)
    assert done["ok"] and not done["recovered"], done
    [draft] = gmail.drafts.values()
    assert done["draft_id"] == f"gmail:{draft.id}" and gmail.creates() == 1
    msg = _message(draft.raw)  # as Gmail stores it: re-encoded, From and Date added
    assert [a.addr_spec for a in msg["To"].addresses] == ["alice@example.com"]
    assert str(msg["Subject"]) == "Re: your delivery" and msg["Cc"] is None
    assert msg["Content-Transfer-Encoding"] == "quoted-printable" and msg["Date"]
    assert msg.get_content().replace("\r\n", "\n") == BODY + "\n"
    assert world.status(rid)["state"] == "executed"
    again = world.execute(rid)
    assert again["ok"] and again["duplicate"] and gmail.creates() == 1
    assert [e for e, _ in world.events(rid)].count("dispatched") == 1


def test_the_draft_carries_no_internal_identifier(world, gmail) -> None:
    """Audit G7: a draft a person sends from Gmail shows the customer nothing of Olo's: no
    X-Olo headers, and a Message-ID that is an opaque hash at the business's own domain."""
    rid, action_hash = world.approved()
    assert world.execute(rid)["ok"]
    [draft] = gmail.drafts.values()
    head = draft.raw.split(b"\r\n\r\n", 1)[0].decode()
    assert "olo" not in head.lower() and rid not in head and action_hash not in head
    [mid] = _message(draft.raw).get_all("Message-ID")
    assert mid.endswith("@example.com>") and rid[4:] not in mid


@pytest.mark.parametrize(
    "subject, body",
    [
        ("Re: déménagement — vendredi 12 ✓", "Bonjour,\n\nLe 12 convient. Merci !"),
        ("R" * 200, "a"),
        ("", "a\n"),
        ("tabs\tand  spaces", "\tindented\n\n\nthree blank lines\n"),
        ("Re: x", "a line with trailing spaces   \nand a very long line " + "x" * 300),
        ("Re: x", "blank lines after the signature are kept\n\n\n"),  # audit B7
    ],
)
def test_the_drafts_text_is_the_approved_text_as_gmail_stores_it(
    gmail, subject: str, body: str
) -> None:
    """Audit G3: what Gmail stores (re-encoded quoted-printable, CRLF, a final line break,
    folded headers, a From display name, Date, a lower-cased domain) is the approved draft;
    a changed character of the text, or an added recipient, is not."""
    key, h = "req_" + "0" * 32, "a" * 64
    action = {
        "recipient": "Alice.B@Example.COM",
        "subject": subject,
        "body": body,
        "reply": {"mode": "new_thread", "why": "w"},
    }
    raw = gmail_drafts.message_bytes(key, action, h, MAILBOX)
    stored = gmail.drafts[gmail.put(raw)].raw
    assert stored != raw
    assert gmail_drafts.mismatch(stored, action, MAILBOX) == ""
    for other in (
        {**action, "body": body + "x"},
        {**action, "body": "x" + body},
        {**action, "body": body.replace("a", "b", 1) if "a" in body else body + "!"},
        {**action, "subject": subject + " "},
        {**action, "recipient": "alice.b@example.com"},  # the local part is exact
    ):
        assert gmail_drafts.mismatch(stored, other, MAILBOX), other
    assert gmail_drafts.mismatch(stored, action, "someone@else.test")


@pytest.mark.parametrize(
    "header",
    [
        b"Cc: mallory@example.com",
        b"Bcc: mallory@example.com",
        b"To: mallory@example.com",
        b"Subject: other",
        # Audit B7: a second From, a resend, or a header that sends replies elsewhere
        b"From: Mallory <mallory@example.com>",
        b"Sender: mallory@example.com",
        b"Resent-To: mallory@example.com",
        b"Resent-Bcc: mallory@example.com",
        b"Resent-From: frontdesk@example.com",
        b"Reply-To: mallory@example.com",
        b"Reply-To: frontdesk@example.com",
        b"Mail-Followup-To: mallory@example.com",
        b"Disposition-Notification-To: mallory@example.com",
    ],
)
def test_an_added_recipient_or_header_is_never_the_approved_draft(
    gmail, header
) -> None:
    key, h = "req_" + "1" * 32, "b" * 64
    action = {
        "recipient": "alice@example.com",
        "subject": "s",
        "body": "b",
        "reply": {"mode": "new_thread", "why": "w"},
    }
    raw = gmail_drafts.message_bytes(key, action, h, MAILBOX)
    stored = gmail.drafts[gmail.put(header + b"\r\n" + raw)].raw
    assert gmail_drafts.mismatch(stored, action, MAILBOX)


@pytest.mark.parametrize(
    "header",
    [
        b"Sender: Front desk <frontdesk@example.com>",
        b"X-Gmail-Labels: Drafts",
        b"Comments: re-folded by the provider",
    ],
)
def test_a_providers_own_headers_are_still_the_approved_draft(gmail, header) -> None:
    """Audit B7, the positive control: a header that routes nothing, or a Sender that is the
    mailbox itself, is not a change to the approved draft."""
    key, h = "req_" + "2" * 32, "d" * 64
    action = {
        "recipient": "alice@example.com",
        "subject": "s",
        "body": "b",
        "reply": {"mode": "new_thread", "why": "w"},
    }
    raw = gmail_drafts.message_bytes(key, action, h, MAILBOX)
    stored = gmail.drafts[gmail.put(header + b"\r\n" + raw)].raw
    assert gmail_drafts.mismatch(stored, action, MAILBOX) == ""


@pytest.mark.parametrize(
    "approved, found",
    [
        ("Thanks.", "Thanks.\n\n\n"),  # blank lines added after the text
        ("Thanks.\n\n\n", "Thanks.\n"),  # ... or taken away
        ("Thanks.\n\n", "Thanks."),
    ],
)
def test_blank_lines_added_or_removed_at_the_end_are_a_changed_draft(
    gmail, approved: str, found: str
) -> None:
    """Audit B7: only the one final line break a provider adds or drops is not a change."""
    key, h = "req_" + "3" * 32, "e" * 64
    action = {
        "recipient": "alice@example.com",
        "subject": "s",
        "body": approved,
        "reply": {"mode": "new_thread", "why": "w"},
    }
    raw = gmail_drafts.message_bytes(key, {**action, "body": found}, h, MAILBOX)
    stored = gmail.drafts[gmail.put(raw)].raw
    assert "body" in gmail_drafts.mismatch(stored, action, MAILBOX)
    assert gmail_drafts.mismatch(stored, {**action, "body": found}, MAILBOX) == ""


@pytest.mark.parametrize(
    "subject",
    [
        " Re: your delivery",
        "Re: your delivery ",
        "=?utf-8?q?Re=3A_your_delivery?=",
        "Re: =?utf-8?b?eW91ciBkZWxpdmVyeQ==?=",
        "Re: your\u2028delivery",
    ],
)
def test_a_subject_that_would_not_survive_as_approved_is_refused_at_proposal(
    world, gmail, subject: str
) -> None:
    """Audit B7D: a subject a mail header would trim, decode or split is refused before anyone
    approves it, never changed after."""
    p = world.call(
        {
            "op": "fixture_propose",
            "commitment_id": world.commitments[0],
            "subject": subject,
            "body": BODY,
        },
        AGENT,
    )
    assert p["code"] == "bad_request" and "subject" in p["error"], p
    assert gmail.calls == []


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


@pytest.mark.parametrize("answer", ["received", "lost", "lost_and_late"])
def test_a_draft_whose_message_id_gmail_replaced_is_still_found_after_a_lost_answer(
    world, gmail, answer
) -> None:
    """Gmail replaces the client's Message-ID (seen live, EXTRACTION_ACTIVATION §7.12).  An
    answered create is recorded by the draft id Gmail gave; after a lost answer the request's
    draft is the one that is exactly the approved action, found when it is listed, however
    late, and never created twice."""
    gmail.rewrite_message_id = True
    rid, _ = world.approved()
    if answer != "received":
        gmail.fail("create", "drop", created=True)
    if answer == "lost_and_late":
        gmail.hide(10_000)
    reply = world.execute(rid)
    if answer == "lost_and_late":
        assert reply["code"] == "reconciliation_required", reply
        _show(gmail)
        reply = world.reconcile(rid)
        assert reply["ok"] and reply["state"] == "executed", reply
    else:
        assert reply["ok"] and reply.get("recovered") == (answer == "lost"), reply
    [draft] = gmail.drafts.values()
    assert world.status(rid)["state"] == "executed"
    assert reply["draft_id"] == f"gmail:{draft.id}" and gmail.creates() == 1
    assert world.execute(rid)["duplicate"] and gmail.creates() == 1


@pytest.mark.parametrize("other", ["copy", "edited_copy"])
def test_without_its_message_id_only_one_exact_draft_is_the_requests(
    world, gmail, other: str
) -> None:
    """With the Message-ID replaced, two drafts that are each exactly the approved action are
    ``invalid`` (which one is the request's is not known), never a choice; an edited copy
    beside the request's draft is not a second candidate."""
    gmail.rewrite_message_id = True
    rid, _ = world.approved()
    action, action_hash = world.action(rid)
    gmail.fail("create", "drop", created=True)
    gmail.hide(10_000)
    assert world.execute(rid)["code"] == "reconciliation_required"
    copy = action if other == "copy" else {**action, "body": BODY + " Thanks!"}
    gmail.put(gmail_drafts.message_bytes(rid, copy, action_hash, MAILBOX))
    _show(gmail)
    reply = world.reconcile(rid)
    if other == "copy":
        assert (
            reply["code"] == "unresolved" and reply["evidence"]["outbox"] == "invalid"
        )
        assert "2 drafts may be" in reply["evidence"]["why"]
        assert world.status(rid)["state"] == "reconciliation_required"
    else:
        assert reply["ok"] and reply["state"] == "executed", reply
    assert gmail.creates() == 1


def test_a_draft_recorded_for_another_request_is_never_this_ones_by_its_content(
    tmp_path, gmail
) -> None:
    """Two requests with the same text: the first's draft, recorded for it, is never adopted
    for the second, whose create's answer was lost before it made anything."""
    gmail.rewrite_message_id = True
    world = GmailWorld(tmp_path, gmail.api, gmail.token(), keys=("ORD-1", "ORD-2"))
    first, _ = world.approved(0)
    assert world.execute(first)["ok"]
    [made] = gmail.drafts
    second, _ = world.approved(1)
    a1, a2 = world.action(first)[0], world.action(second)[0]
    same = ("recipient", "subject", "body", "reply")
    assert [a1[k] for k in same] == [a2[k] for k in same]
    gmail.fail("create", "drop", created=False)
    assert world.execute(second)["code"] == "reconciliation_required"
    assert world.status(second)["evidence"]["outbox"] == "absent"
    assert world.reconcile(second)["code"] == "unresolved"
    assert world.status(first)["remote"]["draft_id"] == f"gmail:{made}"
    assert gmail.creates() == 2 and list(gmail.drafts) == [made]


def test_a_draft_that_appears_after_any_wait_is_still_recorded(
    world, gmail, monkeypatch
) -> None:
    """Audit G1 (FALSE-REFUSAL-DELAYED): no time turns "not visible" into "never made"."""
    rid = _lost_and_hidden(world, gmail)
    assert world.execute(rid)["code"] == "reconciliation_required"
    st = world.status(rid)
    assert st["state"] == "reconciliation_required"
    assert st["remote"]["outcome"] == "unknown"
    assert st["evidence"]["writer"] == "gmail" and st["evidence"]["outbox"] == "absent"
    for minutes in (16, 60 * 24 * 30):  # long past any settling window
        _later(monkeypatch, minutes)
        assert world.execute(rid)["code"] == "reconciliation_required"
        left = world.reconcile(rid)
        assert not left["ok"] and left["code"] == "unresolved", left
        assert "not proof" in left["error"]
        assert world.status(rid)["state"] == "reconciliation_required"
    monkeypatch.undo()
    _show(gmail)
    done = world.reconcile(rid)
    assert done["ok"] and done["state"] == "executed", done
    assert done["draft_id"] == f"gmail:{next(iter(gmail.drafts))}"
    assert gmail.creates() == 1


def test_a_closed_request_records_its_draft_when_found_later(
    world, gmail, monkeypatch
) -> None:
    """An operator may end the workflow without asserting the outcome; the draft found after
    that is still recorded, with the closure kept in the history."""
    rid = _lost_and_hidden(world, gmail)
    _later(monkeypatch, 120)
    closed = world.close(rid, "customer called instead")
    assert closed["ok"] and closed["state"] == "closed_unresolved", closed
    st = world.status(rid)
    assert st["state"] == "closed_unresolved" and "not known" in st["result"]
    assert st["remote"]["outcome"] == "unknown"
    assert world.execute(rid)["code"] == "closed_unresolved"  # never a new create
    assert world.close(rid)["code"] == "not_unresolved"
    monkeypatch.undo()
    _show(gmail)
    done = world.reconcile(rid)
    assert done["ok"] and done["state"] == "executed", done
    events = [e for e, _ in world.events(rid)]
    assert events.index("closed_unresolved") < events.index("executed")
    assert "found after the request was closed" in world.events(rid)[-1][1]
    assert gmail.creates() == 1


def test_a_draft_that_never_appears_is_never_recorded_as_not_made(
    world, gmail, monkeypatch
) -> None:
    rid = _lost_and_hidden(world, gmail, created=False)
    _later(monkeypatch, 60)
    assert world.reconcile(rid)["code"] == "unresolved"
    assert world.status(rid)["state"] == "reconciliation_required"
    # No replacement is proposed while this one's draft may exist, nor once it is closed, for
    # the same ledger state (audit B1) ...
    assert world.propose()["code"] == "outcome_unknown"
    assert world.close(rid)["ok"]
    assert world.propose()["code"] == "outcome_unknown"
    # ... only for a new request from the customer, and then with that one's outcome shown.
    world.revise_ledger()
    nxt = world.propose()
    assert nxt["ok"] and nxt["earlier_unknown"] == [rid]
    [earlier] = nxt["earlier_drafts"]
    assert earlier["request_id"] == rid and earlier["outcome"] == "unknown"
    assert not earlier["same_ledger"]
    assert world.status(nxt["request_id"])["earlier_unknown"] == [rid]
    assert gmail.creates() == 1 and gmail.drafts == {}


@pytest.mark.parametrize("change", ["edited", "header_stripped", "sent", "deleted"])
def test_a_draft_changed_in_gmail_is_never_recorded_as_never_created(
    world, gmail, monkeypatch, change: str
) -> None:
    """Audit G1 (FALSE-REFUSAL-HEADER-STRIP): whatever a person does to the draft in Gmail,
    and however long after, the request is never recorded as refused or "no draft".  A draft
    whose Message-ID was stripped is still exactly the approved one: it is recorded."""
    rid = _lost_and_hidden(world, gmail)
    [draft] = gmail.drafts.values()
    if change == "edited":
        gmail.edit(draft.id, draft.raw.replace(b"12th", b"14th"))
    elif change == "header_stripped":
        gmail.strip(draft.id, "Message-ID")
    elif change == "sent":
        gmail.send(draft.id)
    else:
        gmail.delete(draft.id)
    _show(gmail)
    _later(monkeypatch, 60 * 24)
    left = world.reconcile(rid)
    if change == "header_stripped":
        assert left["ok"] and left["state"] == "executed", left
    else:
        assert not left["ok"] and left["code"] == "unresolved", left
        expected = "invalid" if change == "edited" else "absent"
        assert left["evidence"]["outbox"] == expected
        assert world.status(rid)["state"] == "reconciliation_required"
    assert gmail.creates() == 1


#: What a person does in Gmail to a draft Olo created.
_PERSON = {
    "unchanged": lambda g, d: None,
    "edited": lambda g, d: g.edit(d, g.drafts[d].raw.replace(b"12th", b"14th")),
    "header_stripped": lambda g, d: g.strip(d, "In-Reply-To", "Message-ID"),
    "sent": lambda g, d: g.send(d),
    "deleted": lambda g, d: g.delete(d),
}


@pytest.mark.parametrize(
    "change, found",
    [
        ("unchanged", "recorded"),
        ("header_stripped", "recorded"),  # by its id, its content still matches
        ("edited", "invalid"),
        ("sent", "gone"),
        ("deleted", "gone"),
    ],
)
def test_a_draft_gmail_named_is_read_by_its_id(world, gmail, change, found) -> None:
    """A draft whose id Gmail gave is looked up by that id: unchanged it is recorded; edited,
    sent or deleted it is ``invalid`` or ``gone``, never absent, never refused."""
    rid, draft_id = _created_unread(world, gmail)
    st = world.status(rid)
    assert st["remote"] == {
        **st["remote"],
        "outcome": "created",
        "draft_id": f"gmail:{draft_id}",
    }
    _PERSON[change](gmail, draft_id)
    calls = len(gmail.calls)
    reply = world.reconcile(rid)
    if found == "recorded":
        assert reply["ok"] and reply["draft_id"] == f"gmail:{draft_id}", reply
    else:
        assert reply["code"] == "unresolved", reply
        assert reply["evidence"]["outbox"] == found
        assert world.status(rid)["state"] == "reconciliation_required"
    lists = [
        c for c in gmail.calls[calls:] if c == ("GET", "/gmail/v1/users/me/drafts")
    ]
    assert lists == []  # targeted drafts.get, no listing
    assert gmail.creates() == 1


@pytest.mark.parametrize(
    "kind, status, created",
    [
        ("status", 500, True),
        ("status", 503, False),
        ("status", 408, False),  # audit G6: a timeout may have been processed
        ("status", 404, False),
        ("status", 409, True),
        ("malformed", 0, True),
        ("drop", 0, False),
    ],
)
def test_server_errors_and_unclear_answers_are_never_retried(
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
        assert world.status(rid)["remote"]["outcome"] == "unknown"
    assert gmail.creates() == 1 and len(gmail.drafts) == int(created)


# ── a create refused before or by Gmail: bounded retries ────────────────────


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
    "broader_grant": lambda world, gmail: world.grant(  # a grant that could also send
        gmail.token(), scopes=(COMPOSE, "https://www.googleapis.com/auth/gmail.send")
    ),
    "rate_limited": lambda world, gmail: gmail.fail("create", "status", 429),
    "bad_request": lambda world, gmail: gmail.fail("create", "status", 400),
    "expired_token": _expired_token,
}


@pytest.mark.parametrize("failure", sorted(_REFUSALS))
def test_a_create_refused_before_or_by_gmail_may_be_retried_while_approved(
    world, gmail, failure: str
) -> None:
    rid, _ = world.approved()
    _REFUSALS[failure](world, gmail)
    failed = world.execute(rid)
    assert not failed["ok"] and failed["code"] == "write_failed", failed
    assert "2 more time" in failed["error"]
    assert gmail.drafts == {} and world.status(rid)["state"] == "claimed"
    assert world.status(rid)["remote"]["outcome"] == "not_created"
    assert "not_created" in [e for e, _ in world.events(rid)]
    world.configure(gmail.api)
    world.grant(gmail.token())
    done = world.execute(rid)
    assert done["ok"] and not done["recovered"], done
    assert len(gmail.drafts) == 1


def test_definite_refusals_are_retried_at_most_three_times_in_all(world, gmail) -> None:
    """Audit G6 (4XX-UNLIMITED-RETRIES): a create Gmail keeps refusing ends the request."""
    rid, _ = world.approved()
    for _ in range(3):
        gmail.fail("create", "status", 400)
    codes = [world.execute(rid)["code"] for _ in range(4)]
    assert codes == ["write_failed", "write_failed", "write_refused", "not_approved"]
    st = world.status(rid)
    assert st["state"] == "refused" and "refused 3 times" in st["result"]
    assert gmail.creates() == 3 and gmail.drafts == {}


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
    """Audit G1 (LATE-REFUSAL-AFTER-APPROVAL): the effect may have happened, so neither the
    approval's expiry nor a ledger change turns it into a refusal or a retry."""
    rid = _lost_and_hidden(world, gmail)
    if change == "expired":
        world.expire(rid)
    else:
        world.revise_ledger()
    assert world.execute(rid)["code"] == "reconciliation_required"
    assert world.status(rid)["state"] == "reconciliation_required"
    _show(gmail)
    done = world.reconcile(rid)  # the effect happened: recorded whatever expired since
    assert done["ok"] and done["state"] == "executed"
    assert gmail.creates() == 1


# ── only the whole approved action counts ───────────────────────────────────


@pytest.mark.parametrize("other", ["duplicate", "another_action", "another_recipient"])
def test_a_draft_that_is_not_exactly_this_requests_is_never_adopted(
    world, gmail, other: str
) -> None:
    """Another draft carrying the request's Message-ID once its create's answer was lost: a
    copy beside its own (two drafts), or, its own never made, one bound to another action or
    addressed to another customer."""
    rid = _lost_and_hidden(world, gmail, created=other == "duplicate")
    action, action_hash = world.action(rid)
    mid = gmail_drafts.message_id(rid, action_hash, MAILBOX)
    if other == "duplicate":
        gmail.put(gmail_drafts.message_bytes(rid, action, action_hash, MAILBOX))
    elif other == "another_action":
        moved = {**action, "body": "something else"}
        gmail.put(gmail_drafts.message_bytes(rid, moved, action_hash, MAILBOX))
    else:
        moved = {**action, "recipient": "mallory@example.com"}
        gmail.put(gmail_drafts.message_bytes(rid, moved, action_hash, MAILBOX))
    assert all(mid in d.raw.decode() for d in gmail.drafts.values())
    _show(gmail)
    left = world.reconcile(rid)
    assert not left["ok"] and left["code"] == "unresolved", left
    assert left["evidence"]["outbox"] == "invalid"
    assert world.status(rid)["evidence"]["outbox"] == "invalid"  # as recorded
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


def test_a_request_recorded_before_replies_were_bound_is_not_written(
    world, gmail
) -> None:
    """A schema-1 action (no ``reply``) stays readable, and the Gmail writer refuses it."""
    rid, _ = world.approved()
    action, _ = world.action(rid)
    del action["reply"]
    world.ex.db.execute(
        "UPDATE requests SET action_json=?, action_hash=? WHERE request_id=?",
        (json.dumps(action), digest(action), rid),
    )
    reply = world.execute(rid)
    assert reply["code"] == "cannot_write" and "propose it again" in reply["error"]
    assert world.status(rid)["state"] == "refused" and gmail.calls == []


# ── finding the draft: pages, budgets, quota (audit G2, G5) ─────────────────


def test_status_and_pending_never_call_gmail(world, gmail) -> None:
    """Audit G2 (STATUS-NPLUS1-BLOCKING): reading a request reports the recorded lookup."""
    other = {
        "recipient": "bob@example.com",
        "subject": "s",
        "body": "b",
        "reply": {"mode": "new_thread", "why": "w"},
    }
    for n in range(30):
        gmail.put(gmail_drafts.message_bytes(f"req_{n:032x}", other, "c" * 64, MAILBOX))
    rid = _lost_and_hidden(world, gmail, created=False)
    before = len(gmail.calls)
    for _ in range(5):
        st = world.status(rid)
        assert world.call({"op": "pending"})["ok"]
    assert len(gmail.calls) == before
    assert st["evidence"]["outbox"] == "absent" and st["evidence"]["at"]


def test_the_requests_draft_is_found_among_many_with_duplicates_across_pages(
    world, gmail
) -> None:
    """Audit G5 (PAGINATION-DUP-ID): a draft listed on two pages is one draft."""
    other = {
        "recipient": "bob@example.com",
        "subject": "s",
        "body": "b",
        "reply": {"mode": "new_thread", "why": "w"},
    }
    for n in range(gmail_drafts.PAGE + 10):
        gmail.put(gmail_drafts.message_bytes(f"req_{n:032x}", other, "c" * 64, MAILBOX))
    gmail.paging = "dup_ids"
    rid, _ = world.approved()
    gmail.fail("create", "drop", created=True)
    done = world.execute(rid)
    assert done["ok"] and done["recovered"] and gmail.creates() == 1, done


@pytest.mark.parametrize("paging", ["empty_loop", "repeat_token"])
def test_an_endless_listing_is_unknown_and_bounded(world, gmail, paging: str) -> None:
    """Audit G5 (PAGINATION-EMPTY-LOOP): pages with no end are read a bounded number of times,
    and what was not read is unknown, never absent."""
    rid, _ = world.approved()
    gmail.paging = paging
    gmail.fail("create", "drop", created=False)
    reply = world.execute(rid)
    assert reply["code"] == "reconciliation_required"
    assert world.status(rid)["evidence"]["outbox"] == "unknown"
    assert (
        gmail.count("GET", "drafts") - gmail.count("GET", "drafts/")
        <= gmail_drafts.MAX_PAGES
    )


def test_a_lookup_beyond_its_budget_is_unknown(world, gmail, monkeypatch) -> None:
    other = {
        "recipient": "bob@example.com",
        "subject": "s",
        "body": "b",
        "reply": {"mode": "new_thread", "why": "w"},
    }
    for n in range(40):
        gmail.put(gmail_drafts.message_bytes(f"req_{n:032x}", other, "c" * 64, MAILBOX))
    rid = _lost_and_hidden(world, gmail)
    _show(gmail)
    action, action_hash = world.action(rid)
    monkeypatch.setattr(
        gmail_drafts, "LOOKUP_CALLS", 20
    )  # a mailbox larger than a lookup
    calls = len(gmail.calls)
    assert (
        world.ex.writers[protocol.OPERATION].find(rid, action_hash, action).state
        == "unknown"
    )
    assert len(gmail.calls) - calls <= 20
    monkeypatch.undo()
    gmail.hold["get"], gmail.release = 1.0, threading.Event()  # a slow provider
    monkeypatch.setattr(gmail_drafts, "LOOKUP_SECONDS", 3.0)
    started = time.monotonic()
    assert (
        world.ex.writers[protocol.OPERATION].find(rid, action_hash, action).state
        == "unknown"
    )
    assert time.monotonic() - started < 6.0
    gmail.release.set()


def test_a_lookups_calls_are_paced(world, gmail) -> None:
    """Audit B4: a lookup over a full mailbox never bursts; its calls are at least
    ``MIN_INTERVAL`` apart (about 50 quota units a second at most)."""
    other = {
        "recipient": "bob@example.com",
        "subject": "s",
        "body": "b",
        "reply": {"mode": "new_thread", "why": "w"},
    }
    for n in range(20):
        gmail.put(gmail_drafts.message_bytes(f"req_{n:032x}", other, "c" * 64, MAILBOX))
    rid = _lost_and_hidden(world, gmail, created=False)
    action, action_hash = world.action(rid)
    calls, started = len(gmail.calls), time.monotonic()
    assert (
        world.ex.writers[protocol.OPERATION].find(rid, action_hash, action).state
        == "absent"
    )
    made = len(gmail.calls) - calls
    assert made >= 20
    assert time.monotonic() - started >= (made - 1) * google_api.MIN_INTERVAL * 0.9


def _drip(stop: threading.Event) -> tuple[socket.socket, threading.Thread]:
    """A loopback server that answers every request with a 200 whose body arrives one byte at
    a time, never finishing (each read gets a byte well within its timeout)."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()

    def serve() -> None:
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            with conn:
                conn.recv(65536)
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Content-Length: 1000000\r\n\r\n{"
                )
                while not stop.wait(0.2):
                    try:
                        conn.sendall(b" ")
                    except OSError:
                        break

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return listener, thread


def test_an_answer_that_trickles_in_forever_is_cut_at_the_deadline(
    world, gmail, monkeypatch
) -> None:
    """Audit B4: a provider that keeps every read alive with a byte at a time still ends the
    operation at its wall-clock deadline: a lookup is unknown, a create is never written."""
    rid = _lost_and_hidden(world, gmail, created=False)
    action, action_hash = world.action(rid)
    stop = threading.Event()
    listener, thread = _drip(stop)
    try:
        world.configure(f"http://127.0.0.1:{listener.getsockname()[1]}")
        monkeypatch.setattr(gmail_drafts, "LOOKUP_SECONDS", 2.0)
        started = time.monotonic()
        found = world.ex.writers[protocol.OPERATION].find(rid, action_hash, action)
        assert found.state == "unknown" and "could not be read" in found.why, found
        assert time.monotonic() - started < 2.0 + 3.0
    finally:
        stop.set()
        listener.close()
        thread.join(10)
    assert world.status(rid)["state"] == "reconciliation_required"


def test_quota_exhaustion_is_a_refusal_for_a_create_and_unknown_for_a_lookup(
    world, gmail
) -> None:
    rid, _ = world.approved()
    gmail.quota = 1  # the profile check only
    failed = world.execute(rid)
    assert failed["code"] == "write_failed" and gmail.drafts == {}
    rid2 = rid
    gmail.quota = None
    gmail.fail("create", "drop", created=False)
    assert world.execute(rid2)["code"] == "reconciliation_required"
    gmail.quota = 1  # the profile check, then a listing that is refused
    action, action_hash = world.action(rid2)
    assert (
        world.ex.writers[protocol.OPERATION].find(rid2, action_hash, action).state
        == "unknown"
    )


def test_a_slow_gmail_never_holds_up_the_operators_other_requests(
    world, gmail, monkeypatch
) -> None:
    """Audit G2: while a create waits on Gmail, the executor's loop answers everyone else,
    refuses a second remote operation, and then answers the first."""
    rid, _ = world.approved()
    gmail.hold["create"] = 20.0
    for d in ("run", "op"):
        (world.tmp / d).mkdir(exist_ok=True)
    monkeypatch.setattr(server, "_peer_uid", lambda sock: OPERATOR)
    op_sock = world.tmp / "op" / "o.sock"
    listener = server._listen(op_sock)
    stop = threading.Event()

    def serve() -> (
        None
    ):  # the executor is made and served on one thread, as in ``serve``
        ex = server.Executor(world.cfg)
        server.Server(ex, {listener: server.OPERATOR}).run(stop.is_set)
        ex.db.close()

    runner = threading.Thread(target=serve, daemon=True)
    runner.start()
    first: dict = {}

    def execute() -> None:
        first.update(
            request(
                op_sock,
                {"op": "execute", "business_id": "acme", "request_id": rid},
                timeout=30,
            )
        )

    held = threading.Thread(target=execute)
    try:
        held.start()
        wait_until(lambda: "create" in gmail.arrived, timeout=10)
        started = time.monotonic()
        st = request(
            op_sock,
            {"op": "status", "business_id": "acme", "request_id": rid},
            timeout=10,
        )
        assert st["ok"] and st["state"] == "claimed"
        assert st["remote"]["outcome"] == "unknown"  # dispatched, not answered yet
        assert request(op_sock, {"op": "pending", "business_id": "acme"}, timeout=10)[
            "ok"
        ]
        busy = request(
            op_sock,
            {"op": "execute", "business_id": "acme", "request_id": rid},
            timeout=10,
        )
        assert busy["code"] == "writer_busy"
        assert time.monotonic() - started < 5.0  # the held create is 20 s
        gmail.release.set()
        held.join(30)
        assert first["ok"] and not first["recovered"], first
    finally:
        gmail.release.set()
        stop.set()
        runner.join(10)
    assert gmail.creates() == 1 and world.status(rid)["state"] == "executed"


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


def test_killed_after_the_dispatch_the_create_is_never_repeated_or_refused(
    world, gmail, monkeypatch
) -> None:
    rid, _ = world.approved()
    assert world.die_in_execute(rid, "dispatched") == 70
    assert world.restart() == {"swept": 0, "reconciliation_required": 1}
    assert world.execute(rid)["code"] == "reconciliation_required"
    _later(monkeypatch, 60)
    assert world.reconcile(rid)["code"] == "unresolved"
    assert world.restart() == {"swept": 0}  # nothing claimed is left to settle at start
    assert world.status(rid)["state"] == "reconciliation_required"
    assert world.close(rid)["state"] == "closed_unresolved"
    assert gmail.creates() == 0 and gmail.drafts == {}


def test_after_definite_refusals_a_restart_sends_nothing(world, gmail) -> None:
    rid, _ = world.approved()
    gmail.fail("create", "status", 429)
    assert world.execute(rid)["code"] == "write_failed"
    calls = len(gmail.calls)
    assert world.restart() == {"swept": 0, "pending": 1}
    assert len(gmail.calls) == calls
    assert world.execute(rid)["ok"] and gmail.creates() == 2


def test_an_older_store_gains_the_closed_state(tmp_path) -> None:
    """A store made before ``closed_unresolved`` keeps its rows and can record it."""
    import sqlite3

    path = tmp_path / "exec.db"
    old = sqlite3.connect(path)
    old.executescript(
        store._DDL.replace(
            ",\n                                               'closed_unresolved'", ""
        )
    )
    old.execute(
        "INSERT INTO requests VALUES ('req_x','acme','{}','h','b','reconciliation_required',"
        "'t',NULL,NULL,NULL,NULL,'t')"
    )
    old.commit()
    old.close()
    conn = store.connect(path)
    assert store.set_state(
        conn, "req_x", "closed_unresolved", expect=("reconciliation_required",)
    )
    conn.close()
