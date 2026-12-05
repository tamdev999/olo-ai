"""A draft answers the customer's email behind the *pending* reschedule, in that email's Gmail
thread, and nothing else (independent audit G4).

Before the fix, the proposal took the latest version's ``thread_id`` whatever it was, and the
draft carried no In-Reply-To or References: a reschedule asked in a new thread was answered in
the old confirmed one (WRONG-THREAD-SOURCE), and Gmail had nothing to thread by.

Here the ledger is built as ingestion builds it: ``email.content`` signals from Gmail API
messages (``build_email_content_signal``), their identity resolution, the mailbox state, and
ledger versions whose source is ``gmail:<message id>``.  The draft goes through the executor to
the strict fake Gmail, which threads a draft only as Gmail documents (threadId, In-Reply-To of a
message in that thread, References, the same subject).
"""

from __future__ import annotations

import base64
import json
import sqlite3
from datetime import UTC, datetime

import pytest

from olo.adapters.gmail_full import build_email_content_signal
from olo.draft_action import DraftRefused, reply_target
from olo.executor import operator
from olo.signals import canonical_json, format_utc
from olo.store import ensure_signal_resolution, record_identity_resolved
from tests.olo.test_executor_recovery import AGENT, PASS
from tests.olo.test_gmail_draft_writer import MAILBOX, SOURCE, GmailWorld, strict_fake

pytestmark = pytest.mark.platforms("linux")

ALICE = "alice@example.com"
SUBJECT = "Delivery ORD-T"
REPLY = f"Re: {SUBJECT}"
T_A, T_B = "18c2f0a1b2c3d4a0", "18c2f0a1b2c3d4b0"


def _gid(n: int) -> str:
    return f"18c2f0a1b2c3{n:04x}"


@pytest.fixture()
def gmail():
    yield from strict_fake()


@pytest.fixture()
def world(tmp_path, gmail) -> GmailWorld:
    return GmailWorld(tmp_path, gmail.api, gmail.token(), keys=())


def _email(
    world: GmailWorld,
    gmail_id: str,
    thread: str,
    *,
    received: bool,
    subject: str,
    rfc: str,
    frm: str = "",
    to: tuple[str, ...] | None = None,
    cc: tuple[str, ...] = (),
    in_reply_to: str = "",
    references: tuple[str, ...] = (),
    source: str = SOURCE,
    resolved: bool = True,
    day: int = 1,
    labels: tuple[str, ...] | None = None,
) -> None:
    """One Gmail message, stored as ingestion stores its ``email.content`` signal (``to=()``:
    no To header; *labels*: its Gmail labels when it was fetched)."""
    frm = frm or (f"Alice <{ALICE}>" if received else f"Front desk <{MAILBOX}>")
    to = ((MAILBOX,) if received else (ALICE,)) if to is None else to
    headers = [("From", frm)] + ([("To", ", ".join(to))] if to else [])
    headers += [("Subject", subject), ("Message-ID", rfc)]
    headers += [("Cc", ", ".join(cc))] if cc else []
    headers += [("In-Reply-To", in_reply_to)] if in_reply_to else []
    headers += [("References", " ".join(references))] if references else []
    body = base64.urlsafe_b64encode(b"Could we move it to the 12th?").decode()
    raw = {
        "id": gmail_id,
        "threadId": thread,
        "historyId": "1",
        "labelIds": list(labels or (["INBOX"] if received else ["SENT"])),
        "internalDate": str(
            int(datetime(2026, 11, day, 9, tzinfo=UTC).timestamp() * 1000)
        ),
        "sizeEstimate": 100,
        "payload": {
            "mimeType": "multipart/alternative",
            "filename": "",
            "body": {"size": 0},
            "headers": [{"name": k, "value": v} for k, v in headers],
            "parts": [
                {
                    "partId": "0",
                    "mimeType": "text/plain",
                    "filename": "",
                    "body": {"size": 29, "data": body},
                }
            ],
        },
    }
    sig = build_email_content_signal(source, raw, "1")
    at = "2026-11-30T00:00:00+00:00"
    conn = sqlite3.connect(world.ledger, isolation_level=None)
    try:
        conn.execute(
            "INSERT OR IGNORE INTO ingest_runs (id, source, owner, started_at, status)"
            " VALUES (?,?,?,?,'succeeded')",
            (f"run-{source}", source, "test", at),
        )
        conn.execute(
            "INSERT INTO signals (source, external_id, kind, occurred_at, subject, payload,"
            " content_sha256, schema_version, ingested_at, run_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                sig.source,
                sig.external_id,
                sig.kind,
                format_utc(sig.occurred_at),
                sig.subject,
                canonical_json(dict(sig.payload)),
                sig.content_sha256(),
                sig.schema_version,
                at,
                f"run-{source}",
            ),
        )
        ensure_signal_resolution(conn, [sig], source, at)
        if resolved:
            record_identity_resolved(conn, sig.external_id, source, world.contact, at)
    finally:
        conn.close()


def _mailbox_state(world: GmailWorld, gmail_id: str, state: str) -> None:
    conn = sqlite3.connect(world.ledger, isolation_level=None)
    conn.execute(
        "INSERT OR REPLACE INTO gmail_message_state (source, message_id, state, changed_at)"
        " VALUES (?,?,?,'2026-12-01T00:00:00Z')",
        (SOURCE, gmail_id, state),
    )
    conn.close()


def _conversation(
    world: GmailWorld,
    gmail,
    *,
    key: str = "ORD-T",
    commit_thread: str = T_A,
    request_thread: str = T_A,
    request_rfc: str = "<CAreq01@mail.example.com>",
    references: tuple[str, ...] = (),
    n: int = 0,
    **request: object,
) -> tuple[str, str, str]:
    """The business confirms *key* by email in *commit_thread*; the customer asks to move it in
    *request_thread*.  The commitment id, the request's Gmail id and its Message-ID."""
    commit_id, request_id = _gid(2 * n + 1), _gid(2 * n + 2)
    commit_rfc = f"<CAcommit{n}@mail.example.com>"
    _email(
        world, commit_id, commit_thread, received=False, subject=SUBJECT, rfc=commit_rfc
    )
    done = world._event(
        key,
        f"gmail:{commit_id}",
        10,
        "business",
        "commit",
        confirmed_date="2026-12-10",
        thread_id=commit_thread,
    )
    gmail.add_thread(commit_thread, SUBJECT, commit_rfc)
    refs = references or ((commit_rfc,) if request_thread == commit_thread else ())
    _email(
        world,
        request_id,
        request_thread,
        received=True,
        subject=REPLY,
        rfc=request_rfc,
        in_reply_to=refs[-1] if refs else "",
        references=refs,
        day=2,
        **request,
    )
    world._event(
        key,
        f"gmail:{request_id}",
        11,
        "customer",
        "request_change",
        proposed_date="2026-12-12",
        prior_confirmed_date="2026-12-10",
        thread_id=request_thread,
    )
    if request_thread == commit_thread:
        gmail.threads[commit_thread].message_ids.add(request_rfc)
    else:
        gmail.add_thread(request_thread, REPLY, request_rfc)
    return done.commitment_id, request_id, request_rfc


def _propose(world: GmailWorld, cid: str, subject: str = REPLY) -> dict:
    return world.call(
        {
            "op": "propose",
            "commitment_id": cid,
            "subject": subject,
            "body": "Yes, the 12th works.",
        },
        AGENT,
    )


def _approve(world: GmailWorld, p: dict) -> None:
    assert world.call(
        {
            "op": "approve",
            "request_id": p["request_id"],
            "action_hash": p["action_hash"],
            "operator": "ops",
            "passphrase": PASS,
        }
    )["ok"]


# ── the right message, in the right thread ──────────────────────────────────


def test_the_reply_answers_the_pending_request_in_its_gmail_thread(
    world, gmail
) -> None:
    cid, request_id, request_rfc = _conversation(world, gmail)
    p = _propose(world, cid)
    assert p["ok"], p
    reply = p["action"]["reply"]
    assert reply == {
        "mode": "thread",
        "source": SOURCE,
        "message_id": request_id,
        "thread_id": T_A,
        "in_reply_to": request_rfc,
        "references": ["<CAcommit0@mail.example.com>", request_rfc],
    }
    assert p["action"]["thread_id"] == T_A
    _approve(world, p)
    done = world.execute(p["request_id"])
    assert done["ok"], done
    [draft] = gmail.drafts.values()
    assert draft.thread_id == T_A  # Gmail threaded it: the headers and subject agree
    msg = draft.raw.decode()
    assert f"In-Reply-To: {request_rfc}" in msg
    assert "References: <CAcommit0@mail.example.com>" in msg


def test_a_request_in_a_new_thread_is_answered_there_not_in_the_confirmed_one(
    world, gmail
) -> None:
    """WRONG-THREAD-SOURCE: confirmed in thread A, the reschedule asked in thread B."""
    cid, _, request_rfc = _conversation(
        world, gmail, commit_thread=T_A, request_thread=T_B
    )
    p = _propose(world, cid)
    assert p["ok"] and p["action"]["reply"]["thread_id"] == T_B, p
    assert p["action"]["reply"]["references"] == [request_rfc]
    _approve(world, p)
    assert world.execute(p["request_id"])["ok"]
    [draft] = gmail.drafts.values()
    assert draft.thread_id == T_B


def test_a_calendar_confirmation_then_a_gmail_reschedule_replies_in_the_email(
    world, gmail
) -> None:
    from olo.ledger import LedgerEvent, apply_event

    conn = sqlite3.connect(world.ledger, isolation_level=None)
    conn.row_factory = sqlite3.Row
    at = "2026-12-01T09:00:00+00:00"
    done = apply_event(
        conn,
        LedgerEvent(
            "delivery",
            world.contact,
            "ORD-C",
            "gcal:evt1",
            "calendar.event",
            at,
            "business",
            "commit",
            confirmed_date="2026-12-10",
        ),
        recorded_at=at,
    )
    conn.close()
    rfc = "<CAcal@mail.example.com>"
    _email(world, _gid(9), T_B, received=True, subject=REPLY, rfc=rfc, day=2)
    gmail.add_thread(T_B, REPLY, rfc)
    world._event(
        "ORD-C",
        f"gmail:{_gid(9)}",
        11,
        "customer",
        "request_change",
        proposed_date="2026-12-12",
        prior_confirmed_date="2026-12-10",
        thread_id=T_B,
    )
    p = _propose(world, done.commitment_id)
    assert p["ok"] and p["action"]["reply"]["thread_id"] == T_B, p
    _approve(world, p)
    assert world.execute(p["request_id"])["ok"]
    assert next(iter(gmail.drafts.values())).thread_id == T_B


def test_a_request_from_outside_gmail_starts_a_new_thread_and_says_so(
    world, gmail
) -> None:
    """A request that did not come through the business's Gmail, or a calendar move, has no
    email to answer: the draft starts a new conversation, and the operator is told why."""
    world.commitments.append(
        world._commitment("ORD-1")
    )  # its email docs are not Gmail's
    p = world.propose(0)
    assert p["ok"] and p["action"]["reply"]["mode"] == "new_thread", p
    assert "did not come through the business's Gmail" in p["action"]["reply"]["why"]
    assert p["action"]["thread_id"] == ""
    _approve(world, p)
    assert world.execute(p["request_id"])["ok"]
    [draft] = gmail.drafts.values()
    assert "In-Reply-To" not in draft.raw.decode()
    calendar = {"id": "c", "contact_id": world.contact, "revision_date": "2026-12-12"}
    assert (
        reply_target(None, calendar, recipient=ALICE, subject="s", mailbox=None)["mode"]
        == "new_thread"
    )


def test_a_long_references_chain_is_kept_and_bounded(world, gmail) -> None:
    chain = tuple(f"<CAold{i}@mail.example.com>" for i in range(30))
    cid, _, request_rfc = _conversation(world, gmail, references=chain + chain[:3])
    reply = _propose(world, cid)["action"]["reply"]
    assert reply["references"][-1] == request_rfc and len(reply["references"]) == 20
    assert reply["references"][:-1] == list(chain[-19:])  # the newest, each once
    assert reply["in_reply_to"] == request_rfc


# ── what is refused at proposal ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "rfc",
    [
        "",
        "CAno-brackets@mail.example.com",
        "<two@at@signs>",
        "<no-at-sign>",
        "<a b@example.com>",
        "<x@y> <z@w>",
        "<x@y>\tBcc: mallory@example.com",
    ],
)
def test_a_missing_malformed_or_injected_message_id_is_refused(
    world, gmail, rfc
) -> None:
    cid, _, _ = _conversation(world, gmail, request_rfc=rfc)
    p = _propose(world, cid)
    assert p["code"] == "ledger_refused" and "Message-ID" in p["error"], p


def test_malformed_references_are_refused(world, gmail) -> None:
    cid, _, _ = _conversation(world, gmail, references=("<ok@example.com>", "<a b@c>"))
    p = _propose(world, cid)
    assert p["code"] == "ledger_refused" and "References" in p["error"], p


def test_a_subject_with_a_line_break_never_reaches_a_header(world, gmail) -> None:
    cid, _, _ = _conversation(world, gmail)
    p = _propose(world, cid, subject=REPLY + "\r\nBcc: mallory@example.com")
    assert not p["ok"] and p["code"] == "bad_request", p


def test_a_reply_that_drops_the_subject_is_refused_not_misfiled(world, gmail) -> None:
    cid, _, _ = _conversation(world, gmail)
    p = _propose(world, cid, subject="Your order")
    assert p["code"] == "ledger_refused" and f"'Re: {SUBJECT}'" in p["error"], p
    assert _propose(world, cid, subject=f"RE:  {SUBJECT.lower()}")["ok"]


@pytest.mark.parametrize(
    "request_fields, why",
    [
        ({"cc": ("Bob <bob@example.org>",)}, "2 recipients"),
        ({"to": (MAILBOX, "bob@example.org")}, "2 recipients"),
        # Audit B8: to someone else, the business blind-copied (no trace of it in the headers)
        ({"to": ("Bob <bob@example.org>",)}, "not addressed To the business mailbox"),
        # ... or only copied, with no To at all
        ({"to": (), "cc": (MAILBOX,)}, "not addressed To the business mailbox"),
        ({"to": (), "cc": ("Bob <bob@example.org>",)}, "not addressed To the business"),
        (
            {"to": ("Bob <bob@example.org>", "Carol <carol@example.org>")},
            "2 recipients",
        ),
        ({"frm": "Mallory <mallory@example.org>"}, "not from the customer"),
        ({"frm": f"Alice <{ALICE}>, Bob <bob@example.org>"}, "not from the customer"),
        ({"resolved": False}, "not resolved to this customer"),
        ({"received": False}, "not received"),
    ],
)
def test_a_source_email_that_is_not_the_customers_alone_is_refused(
    world, gmail, request_fields, why
) -> None:
    fields = dict(request_fields)
    received = fields.pop("received", True)
    if not received:
        fields["frm"], fields["to"] = f"Front desk <{MAILBOX}>", (ALICE,)
    cid, _, _ = _conversation(world, gmail, **fields)
    if not received:  # re-store the request as a message the business sent
        conn = sqlite3.connect(world.ledger, isolation_level=None)
        conn.execute(
            "UPDATE signals SET payload=json_set(payload, '$.direction', 'sent')"
            " WHERE external_id=?",
            (f"c:{_gid(2)}",),
        )
        conn.close()
    p = _propose(world, cid)
    assert p["code"] == "ledger_refused" and why in p["error"], p


@pytest.mark.parametrize("state", ["trash", "spam", "deleted"])
def test_a_source_email_no_longer_in_the_mailbox_is_refused(
    world, gmail, state
) -> None:
    cid, request_id, _ = _conversation(world, gmail)
    _mailbox_state(world, request_id, state)
    p = _propose(world, cid)
    assert p["code"] == "ledger_refused" and f"in {state} now" in p["error"], p


def test_the_one_recipient_may_be_the_business_mailbox_in_any_case(
    world, gmail
) -> None:
    """Audit B8, the positive control: To the business alone, as a mail client may write it."""
    cid, _, _ = _conversation(world, gmail, to=(f"Front Desk <{MAILBOX.upper()}>",))
    p = _propose(world, cid)
    assert p["ok"] and p["action"]["reply"]["mode"] == "thread", p


@pytest.mark.parametrize("label", ["TRASH", "SPAM", "DRAFT"])
def test_a_source_email_stored_as_trash_spam_or_a_draft_is_refused_without_a_state_row(
    world, gmail, label
) -> None:
    """Audit B9: the labels the message was fetched with count, even before (or without) any
    mailbox-state record."""
    cid, request_id, _ = _conversation(world, gmail, labels=("INBOX", label))
    conn = sqlite3.connect(world.ledger)
    assert conn.execute(
        "SELECT COUNT(*) FROM gmail_message_state WHERE message_id=?", (request_id,)
    ).fetchone() == (0,)
    conn.close()
    p = _propose(world, cid)
    assert p["code"] == "ledger_refused" and f"stored as {label}" in p["error"], p


def test_an_executor_without_the_business_mailbox_answers_no_gmail_thread(
    world, gmail
) -> None:
    """Audit B8: without ``gmail.account`` and ``gmail.source`` the To check cannot be made,
    so no reply goes in a customer's thread."""
    cid, _, _ = _conversation(world, gmail)
    world.configure(gmail.api, source="")
    p = _propose(world, cid)
    assert p["code"] == "ledger_refused" and "business mailbox" in p["error"], p


def test_what_the_operator_reads_says_a_changed_source_cannot_be_approved(
    world, gmail
) -> None:
    """Audit B10: ``status`` (what inspect and approve show) applies every check an approval
    makes, so a trashed source is never shown as unchanged, and the approval command stops
    before it asks for a passphrase."""
    cid, request_id, _ = _conversation(world, gmail)
    p = _propose(world, cid)
    assert world.status(p["request_id"])["ledger_current"]
    _mailbox_state(world, request_id, "trash")
    st = world.status(p["request_id"])
    assert not st["ledger_current"] and "in trash now" in st["source_drift"], st
    with pytest.raises(operator.Refused) as refused:
        operator.approvable(st)
    assert refused.value.code == "stale" and "in trash now" in str(refused.value)


def test_an_email_from_another_mailbox_or_ingested_twice_is_refused(
    world, gmail
) -> None:
    cid, request_id, _ = _conversation(world, gmail, source="gmail_other")
    p = _propose(world, cid)
    assert (
        p["code"] == "ledger_refused" and "not the business mailbox's" in p["error"]
    ), p
    _email(
        world,
        request_id,
        T_A,
        received=True,
        subject=REPLY,
        rfc="<CAreq01@mail.example.com>",
        source=SOURCE,
    )
    p = _propose(world, cid)
    assert p["code"] == "ledger_refused" and "ambiguous" in p["error"], p


def test_a_gmail_thread_without_its_message_is_refused(world, gmail) -> None:
    world._event(
        "ORD-X", "ORD-X-1", 10, "business", "commit", confirmed_date="2026-12-10"
    )
    done = world._event(
        "ORD-X",
        "ORD-X-2",
        11,
        "customer",
        "request_change",
        proposed_date="2026-12-12",
        prior_confirmed_date="2026-12-10",
        thread_id=T_A,
    )
    p = _propose(world, done.commitment_id)
    assert p["code"] == "ledger_refused" and "no Gmail message" in p["error"], p
    cid, request_id, _ = _conversation(world, gmail, key="ORD-Y", n=1)
    conn = sqlite3.connect(world.ledger, isolation_level=None)
    conn.execute("DELETE FROM signals WHERE external_id=?", (f"c:{request_id}",))
    conn.close()
    p = _propose(world, cid)
    assert p["code"] == "ledger_refused" and "no stored headers" in p["error"], p


# ── revalidated at execution ────────────────────────────────────────────────


@pytest.mark.parametrize("change", ["trashed", "address_revoked", "new_request"])
def test_a_change_after_approval_stops_the_draft(world, gmail, change) -> None:
    cid, request_id, _ = _conversation(world, gmail)
    p = _propose(world, cid)
    _approve(world, p)
    if change == "trashed":
        _mailbox_state(world, request_id, "trash")
    elif change == "address_revoked":
        conn = sqlite3.connect(world.ledger, isolation_level=None)
        conn.execute(
            "UPDATE contact_identifiers SET revoked_at='2026-12-01T00:00:00Z'"
            " WHERE contact_id=?",
            (world.contact,),
        )
        conn.close()
    else:  # the customer asks again in another thread: the message to answer is another
        _email(
            world,
            _gid(40),
            T_B,
            received=True,
            subject=REPLY,
            rfc="<CAagain@x.example>",
            day=3,
        )
        world._event(
            "ORD-T",
            f"gmail:{_gid(40)}",
            12,
            "customer",
            "request_change",
            proposed_date="2026-12-14",
            prior_confirmed_date="2026-12-10",
            thread_id=T_B,
        )
    reply = world.execute(p["request_id"])
    assert reply["code"] == "stale", reply
    assert world.status(p["request_id"])["state"] == "refused"
    assert gmail.calls == []


def test_a_draft_gmail_puts_in_another_thread_is_never_recorded(world, gmail) -> None:
    cid, _, _ = _conversation(world, gmail)
    p = _propose(world, cid)
    _approve(world, p)
    gmail.misthread = True
    reply = world.execute(p["request_id"])
    assert reply["code"] == "reconciliation_required", reply
    assert "not the customer's" in reply["error"]
    assert world.execute(p["request_id"])["code"] == "reconciliation_required"
    assert gmail.creates() == 1


@pytest.mark.parametrize("threaded", [True, False])
def test_after_a_lost_answer_only_a_draft_in_the_customers_thread_is_the_reply(
    world, gmail, threaded: bool
) -> None:
    """Gmail replaces the draft's Message-ID, so after a lost answer the reply is found by its
    approved content, and only in the customer's thread: the same text elsewhere is not it."""
    gmail.rewrite_message_id = True
    gmail.misthread = not threaded
    cid, _, _ = _conversation(world, gmail)
    p = _propose(world, cid)
    _approve(world, p)
    gmail.fail("create", "drop", created=True)
    reply = world.execute(p["request_id"])
    if threaded:
        assert reply["ok"] and reply["recovered"], reply
        assert world.status(p["request_id"])["state"] == "executed"
    else:
        assert reply["code"] == "reconciliation_required", reply
        assert world.status(p["request_id"])["evidence"]["outbox"] == "absent"
    assert gmail.creates() == 1


def test_the_operator_sees_where_the_reply_goes(world, gmail, capsys) -> None:
    cid, request_id, request_rfc = _conversation(world, gmail)
    p = _propose(world, cid)
    operator.show(json.loads(json.dumps(world.status(p["request_id"]))))
    out = capsys.readouterr().out
    assert f"Gmail thread {T_A}, in reply to the customer's message {request_id}" in out
    assert request_rfc in out and SOURCE in out
