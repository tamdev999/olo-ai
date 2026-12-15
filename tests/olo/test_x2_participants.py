"""X2, decision A: a signal has participants, not one counterparty (specification sections 2, 5,
6 and 7).

Every test drives the production path with synthetic fixtures: the real Gmail content adapter
(``build_email_content_signal``) or GcalAdapter against the loopback fake Google server,
run_source (ingest, identity, the calendar stage, provider records, projection to a fake
Hindsight), the exact readers (olo.memory.timeline) and scoped recall (olo.memory.recall).

* One outside address: exactly as before — one counterparty, one ``sig:`` document.
* Several legitimate participants: each resolved on its own, no identity handoff; the signal is
  on each one's timeline and in each one's memory, as their own copy naming them alone.
* A contested address (in recorded dispute, or claimed by two contacts): the whole signal is
  ambiguous, and no contact is created around it.
* Bcc: never shown to another participant — not through the scoped original, its metadata, the
  projected documents or recall; the immutable original keeps it for the privileged reader.
* A Calendar event with several outside attendees is recorded with no counterparty and is
  never held for an operator, even against an operator-established holder.
* Identities settled under the one-counterparty rule are restated in place, their superseded
  documents are never recalled and are retired, and a second run changes nothing.

Remediation (both independent reviews, F1–F4 and D1–D4, with Fable's rulings):

* Every address gets a recorded disposition; known addresses always resolve; an unknown one gets
  a contact only on sound evidence and is otherwise kept as unknown, never dropped; signals are
  settled again when the business's identifiers, a contact's or a dispute change.
* Settlement is one transaction: a failure creates no contact around the signal (F3).
* An operator decides one contested address at a time; the signal stays ambiguous until none
  is, and partial decisions survive (F4).
* Settled associations are permanent and what a contact sees comes from them, never from who
  holds an address now (F2); a previously held address carries no history to a new holder.
* A Calendar event names no attendee but the organiser, the business and the viewer, in exact
  reads and in projected documents (F1); recall admits only the confirmed current rendering (D4).
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime

import pytest

from olo.adapters.gmail_full import build_email_content_signal
from olo.memory.recall import recall_counterparty
from olo.memory.timeline import UnknownHandle, read_handle, read_scoped, timeline
from olo.projection import ProjectionConfig, ProjectionLimits, run_projection_stage
from olo.store import connect
from tests.olo.memory.test_business_bank_stage import TwoBanks
from tests.olo.test_calendar_commitments import OWNER as CAL_OWNER
from tests.olo.test_calendar_commitments import calendar, cancelled, event
from tests.olo.test_counterparty_records import (
    NO_ONE_WAITING,
    assert_isolated,
    current_docs,
    holders,
    ledger_docs,
    named,
    processing_state,
)
from tests.olo.test_s5_pipeline import OWNER, Guard, Pipeline, _b64

pytestmark = pytest.mark.not_integration

SOURCE = "gmail_biz"
ALICE, BOB, CAROL, DAVE = "alice@x.com", "bob@y.com", "carol@z.com", "dave@w.com"
NAMES = {ALICE: "Alice Able", BOB: "Bob Baker", CAROL: "Carol Cole", DAVE: "Dave Dunn"}
_CID = re.compile(r"cid_[0-9a-f]+")


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _fmt(*emails: str) -> str:
    return ", ".join(f"{NAMES[e]} <{e}>" if e in NAMES else e for e in emails)


def mail(msg_id: str, *, sent: bool, day: int, frm: str = OWNER, to=(OWNER,), cc=(), bcc=(),
         body: str = "Your order ORD-1 is confirmed for 2024-04-10.", subject: str = "Order"):
    """An email.content signal from a Gmail API message shape (the real adapter builds it)."""
    headers = [("From", _fmt(frm)), ("To", _fmt(*to)), ("Subject", subject),
               ("Message-ID", f"<{msg_id}@m>")]
    headers += [("Cc", _fmt(*cc))] if cc else []
    headers += [("Bcc", _fmt(*bcc))] if bcc else []
    raw = {
        "id": msg_id, "threadId": "t1", "historyId": "1",
        "labelIds": ["SENT"] if sent else ["INBOX"],
        "internalDate": str(int(datetime(2024, 3, day, 9, tzinfo=UTC).timestamp() * 1000)),
        "sizeEstimate": 100,
        "payload": {
            "mimeType": "multipart/alternative", "filename": "", "body": {"size": 0},
            "headers": [{"name": n, "value": v} for n, v in headers],
            "parts": [{"partId": "0", "mimeType": "text/plain", "filename": "",
                       "body": {"size": len(body), "data": _b64(body)}}],
        },
    }
    return build_email_content_signal(SOURCE, raw, "1")


def pipeline(tmp_path) -> Pipeline:
    p = Pipeline(tmp_path, name="shop")     # its own counterparty bank, olo-shop
    p.hindsight = TwoBanks()                # the S5 double, with document deletion
    return p


def awaiting_operator(p) -> dict:
    from olo.health import processing
    return with_conn(p, lambda c: processing(c)["awaiting_operator"])


def handle(msg_id: str) -> str:
    return f"sig:{SOURCE}:c:{msg_id}"


def copy(cid: str, msg_id: str) -> str:
    """A participant's own document of a signal with several participants."""
    return f"sigfor:{cid}:{handle(msg_id)}"


def contact(p, email: str) -> str:
    conn = connect(p.db)
    try:
        rows = conn.execute("SELECT DISTINCT contact_id FROM contact_identifiers WHERE"
                            " identifier_type='email' AND identifier_value=?",
                            (email,)).fetchall()
    finally:
        conn.close()
    assert len(rows) == 1, (email, rows)
    return rows[0][0]


def contacts(p) -> set[str]:
    conn = connect(p.db)
    try:
        return {r[0] for r in conn.execute(
            "SELECT identifier_value FROM contact_identifiers WHERE identifier_type='email'")}
    finally:
        conn.close()


def participants(p, msg_id: str) -> dict[str, str]:
    """``email → role`` of a signal's recorded participants."""
    conn = connect(p.db)
    try:
        return {r[0]: r[1] for r in conn.execute(
            "SELECT i.identifier_value, sp.role FROM signal_participants sp"
            " JOIN contact_identifiers i ON i.contact_id = sp.contact_id"
            " AND i.identifier_type='email' WHERE sp.signal_id=?", (f"c:{msg_id}",))}
    finally:
        conn.close()


def identity(p, msg_id: str) -> tuple:
    row = p.resolution()[f"c:{msg_id}"]
    return row["identity_status"], row["contact_id"]


def with_conn(p, fn, *args):
    conn = connect(p.db)
    try:
        return fn(conn, *args)
    finally:
        conn.close()


def dispositions(p, msg_id: str) -> dict[tuple, tuple]:
    """``(role, email) → (disposition, settled contact id or '')`` as recorded."""
    conn = connect(p.db)
    try:
        return {(r[0], r[1]): (r[2], r[3] or "") for r in conn.execute(
            "SELECT role, email, disposition, contact_id FROM signal_addresses"
            " WHERE signal_id=?", (f"c:{msg_id}",))}
    finally:
        conn.close()


def received_without_business(p) -> int:
    from olo.health import backlog
    return with_conn(p, lambda c: backlog(c)["received_without_business_recipient"])


def crm(db, source: str, at: datetime, *people, snapshot: bool = False) -> None:
    """A CRM sync at *at*: ``(contact id, name, emails)`` per contact (olo.adapters.contacts)."""
    from olo.adapters.contacts import migrate_contacts, populate_contacts_from_crm
    conn = connect(db)
    try:
        migrate_contacts(conn)
        populate_contacts_from_crm(
            [{"contact_id": cid, "display_name": name, "organization_name": "",
              "identifiers": [("email", e) for e in emails]} for cid, name, emails in people],
            conn, source=source, clock=lambda: at, snapshot_mode=snapshot)
    finally:
        conn.close()


PASS = "correct horse battery staple"
DECIDED = "2026-12-14T10:00:00.000000Z"


def decide(db, source: str, signal_id: str, contact_id: str, **kw) -> str:
    """An enrolled operator's identity decision; returns its recorded result."""
    from olo.operator import assign_signal_identity, authorize, enroll, operators
    conn = connect(db)
    try:
        if "ops" not in operators(conn):
            enroll(conn, "ops", PASS, now=DECIDED)
        did = assign_signal_identity(conn, authorize(conn, "ops", PASS, now=DECIDED), source,
                                     signal_id, contact_id, reason="confirmed by phone",
                                     now=DECIDED, **kw)
        return conn.execute("SELECT result FROM operator_decisions WHERE id=?",
                            (did,)).fetchone()[0]
    finally:
        conn.close()


def resolve(db, email: str, contact_id: str) -> None:
    from olo.operator import authorize, enroll, operators, resolve_identifier
    conn = connect(db)
    try:
        if "ops" not in operators(conn):
            enroll(conn, "ops", PASS, now=DECIDED)
        resolve_identifier(conn, authorize(conn, "ops", PASS, now=DECIDED), "email", email,
                           contact_id, reason="the customer confirmed", now=DECIDED)
    finally:
        conn.close()


def dispute(p, email: str, claimant: str) -> None:
    """Another source claims *email* for *claimant*: a recorded, unresolved dispute."""
    conn = connect(p.db)
    try:
        conn.execute("INSERT INTO identifier_conflicts (identifier_type, identifier_value,"
                     " existing_contact_id, new_contact_id, source, detected_at)"
                     " VALUES ('email', ?, ?, ?, 'crm2', 'x')",
                     (email, contact(p, email), claimant))
        conn.commit()
    finally:
        conn.close()


def mentions(obj: object) -> set[str]:
    """Every synthetic address, name and contact id anywhere in *obj*."""
    text = json.dumps(obj, sort_keys=True, default=str)
    found = {e for e in NAMES if e in text} | {n for n in NAMES.values() if n in text}
    return found | set(_CID.findall(text))


def ents(doc: dict) -> set[str]:
    return {t[4:] for t in doc["tags"] if t.startswith("ent:")}


def everyone(p, *emails: str) -> set[str]:
    """The addresses, names and contact ids of these synthetic people."""
    return set(emails) | {NAMES[e] for e in emails} | {contact(p, e) for e in emails}


class Recaller:
    """A Hindsight recall reply fixed by the test (stale or wrong tags included)."""

    def __init__(self, results, source_facts=None):
        self.results, self.source_facts = results, source_facts or {}

    def recall(self, query, **kw):
        return {"results": self.results, "source_facts": self.source_facts}


def item(doc: str, cid: str) -> dict:
    return {"id": f"u-{doc}", "type": "world", "text": "t", "document_id": doc,
            "tags": [f"ent:{cid}"]}


# ── One participant: unchanged ────────────────────────────────────────────────

class TestOneParticipant:
    def test_a_single_counterparty_is_exactly_as_before(self, tmp_path) -> None:
        p = pipeline(tmp_path)
        p.run(mail("m1", sent=True, day=1, to=(ALICE,)))
        alice = contact(p, ALICE)
        assert identity(p, "m1") == ("resolved", alice)
        assert participants(p, "m1") == {ALICE: "to"}
        docs = p.hindsight.docs(p.bank)
        assert set(docs) == {handle("m1")}
        doc = docs[handle("m1")]
        assert ents(doc) == {alice} and doc["observation_scopes"] == [
            [f"ent:{alice}", "ym:*"], [f"ent:{alice}"]]
        assert doc["context"] == f"Email sent · sender: the business · recipient: {NAMES[ALICE]}" \
                                 " · Order"
        assert [e.handle for e in with_conn(p, timeline, alice)] == [handle("m1")]
        opened = with_conn(p, read_scoped, alice, handle("m1"))
        assert opened["verified"] and opened["record"]["payload"]["to"] == [
            {"email": ALICE, "name": NAMES[ALICE]}]

    def test_received_mail_whose_business_address_is_unknown_keeps_its_recipients(
            self, tmp_path) -> None:
        """No sent mail yet, so the business's own address is unknown: its sender is a
        participant; its recipients get no contact (one of them may be the business) but are
        recorded as unknown, not dropped, and the mail is counted in health."""
        p = pipeline(tmp_path)
        p.run(mail("m1", sent=False, day=1, frm=ALICE, to=(OWNER,), cc=(BOB,)))
        assert participants(p, "m1") == {ALICE: "from"}
        assert contacts(p) == {ALICE}
        assert dispositions(p, "m1") == {("from", ALICE): ("participant", contact(p, ALICE)),
                                         ("to", OWNER): ("unknown", ""),
                                         ("cc", BOB): ("unknown", "")}
        assert received_without_business(p) == 1


# ── Several participants ──────────────────────────────────────────────────────

class TestSeveralParticipants:
    def test_to_and_cc_are_each_a_participant_and_no_one_is_asked(self, tmp_path) -> None:
        p = pipeline(tmp_path)
        p.run(mail("m1", sent=True, day=1, to=(ALICE,), cc=(BOB,)))
        alice, bob = contact(p, ALICE), contact(p, BOB)
        assert identity(p, "m1") == ("resolved", None)       # no one counterparty
        assert participants(p, "m1") == {ALICE: "to", BOB: "cc"}
        assert awaiting_operator(p) == NO_ONE_WAITING
        for cid in (alice, bob):
            assert [e.handle for e in with_conn(p, timeline, cid)] == [handle("m1")]
        docs = p.hindsight.docs(p.bank)
        assert set(docs) == {copy(alice, "m1"), copy(bob, "m1")}     # no shared document
        for cid, email, role in ((alice, ALICE, "recipient"), (bob, BOB, "recipient")):
            doc = docs[copy(cid, "m1")]
            assert ents(doc) == {cid}
            assert doc["observation_scopes"] == [[f"ent:{cid}", "ym:*"], [f"ent:{cid}"]]
            assert mentions(doc) == {NAMES[email], cid}, mentions(doc)
            assert doc["context"].startswith(f"Email sent · sender: the business · {role}:")

    def test_a_received_message_names_each_participant_in_its_own_role(self, tmp_path) -> None:
        p = pipeline(tmp_path)
        p.run(mail("m0", sent=True, day=1, to=(DAVE,)),                 # the business's address
              mail("m1", sent=False, day=2, frm=ALICE, to=(OWNER,), cc=(BOB,)))
        alice, bob = contact(p, ALICE), contact(p, BOB)
        assert participants(p, "m1") == {ALICE: "from", BOB: "cc"}
        docs = p.hindsight.docs(p.bank)
        assert docs[copy(alice, "m1")]["context"] == (
            f"Email received · sender: {NAMES[ALICE]} · recipient: the business · Order")
        assert docs[copy(bob, "m1")]["context"] == (
            f"Email received · sender: another party · recipients: the business and "
            f"{NAMES[BOB]} · Order")
        assert OWNER not in contacts(p)

    def test_known_unknown_and_automated_addresses_together(self, tmp_path) -> None:
        p = pipeline(tmp_path)
        p.run(mail("m0", sent=False, day=1, frm=ALICE))
        p.run(mail("m1", sent=True, day=2, to=(ALICE, CAROL, "noreply@x.com")))
        assert participants(p, "m1") == {ALICE: "to", CAROL: "to"}
        assert "noreply@x.com" not in contacts(p)
        assert identity(p, "m1") == ("resolved", None)


# ── Contested identifiers ─────────────────────────────────────────────────────

class TestContested:
    def test_a_contested_address_makes_the_whole_signal_ambiguous(self, tmp_path) -> None:
        p = pipeline(tmp_path)
        p.run(mail("m0", sent=False, day=1, frm=ALICE))
        dispute(p, ALICE, "cid_other00000000000000")
        p.run(mail("m1", sent=True, day=2, to=(ALICE,), cc=(BOB,)))
        status, cid = identity(p, "m1")
        assert (status, cid) == ("ambiguous", None)
        assert ALICE in p.resolution()["c:m1"]["identity_reason"]
        assert participants(p, "m1") == {}
        assert BOB not in contacts(p)                   # no contact created around it
        doc = p.hindsight.docs(p.bank)[handle("m1")]
        assert doc["entities"] == [] and "observation_scopes" not in doc
        assert with_conn(p, timeline, contact(p, ALICE))[-1].handle == handle("m0")

    def test_a_failure_part_way_creates_no_contact_around_the_signal(self, tmp_path,
                                                                     monkeypatch) -> None:
        """F3: the second of two new addresses turns out claimed (as the in-transaction check
        finds when another writer disputed it): the whole settlement rolls back, so the first
        address's new contact is not left behind; the next run settles the signal."""
        from olo.adapters import contacts as contacts_module
        from olo.adapters.contacts import IdentityResolutionError
        p = pipeline(tmp_path)
        real = contacts_module.observed_within
        calls = []

        def second_is_claimed(*a, **k):
            calls.append(a)
            if len(calls) == 2:
                raise IdentityResolutionError("observed_contact: identifier is disputed")
            return real(*a, **k)

        monkeypatch.setattr(contacts_module, "observed_within", second_is_claimed)
        p.run(mail("m1", sent=True, day=1, to=(BOB, DAVE)), projection=False)
        assert len(calls) == 2
        assert contacts(p) == set()                       # no orphan contact for Bob
        assert identity(p, "m1")[0] != "resolved" and participants(p, "m1") == {}
        monkeypatch.setattr(contacts_module, "observed_within", real)
        p.run(projection=False)
        assert participants(p, "m1") == {BOB: "to", DAVE: "to"}

    def test_a_dispute_recorded_first_leaves_the_signal_ambiguous_with_no_contact(
            self, tmp_path) -> None:
        p = pipeline(tmp_path)
        p.run(mail("m0", sent=True, day=1, to=(DAVE,)))
        dispute(p, DAVE, "cid_other00000000000000")
        p.run(mail("m1", sent=True, day=2, to=(BOB, DAVE)))
        assert identity(p, "m1") == ("ambiguous", None)
        assert BOB not in contacts(p) and participants(p, "m1") == {}


# ── Bcc ───────────────────────────────────────────────────────────────────────

class TestBlindCopies:
    @pytest.fixture
    def sent(self, tmp_path):
        p = pipeline(tmp_path)
        p.run(mail("m1", sent=True, day=1, to=(ALICE,), cc=(BOB,), bcc=(CAROL, DAVE),
                   body="Delivery of ORD-1 is confirmed for 2024-04-10."))
        return p

    def test_each_blind_copy_is_a_participant(self, sent) -> None:
        assert participants(sent, "m1") == {ALICE: "to", BOB: "cc", CAROL: "bcc", DAVE: "bcc"}

    def test_the_scoped_original_never_shows_another_participants_bcc(self, sent) -> None:
        p = sent
        hidden = everyone(p, CAROL, DAVE)
        for email in (ALICE, BOB):
            opened = with_conn(p, read_scoped, contact(p, email), handle("m1"))
            assert "bcc" not in opened["record"]["payload"]
            assert not (mentions(opened) & hidden), mentions(opened) & hidden
            assert "Delivery of ORD-1" in opened["content"]
        carol = with_conn(p, read_scoped, contact(p, CAROL), handle("m1"))
        assert carol["record"]["payload"]["bcc"] == [{"email": CAROL, "name": NAMES[CAROL]}]
        assert not (mentions(carol) & everyone(p, DAVE))
        # The immutable original keeps every recipient for the privileged reader.
        full = with_conn(p, read_handle, handle("m1"))
        assert [a["email"] for a in full["record"]["payload"]["bcc"]] == [CAROL, DAVE]
        assert full["verified"] and carol["verified"]

    def test_no_projected_document_discloses_a_blind_copy(self, sent) -> None:
        p = sent
        alice, bob, carol, dave = (contact(p, e) for e in (ALICE, BOB, CAROL, DAVE))
        docs = p.hindsight.docs(p.bank)
        assert set(docs) == {copy(c, "m1") for c in (alice, bob, carol, dave)}
        for cid in (alice, bob):
            assert not (mentions(docs[copy(cid, "m1")]) & everyone(p, CAROL, DAVE))
        assert docs[copy(carol, "m1")]["context"] == (
            f"Email sent · sender: the business · blind-copy recipient: {NAMES[CAROL]} · Order")
        assert mentions(docs[copy(carol, "m1")]) == {NAMES[CAROL], carol}
        assert all(len(ents(d)) == 1 for d in docs.values())

    def test_recall_never_returns_a_blind_copy_to_another_participant(self, sent) -> None:
        p = sent
        alice, carol = contact(p, ALICE), contact(p, CAROL)
        client = Recaller([
            item(copy(alice, "m1"), alice),
            item(copy(carol, "m1"), alice),        # Carol's copy carrying Alice's tag
            item(handle("m1"), alice),             # the shared handle as a document
            {"id": "obs", "type": "observation", "text": "derived", "tags": [f"ent:{alice}"],
             "source_fact_ids": ["f-carol"]},
        ], {"f-carol": {"document_id": copy(carol, "m1")}})
        got = with_conn(p, recall_counterparty, client, p.bank, alice, "delivery?")
        assert [i.document_id for i in got.items] == [copy(alice, "m1")]
        assert got.dropped == 3


# ── Attempts to reach another participant's information ───────────────────────

class TestIsolation:
    def test_another_counterpartys_private_history_stays_theirs(self, tmp_path) -> None:
        p = pipeline(tmp_path)
        p.run(mail("m1", sent=True, day=1, to=(ALICE, BOB)),
              mail("m2", sent=True, day=2, to=(BOB,), body="Bob's private quote: 900."))
        alice, bob = contact(p, ALICE), contact(p, BOB)
        assert [e.handle for e in with_conn(p, timeline, alice)] == [handle("m1")]
        for target in (handle("m2"), copy(bob, "m1"), copy(bob, "m2"), handle("m1") + "x"):
            with pytest.raises(UnknownHandle):
                with_conn(p, read_scoped, alice, target)
        client = Recaller([item(handle("m2"), alice), item(copy(bob, "m1"), alice),
                           item(copy(alice, "m1"), alice)])
        got = with_conn(p, recall_counterparty, client, p.bank, alice, "quote?")
        assert [i.document_id for i in got.items] == [copy(alice, "m1")]

    def test_a_commitment_to_a_participant_may_cite_the_shared_message(self, tmp_path) -> None:
        from olo.memory.business_commitments import CommitmentRefused, record_commitment
        p = pipeline(tmp_path)
        p.run(mail("m0", sent=False, day=1, frm=CAROL),
              mail("m1", sent=True, day=2, to=(ALICE,), cc=(BOB,)))
        kw = dict(promise="deliver ORD-1", status="open", source_handle=handle("m1"),
                  derived_by="test", recorded_at="2026-12-14T09:00:00+00:00")
        conn = connect(p.db)
        try:
            record_commitment(conn, "bc1", contact_id=contact(p, BOB), **kw)
            with pytest.raises(CommitmentRefused):
                record_commitment(conn, "bc2", contact_id=contact(p, CAROL), **kw)
        finally:
            conn.close()


# ── Provider records ──────────────────────────────────────────────────────────

GUESTS = (("alice@customer.example", "accepted"), ("bob@other.example", "accepted"))


def cal_contact(cal, email: str) -> str:
    [(cid,)] = cal.query("SELECT DISTINCT contact_id FROM contact_identifiers"
                         " WHERE identifier_type='email' AND identifier_value=?", (email,))
    return cid


class TestProviderRecords:
    def test_several_outside_attendees_are_recorded_with_none_and_no_handoff(self,
                                                                           tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", guests=GUESTS))
            cal.run()
            rid = cal.record("e1")
            assert holders(cal, rid) == [("scheduled", None)]
            assert processing_state(cal)[0] == NO_ONE_WAITING
            [(sid, status, cid)] = cal.query(
                "SELECT signal_id, identity_status, contact_id FROM signal_resolution")
            assert (status, cid) == ("resolved", None)
            alice, bob = (cal_contact(cal, e) for e, _ in GUESTS)
            conn = connect(cal.db)
            try:
                for me, other in ((alice, "bob@other.example"), (bob, "alice@customer.example")):
                    entry = [e for e in timeline(conn, me) if e.kind.startswith("calendar")]
                    assert [e.handle for e in entry] == [f"sig:{_src(cal)}:{sid}"]
                    opened = read_scoped(conn, me, entry[0].handle)
                    assert other not in json.dumps(opened)        # a guest list may be hidden
                    assert {a["email"] for a in opened["record"]["payload"]["attendees"]} == {
                        CAL_OWNER, dict(zip((alice, bob), (e for e, _ in GUESTS)))[me]}
            finally:
                conn.close()
            docs = cal.hindsight.docs("olo-biz")
            assert not [d for d in docs if d.startswith(f"ledger:{rid}:")]   # no one's record

    def test_a_held_record_is_reassigned_to_none_by_a_revision_with_several(self,
                                                                           tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            rid = cal.record("e1")
            alice = cal_contact(cal, "alice@customer.example")
            cal.put(event("e1", "2027-01-15", updated="2026-11-21T10:00:00.000Z", guests=GUESTS))
            cal.run()
            assert holders(cal, rid) == [("scheduled", alice), ("counterparty_changed", None),
                                         ("scheduled", None)]
            assert processing_state(cal)[0] == NO_ONE_WAITING

    def test_an_operator_established_holder_does_not_keep_a_revision_with_several(
            self, tmp_path) -> None:
        from tests.olo.test_x11_operator_assignment import assign, unowned_record
        with calendar(tmp_path) as cal:
            rid, alice, (_, _, s2) = unowned_record(cal)
            assign(cal, s2, alice)
            assert holders(cal, rid)[-1][1] == alice
            cal.put(event("n1", "2027-01-16", updated="2026-11-25T10:00:00.000Z", guests=GUESTS))
            cal.run()
            assert holders(cal, rid)[-2:] == [("counterparty_changed", None),
                                              ("scheduled", None)]
            assert cal.query("SELECT contact_id FROM provider_records WHERE id=?",
                             (rid,)) == [("",)]

    def test_an_operator_decision_with_other_participants_changes_no_record(
            self, tmp_path) -> None:
        from tests.olo.test_x11_operator_assignment import assign
        with calendar(tmp_path) as cal:
            cal.put(event("e0", "2027-01-14", updated="2026-11-19T10:00:00.000Z",
                          guests=GUESTS[:1]))
            cal.put(event("e9", "2027-01-14", updated="2026-11-19T10:00:00.000Z",
                          guests=(("carol@third.example", "accepted"),)))
            cal.run()
            alice = cal_contact(cal, "alice@customer.example")
            carol = cal_contact(cal, "carol@third.example")
            conn = connect(cal.db)
            conn.execute("INSERT INTO identifier_conflicts (identifier_type, identifier_value,"
                         " existing_contact_id, new_contact_id, source, detected_at)"
                         " VALUES ('email', 'alice@customer.example', ?, ?, 'crm2', 'x')",
                         (alice, carol))
            conn.commit()
            conn.close()
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", guests=GUESTS))
            cal.run()
            [(sid, status)] = cal.query(
                "SELECT sr.signal_id, sr.identity_status FROM signal_resolution sr JOIN signals s"
                " ON s.external_id=sr.signal_id WHERE json_extract(s.payload,'$.event_id')='e1'")
            assert status == "ambiguous"
            assert "several outside participants" in assign(cal, sid, alice)
            cal.run()
            assert holders(cal, cal.record("e1")) == [("scheduled", None)]
            assert cal.query("SELECT identity_status, contact_id FROM signal_resolution"
                             " WHERE signal_id=?", (sid,)) == [("resolved", None)]


def _src(cal) -> str:
    [(src,)] = cal.query("SELECT DISTINCT source FROM signal_resolution")
    return src


# ── Migration of identities settled under the one-counterparty rule ───────────

def _as_before_decision_a(p, rows: dict[str, tuple]) -> None:
    """Rewrite signal_resolution as the one-counterparty rule left it: no participant set and
    no recorded dispositions, each row's status and single contact as given."""
    conn = connect(p.db)
    try:
        conn.execute("DELETE FROM signal_participants")
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='signal_addresses'").fetchone():
            conn.execute("DELETE FROM signal_addresses")
        conn.execute("UPDATE signal_resolution SET participants_rule=NULL")
        for sid, (status, cid, reason) in rows.items():
            conn.execute("UPDATE signal_resolution SET identity_status=?, contact_id=?,"
                         " identity_reason=? WHERE signal_id=?", (status, cid, reason, sid))
        conn.commit()
    finally:
        conn.close()


def _project(p) -> dict:
    """The projection stage alone, as it ran before any migration."""
    cfg = ProjectionConfig(client=p.hindsight, bank_id=p.bank, usage_guard=Guard(),
                           limits=ProjectionLimits(), await_commitment=False)
    return with_conn(p, run_projection_stage, SOURCE, cfg,
                     lambda: datetime(2026, 12, 14, 12, tzinfo=UTC))


class TestMigration:
    def _legacy(self, tmp_path):
        """A business whose identities and memory were settled under the one-counterparty
        rule: m1 (one recipient) Alice's; m2 (To Alice, Cc Bob) Alice's alone, the Cc never
        read; m3 (two recipients) ambiguous."""
        p = pipeline(tmp_path)
        p.run(mail("m1", sent=True, day=1, to=(ALICE,)),
              mail("m2", sent=True, day=2, to=(ALICE,), cc=(BOB,)),
              mail("m3", sent=True, day=3, to=(ALICE, BOB)), projection=False)
        alice = contact(p, ALICE)
        _as_before_decision_a(p, {
            "c:m1": ("resolved", alice, None), "c:m2": ("resolved", alice, None),
            "c:m3": ("ambiguous", None, f"2 distinct plausible customers: {ALICE}, {BOB}")})
        _project(p)
        assert set(p.hindsight.docs(p.bank)) == {handle("m1"), handle("m2"), handle("m3")}
        assert ents(p.hindsight.docs(p.bank)[handle("m2")]) == {alice}
        return p, alice, contact(p, BOB)

    def test_settled_identities_are_restated_and_superseded_memory_retired(self,
                                                                          tmp_path) -> None:
        p, alice, bob = self._legacy(tmp_path)
        retained_m1 = sum(1 for i in p.hindsight.retained[p.bank]
                          if i["document_id"] == handle("m1"))
        # Migration first, projection not yet run: the superseded document is already no one's.
        p.run(projection=False)
        assert identity(p, "m1") == ("resolved", alice)
        assert participants(p, "m2") == {ALICE: "to", BOB: "cc"}
        assert identity(p, "m2") == ("resolved", None)
        assert identity(p, "m3") == ("resolved", None)                    # no longer ambiguous
        assert participants(p, "m3") == {ALICE: "to", BOB: "to"}
        got = with_conn(p, recall_counterparty,
                        Recaller([item(handle("m2"), alice), item(handle("m1"), alice)]),
                        p.bank, alice, "orders?")
        assert [i.document_id for i in got.items] == [handle("m1")] and got.dropped == 1
        # The projection retires it and gives each participant their own copy.
        p.run()
        docs = p.hindsight.docs(p.bank)
        assert set(docs) == {handle("m1"), copy(alice, "m2"), copy(bob, "m2"),
                             copy(alice, "m3"), copy(bob, "m3")}
        assert {d for _, d in p.hindsight.deleted} == {handle("m2"), handle("m3")}
        assert sum(1 for i in p.hindsight.retained[p.bank]
                   if i["document_id"] == handle("m1")) == retained_m1   # unchanged, not resent
        assert [e.handle for e in with_conn(p, timeline, bob)] == [handle("m2"), handle("m3")]

    def test_a_second_run_changes_nothing(self, tmp_path) -> None:
        p, _, _ = self._legacy(tmp_path)
        p.run()
        before = (p.resolution(), with_conn(p, lambda c: c.execute(
            "SELECT * FROM signal_participants ORDER BY signal_id, contact_id").fetchall()),
            len(p.hindsight.retained[p.bank]), len(p.hindsight.deleted), contacts(p))
        p.run()
        after = (p.resolution(), with_conn(p, lambda c: c.execute(
            "SELECT * FROM signal_participants ORDER BY signal_id, contact_id").fetchall()),
            len(p.hindsight.retained[p.bank]), len(p.hindsight.deleted), contacts(p))
        assert [tuple(r) for r in before[1]] == [tuple(r) for r in after[1]]
        assert before[0] == after[0] and before[2:] == after[2:]

    def test_a_failed_restatement_is_left_as_it_was_and_retried(self, tmp_path,
                                                                monkeypatch) -> None:
        """D1: a write that fails inside one row's restatement rolls that row back and leaves
        it as it was; the other rows are restated and the run goes on to ingest and settle new
        mail; the next run retries the row."""
        from olo import participants as participants_module
        p, _, _ = self._legacy(tmp_path)
        real = participants_module.record_participants

        def unavailable_for_m3(conn, source, signal_id, found):
            if signal_id == "c:m3":
                raise sqlite3.OperationalError("database is locked")
            return real(conn, source, signal_id, found)

        monkeypatch.setattr(participants_module, "record_participants", unavailable_for_m3)
        p.run(mail("m4", sent=True, day=4, to=(CAROL,)), projection=False)
        assert p.resolution()["c:m3"]["participants_rule"] is None      # left as it was
        assert identity(p, "m3") == ("ambiguous", None)
        assert participants(p, "m2") == {ALICE: "to", BOB: "cc"}         # the others restated
        assert participants(p, "m4") == {CAROL: "to"}                    # and the run went on
        monkeypatch.setattr(participants_module, "record_participants", real)
        p.run(projection=False)
        assert participants(p, "m3") == {ALICE: "to", BOB: "to"}

    def test_an_operators_decision_stands_when_restated(self, tmp_path) -> None:
        """m3 was settled on Alice by an operator; her address is now in dispute, so resolving
        it again would make it ambiguous — the decision stands, Bob joins as a participant."""
        p, alice, _ = self._legacy(tmp_path)
        dispute(p, ALICE, "cid_other00000000000000")
        conn = connect(p.db)
        try:
            from olo.operator import migrate as migrate_operator
            migrate_operator(conn)
            conn.execute("INSERT INTO operator_decisions (decided_at, actor, subject_kind,"
                         " subject, decision, target, reason, result) VALUES (?,?,?,?,?,?,?,?)",
                         ("2026-12-01T00:00:00Z", "ops", "signal_identity", f"{SOURCE}/c:m3",
                          "assign", alice, "confirmed by phone", "applied"))
            conn.execute("UPDATE signal_resolution SET identity_status='resolved', contact_id=?,"
                         " identity_reason='operator ops (decision 1): confirmed by phone'"
                         " WHERE signal_id='c:m3'", (alice,))
            conn.commit()
        finally:
            conn.close()
        p.run(projection=False)
        assert identity(p, "m3") == ("resolved", None)
        assert participants(p, "m3") == {ALICE: "to", BOB: "to"}
        assert p.resolution()["c:m3"]["identity_reason"].startswith("operator ops")


# ── Received mail (Fable ruling 1: dispositions, creation evidence, re-settlement) ──

class TestReceivedMail:
    def test_known_recipients_resolve_when_the_business_was_blind_copied(self, tmp_path) -> None:
        """The business is on no visible header (a blind copy): known co-recipients are still
        participants, the sender is created, and the unknown recipient is kept, not dropped."""
        p = pipeline(tmp_path)
        p.run(mail("m0", sent=True, day=1, to=(ALICE, BOB)))
        p.run(mail("m1", sent=False, day=2, frm=CAROL, to=(ALICE, DAVE), cc=(BOB,)))
        assert participants(p, "m1") == {CAROL: "from", ALICE: "to", BOB: "cc"}
        assert DAVE not in contacts(p)
        assert dispositions(p, "m1")[("to", DAVE)] == ("unknown", "")
        assert received_without_business(p) == 1          # a missing alias would show here

    def test_a_business_address_learned_later_settles_the_earlier_mail_again(self,
                                                                            tmp_path) -> None:
        p = pipeline(tmp_path)
        p.run(mail("m1", sent=False, day=1, frm=ALICE, to=(OWNER,), cc=(BOB,)))
        alice = contact(p, ALICE)
        assert participants(p, "m1") == {ALICE: "from"}
        assert set(p.hindsight.docs(p.bank)) == {handle("m1")}
        # The business's own address becomes known from its sent mail: m1's recipients
        # include it, so its co-recipient now has sound evidence.
        p.run(mail("m2", sent=True, day=2, to=(CAROL,)))
        bob = contact(p, BOB)
        assert participants(p, "m1") == {ALICE: "from", BOB: "cc"}       # Alice kept
        assert dispositions(p, "m1")[("to", OWNER)] == ("own", "")
        assert received_without_business(p) == 0
        assert set(p.hindsight.docs(p.bank)) >= {copy(alice, "m1"), copy(bob, "m1")}
        assert handle("m1") not in p.hindsight.docs(p.bank)            # superseded, retired
        assert [e.handle for e in with_conn(p, timeline, bob)] == [handle("m1")]
        before = (p.resolution(), contacts(p), len(p.hindsight.retained[p.bank]))
        p.run()
        assert (p.resolution(), contacts(p), len(p.hindsight.retained[p.bank])) == before

    def test_an_alias_established_later_settles_the_mail_it_received(self, tmp_path) -> None:
        alias = "desk@biz.example"
        p = pipeline(tmp_path)
        p.run(mail("m0", sent=True, day=1, to=(CAROL,)),
              mail("m1", sent=False, day=2, frm=ALICE, to=(alias,), cc=(BOB,)))
        assert participants(p, "m1") == {ALICE: "from"} and BOB not in contacts(p)
        p.run(own_identifiers=frozenset({("email", alias)}))
        assert participants(p, "m1") == {ALICE: "from", BOB: "cc"}
        assert alias not in contacts(p)
        assert dispositions(p, "m1")[("to", alias)] == ("own", "")
        assert received_without_business(p) == 0

    def test_the_business_in_both_from_and_to_still_counts_as_a_recipient(self,
                                                                         tmp_path) -> None:
        """D2: a received copy of the business's own note, To itself and Cc Bob."""
        p = pipeline(tmp_path)
        p.run(mail("m0", sent=True, day=1, to=(CAROL,)),
              mail("m1", sent=False, day=2, frm=OWNER, to=(OWNER,), cc=(BOB,)))
        assert participants(p, "m1") == {BOB: "cc"}


# ── Operator settlement, one contested address at a time (Fable ruling 2) ─────

class TestOperatorSettlement:
    @pytest.fixture
    def two_disputes(self, tmp_path):
        """m1: To Alice and Bob, both addresses in dispute with Carol, Cc Dave (unknown)."""
        p = pipeline(tmp_path)
        p.run(mail("m0", sent=True, day=1, to=(ALICE, BOB, CAROL)))
        carol = contact(p, CAROL)
        dispute(p, ALICE, carol)
        dispute(p, BOB, carol)
        p.run(mail("m1", sent=True, day=2, to=(ALICE, BOB), cc=(DAVE,)))
        assert identity(p, "m1") == ("ambiguous", None)
        return p

    def test_a_signal_stays_ambiguous_until_every_contested_address_is_decided(
            self, two_disputes) -> None:
        """F4: deciding Alice's address leaves Bob's contested; nothing is resolved, no one
        sees the signal, and no contact is created around it.  The partial decision survives
        later runs; the last decision settles the signal under the ordinary rule."""
        p = two_disputes
        alice, bob = contact(p, ALICE), contact(p, BOB)
        result = decide(p.db, SOURCE, "c:m1", alice)
        assert result.startswith("applied") and BOB in result
        assert identity(p, "m1") == ("ambiguous", None)
        assert participants(p, "m1") == {} and DAVE not in contacts(p)
        assert handle("m1") not in {e.handle for e in with_conn(p, timeline, alice)}
        assert BOB in p.resolution()["c:m1"]["identity_reason"]
        assert ALICE not in p.resolution()["c:m1"]["identity_reason"]
        p.run()                                           # a retry changes neither
        assert identity(p, "m1") == ("ambiguous", None)
        assert dispositions(p, "m1")[("to", ALICE)] == ("participant", alice)   # decided
        assert dispositions(p, "m1")[("to", BOB)] == ("contested", "")
        assert awaiting_operator(p)["identity_ambiguous"] == 1
        decide(p.db, SOURCE, "c:m1", bob)
        assert identity(p, "m1") == ("resolved", None)
        assert participants(p, "m1") == {ALICE: "to", BOB: "to", DAVE: "cc"}
        assert dispositions(p, "m1")[("to", BOB)] == ("participant", bob)

    def test_a_claimant_of_several_contested_addresses_must_name_one(self, two_disputes) -> None:
        from olo.ledger import AuthorizationError
        p = two_disputes
        carol = contact(p, CAROL)
        with pytest.raises(AuthorizationError, match="name the address"):
            decide(p.db, SOURCE, "c:m1", carol)
        decide(p.db, SOURCE, "c:m1", carol, address=ALICE)
        with pytest.raises(AuthorizationError, match="not a claimant"):
            decide(p.db, SOURCE, "c:m1", contact(p, ALICE), address=ALICE)   # decided
        decide(p.db, SOURCE, "c:m1", contact(p, BOB))
        assert identity(p, "m1") == ("resolved", None)
        found = with_conn(p, lambda c: {r[0]: r[1] for r in c.execute(
            "SELECT contact_id, role FROM signal_participants WHERE signal_id='c:m1'")})
        assert found[carol] == "to" and found[contact(p, BOB)] == "to"

    def test_resolving_the_dispute_settles_the_signals_it_held(self, two_disputes) -> None:
        """A resolved dispute settles its signals for the contact the operator chose, even
        though another contact held the address first (the resolved-dispute exception)."""
        p = two_disputes
        alice, carol = contact(p, ALICE), contact(p, CAROL)
        resolve(p.db, ALICE, carol)
        p.run()
        assert identity(p, "m1") == ("ambiguous", None)   # Bob's address is still contested
        resolve(p.db, BOB, contact(p, BOB))
        p.run()
        assert identity(p, "m1") == ("resolved", None)
        assert handle("m1") in {e.handle for e in with_conn(p, timeline, carol)}
        assert handle("m1") not in {e.handle for e in with_conn(p, timeline, alice)}
        # Alice's own earlier mail stays hers: a settled association is permanent.
        assert handle("m0") in {e.handle for e in with_conn(p, timeline, alice)}
        assert dispositions(p, "m1")[("to", ALICE)] == ("participant", carol)

    @pytest.fixture
    def one_dispute(self, tmp_path):
        """m1: To Alice (in dispute with Carol), Cc Dave (unknown: no contact is created
        around an ambiguous signal).  Then two sources claim Dave's address."""
        p = pipeline(tmp_path)
        p.run(mail("m0", sent=True, day=1, to=(ALICE, CAROL)))
        dispute(p, ALICE, contact(p, CAROL))
        p.run(mail("m1", sent=True, day=2, to=(ALICE,), cc=(DAVE,)))
        assert identity(p, "m1") == ("ambiguous", None)
        assert dispositions(p, "m1")[("cc", DAVE)] == ("unknown", "")
        crm(p.db, "crm1", datetime(2024, 3, 5, tzinfo=UTC),
            ("cid_dave00000000000000", NAMES[DAVE], (DAVE,)))
        crm(p.db, "crm2", datetime(2024, 3, 6, tzinfo=UTC),
            ("cid_eve000000000000000", "Eve", (DAVE,)))
        return p

    def _settled_in_turn(self, p) -> None:
        from olo.participants import contested_addresses
        alice, dave = contact(p, ALICE), "cid_dave00000000000000"
        for _ in range(2):                                    # a retry keeps both
            assert dispositions(p, "m1")[("cc", DAVE)] == ("contested", "")
            assert with_conn(p, contested_addresses, SOURCE, "c:m1") == [DAVE]
            assert identity(p, "m1") == ("ambiguous", None) and participants(p, "m1") == {}
            assert handle("m1") not in {e.handle for e in with_conn(p, timeline, alice)}
            p.run()
        assert dispositions(p, "m1")[("to", ALICE)] == ("participant", alice)    # decided
        assert decide(p.db, SOURCE, "c:m1", dave).startswith("applied")
        assert identity(p, "m1") == ("resolved", None)
        assert participants(p, "m1") == {ALICE: "to", DAVE: "cc"}

    def test_an_address_contested_after_the_signal_was_ambiguous_is_decided_in_turn(
            self, one_dispute) -> None:
        """N2: deciding Alice's address finds Dave's contested since; the decision is kept,
        Dave's address recorded contested and listed, nothing settled — then Dave's own
        decision settles the signal (no deadlock)."""
        p = one_dispute
        result = decide(p.db, SOURCE, "c:m1", contact(p, ALICE))
        assert result.startswith("applied") and DAVE in result
        assert DAVE in p.resolution()["c:m1"]["identity_reason"]
        self._settled_in_turn(p)

    def test_resettlement_records_an_address_contested_on_an_ambiguous_signal(
            self, one_dispute) -> None:
        p = one_dispute
        p.run()
        assert dispositions(p, "m1")[("cc", DAVE)] == ("contested", "")
        decide(p.db, SOURCE, "c:m1", contact(p, ALICE))
        self._settled_in_turn(p)

    def test_a_later_dispute_does_not_refuse_a_decision_on_an_unresolved_signal(
            self, tmp_path) -> None:
        """M1: an unresolved signal settled before participants is settled, so an address on it
        disputed since stays unknown; the operator's decision is applied, not refused."""
        p = pipeline(tmp_path)
        carol = "cid_ca401000000000000000"
        crm(p.db, "crm1", AT, (carol, "Carol", (CAROL, DAVE)))
        crm(p.db, "crm1", datetime(2024, 2, 2, tzinfo=UTC),
            (carol, "Carol", ("carol@elsewhere.example",)), snapshot=True)
        p.run(mail("m2", sent=True, day=3, to=(CAROL,), cc=(DAVE,)))
        assert identity(p, "m2")[0] == "unresolved"
        _as_before_decision_a(p, {"c:m2": ("unresolved", None, None)})
        mallory = "cid_ma1100000000000000"
        crm(p.db, "crm2", datetime(2024, 3, 5, tzinfo=UTC), (mallory, "Mallory", (CAROL,)))
        crm(p.db, "crm3", datetime(2024, 3, 5, tzinfo=UTC),
            ("cid_dave00000000000000", NAMES[DAVE], (DAVE,)))
        crm(p.db, "crm4", datetime(2024, 3, 6, tzinfo=UTC), ("cid_eve000000000000000", "Eve", (DAVE,)))
        assert decide(p.db, SOURCE, "c:m2", mallory).startswith("applied")
        assert identity(p, "m2")[0] == "resolved"
        assert dispositions(p, "m2")[("cc", DAVE)] == ("unknown", "")
        assert dispositions(p, "m2")[("to", CAROL)] == ("unknown", "")      # the date rule


# ── Historical associations (Fable clarification 2) ───────────────────────────

AT = datetime(2024, 2, 1, tzinfo=UTC)


class TestHistoricalAssociations:
    def test_a_revoked_identifier_never_shows_its_former_holder_anothers_blind_copy(
            self, tmp_path) -> None:
        """F2: desk@ was Alice's and is now Bob's; on mail To Alice, Bcc desk@, Alice is never
        shown the blind copy."""
        desk = "desk@acme.example"
        p = pipeline(tmp_path)
        crm(p.db, "crm1", AT, ("cid_alice0000000000000", NAMES[ALICE], (ALICE, desk)))
        crm(p.db, "crm1", datetime(2024, 2, 2, tzinfo=UTC),
            ("cid_alice0000000000000", NAMES[ALICE], (ALICE,)), snapshot=True)
        crm(p.db, "crm2", datetime(2024, 2, 3, tzinfo=UTC),
            ("cid_bob000000000000000", NAMES[BOB], (desk,)))
        p.run(mail("m1", sent=True, day=1, to=(ALICE,), bcc=(desk,)))
        opened = with_conn(p, read_scoped, "cid_alice0000000000000", handle("m1"))
        assert "bcc" not in opened["record"]["payload"]
        assert desk not in json.dumps(opened)
        bob = with_conn(p, read_scoped, "cid_bob000000000000000", handle("m1"))
        assert bob["record"]["payload"]["bcc"] == [{"email": desk, "name": ""}]

    def test_reassigning_an_address_never_repoints_what_was_settled(self, tmp_path) -> None:
        """Carol's blind copy stays Carol's after her address is given to Mallory: Mallory
        cannot open it, Alice never sees it, and settling again changes nothing."""
        mallory = "cid_mallory00000000000"
        p = pipeline(tmp_path)
        crm(p.db, "crm1", AT, ("cid_carol0000000000000", NAMES[CAROL], (CAROL,)))
        p.run(mail("m1", sent=True, day=1, to=(ALICE,), bcc=(CAROL,)))
        settled = with_conn(p, lambda c: sorted(map(tuple, c.execute(
            "SELECT contact_id, role FROM signal_participants WHERE signal_id='c:m1'"))))
        crm(p.db, "crm1", datetime(2024, 3, 5, tzinfo=UTC),
            ("cid_carol0000000000000", NAMES[CAROL], ("carol@new.example",)), snapshot=True)
        crm(p.db, "crm2", datetime(2024, 3, 6, tzinfo=UTC), (mallory, "Mallory", (CAROL,)))
        p.run()
        carol = with_conn(p, read_scoped, "cid_carol0000000000000", handle("m1"))
        assert carol["record"]["payload"]["bcc"] == [{"email": CAROL, "name": NAMES[CAROL]}]
        with pytest.raises(UnknownHandle):
            with_conn(p, read_scoped, mallory, handle("m1"))
        assert "bcc" not in with_conn(p, read_scoped, contact(p, ALICE), handle("m1"))[
            "record"]["payload"]
        assert with_conn(p, lambda c: sorted(map(tuple, c.execute(
            "SELECT contact_id, role FROM signal_participants WHERE signal_id='c:m1'")))) == settled
        assert dispositions(p, "m1")[("bcc", CAROL)] == ("participant", "cid_carol0000000000000")

    def test_a_previously_held_address_carries_no_history_to_its_new_holder(self,
                                                                           tmp_path) -> None:
        """Mail carrying Carol's former address before Mallory acquired it stays unknown;
        mail after is Mallory's.  An address no contact ever held settles all its mail to the
        contact that acquires it."""
        mallory = "cid_mallory00000000000"
        p = pipeline(tmp_path)
        crm(p.db, "crm1", AT, ("cid_carol0000000000000", NAMES[CAROL], (CAROL,)))
        p.run(mail("m1", sent=True, day=1, to=(CAROL,)))
        crm(p.db, "crm1", datetime(2024, 3, 2, tzinfo=UTC),
            ("cid_carol0000000000000", NAMES[CAROL], ("carol@new.example",)), snapshot=True)
        p.run(mail("m2", sent=True, day=3, to=(ALICE,), cc=(CAROL,)),
              mail("m4", sent=False, day=4, frm=ALICE, to=(DAVE,)))   # the business: a Bcc
        holders_now = with_conn(p, lambda c: c.execute(
            "SELECT COUNT(*) FROM contact_identifiers WHERE identifier_value=?"
            " AND revoked_at IS NULL", (CAROL,)).fetchone()[0])
        assert holders_now == 0 and DAVE not in contacts(p)   # no contact for a former address
        crm(p.db, "crm2", datetime(2024, 3, 5, tzinfo=UTC), (mallory, "Mallory", (CAROL,)))
        crm(p.db, "crm2", datetime(2024, 3, 20, tzinfo=UTC),
            ("cid_dave00000000000000", NAMES[DAVE], (DAVE,)))
        p.run(mail("m3", sent=True, day=8, to=(CAROL,)))
        assert [e.handle for e in with_conn(p, timeline, mallory)] == [handle("m3")]
        assert [e.handle for e in with_conn(p, timeline, "cid_carol0000000000000")] == [
            handle("m1")]
        for h in (handle("m1"), handle("m2")):
            with pytest.raises(UnknownHandle):
                with_conn(p, read_scoped, mallory, h)
        assert participants(p, "m4") == {ALICE: "from", DAVE: "to"}       # never held before
        assert dispositions(p, "m2")[("cc", CAROL)] == ("unknown", "")


# ── Calendar attendees (Fable ruling 3) and amendment A3 (ruling 4) ───────────

class TestCalendarAttendees:
    def test_no_projected_copy_names_another_attendee(self, tmp_path) -> None:
        """F1: each participant's projected copy of an event names the organiser, the business
        and that participant only."""
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", guests=GUESTS))
            cal.run()
            alice, bob = (cal_contact(cal, e) for e, _ in GUESTS)
            docs = {d: v for d, v in cal.hindsight.docs("olo-biz").items()
                    if d.startswith("sigfor:")}
            assert {d.split(":")[1] for d in docs} == {alice, bob}
            for d, v in docs.items():
                mine = "alice@customer.example" if d.split(":")[1] == alice else \
                    "bob@other.example"
                other = ({e for e, _ in GUESTS} - {mine}).pop()
                assert other not in json.dumps(v) and mine in v["content"]
                assert v["metadata"]["render_version"] == "2"

    def test_an_event_with_no_participant_shows_no_outside_attendee(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("e0", "2027-01-14", updated="2026-11-19T10:00:00.000Z",
                          guests=GUESTS[:1]))
            cal.run()
            conn = connect(cal.db)
            conn.execute("INSERT INTO identifier_conflicts (identifier_type, identifier_value,"
                         " existing_contact_id, new_contact_id, source, detected_at)"
                         " VALUES ('email', 'alice@customer.example', ?, 'cid_x', 'crm2', 'x')",
                         (cal_contact(cal, "alice@customer.example"),))
            conn.commit()
            conn.close()
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", guests=GUESTS))
            cal.run()
            [(sid,)] = cal.query("SELECT sr.signal_id FROM signal_resolution sr JOIN signals s"
                                 " ON s.external_id=sr.signal_id WHERE sr.identity_status="
                                 "'ambiguous'")
            doc = cal.hindsight.docs("olo-biz")[f"sig:{_src(cal)}:{sid}"]
            assert not ({e for e, _ in GUESTS} & set(re.findall(r"[\w.]+@[\w.]+",
                                                                  json.dumps(doc))))

    def test_a_revoked_identifier_never_shows_its_former_holder_another_attendee(
            self, tmp_path) -> None:
        """F2 for Calendar: desk@ was Alice's and is now Bob's; Alice's view of an event with
        both never names it."""
        desk = "desk@acme.example"
        with calendar(tmp_path) as cal:
            cal.put(event("e0", "2027-01-14", updated="2026-11-19T10:00:00.000Z"))
            cal.run()
            alice = cal_contact(cal, "alice@customer.example")
            at = datetime(2026, 10, 1, tzinfo=UTC)
            crm(cal.db, "crm1", at, (alice, "Alice", ("alice@customer.example", desk)))
            crm(cal.db, "crm1", datetime(2026, 10, 2, tzinfo=UTC),
                (alice, "Alice", ("alice@customer.example",)), snapshot=True)
            crm(cal.db, "crm2", datetime(2026, 10, 3, tzinfo=UTC),
                ("cid_bob000000000000000", "Bob", (desk,)))
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                          guests=(("alice@customer.example", "accepted"), (desk, "accepted"))))
            cal.run()
            [(sid,)] = cal.query("SELECT s.external_id FROM signals s WHERE"
                                 " json_extract(s.payload,'$.event_id')='e1'")
            conn = connect(cal.db)
            try:
                opened = read_scoped(conn, alice, f"sig:{_src(cal)}:{sid}")
            finally:
                conn.close()
            assert desk not in json.dumps(opened)

    def test_an_operator_decision_on_a_revision_naming_an_outside_party_sets_no_owner(
            self, tmp_path) -> None:
        """Amendment A3 narrowed (Fable ruling 4): only a revision naming no outside party lets
        an operator's decision establish ownership.  Here the newest revision names an address
        another contact once held, so it is unknown and the record has no counterparty."""
        from tests.olo.test_x11_operator_assignment import assign
        gone = "gone@third.example"
        with calendar(tmp_path) as cal:
            crm(cal.db, "crm1", datetime(2026, 10, 1, tzinfo=UTC),
                ("cid_carol0000000000000", "Carol", (gone,)))
            crm(cal.db, "crm1", datetime(2026, 10, 2, tzinfo=UTC),
                ("cid_carol0000000000000", "Carol", ("carol@third.example",)), snapshot=True)
            cal.put(event("n1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            rid, alice = cal.record("n1"), cal_contact(cal, "alice@customer.example")
            cal.put(event("n1", "2027-01-16", updated="2026-11-21T10:00:00.000Z",
                          guests=((gone, "accepted"),)))
            cal.run()
            assert cal.query("SELECT contact_id FROM provider_records WHERE id=?",
                             (rid,)) == [("",)]
            [(sid,)] = cal.query("SELECT s.external_id FROM signals s WHERE"
                                 " json_extract(s.payload,'$.updated')='2026-11-21T10:00:00.000Z'")
            assert "names an outside party" in assign(cal, sid, alice)
            assert cal.query("SELECT contact_id FROM provider_records WHERE id=?",
                             (rid,)) == [("",)]


# ── Recall admits only the confirmed current rendering (D4) ───────────────────

class TestRecallFreshness:
    def test_a_rendering_not_yet_confirmed_is_never_recalled(self, tmp_path) -> None:
        """The same document id, rendered anew (the contact's name changed): until the new copy
        is confirmed — a failed projection included — the server's older copy is not
        recalled; once it is, it is."""
        p = pipeline(tmp_path)
        alice = "cid_alice0000000000000"
        crm(p.db, "crm1", AT, (alice, NAMES[ALICE], (ALICE,)))
        p.run(mail("m1", sent=True, day=1, to=(ALICE,)))

        def recalled() -> list:
            got = with_conn(p, recall_counterparty, Recaller([item(handle("m1"), alice)]),
                            p.bank, alice, "order?")
            return [i.document_id for i in got.items]

        assert recalled() == [handle("m1")]
        crm(p.db, "crm1", datetime(2024, 3, 9, tzinfo=UTC), (alice, "Alice Able-Baker", (ALICE,)))
        assert recalled() == []                                # stale under the same id
        p.hindsight.next_status = "failed"
        p.run()
        assert recalled() == []                                # still not confirmed
        p.hindsight.next_status = "completed"
        p.run()
        assert recalled() == [handle("m1")]

    def test_a_superseded_copy_whose_retirement_failed_is_never_recalled(
            self, tmp_path, monkeypatch) -> None:
        from olo.hindsight.client import HindsightAPIError
        p = pipeline(tmp_path)
        p.run(mail("m1", sent=False, day=1, frm=ALICE, to=(OWNER,), cc=(BOB,)))
        alice = contact(p, ALICE)

        def down(document_id, bank_id=None):
            raise HindsightAPIError("unavailable", status_code=503)

        monkeypatch.setattr(p.hindsight, "delete_document", down)
        p.run(mail("m2", sent=True, day=2, to=(CAROL,)))       # m1 gains Bob: sig: superseded
        assert handle("m1") in p.hindsight.docs(p.bank)       # retirement failed
        got = with_conn(p, recall_counterparty,
                        Recaller([item(handle("m1"), alice), item(copy(alice, "m1"), alice)]),
                        p.bank, alice, "order?")
        assert [i.document_id for i in got.items] == [copy(alice, "m1")]


# ── Final rulings (Fable, X2 final remediation) ───────────────────────────────

#: Carol's contact id, hex like a minted one (the isolation check reads contact ids by pattern).
CAROL_ID = "cid_ca401000000000000000"


def versions_of(cal, rid: str) -> list[tuple]:
    """``(change, counterparty, slot date, late)`` of each version, in version order."""
    from olo.ledger import get_all_versions, version_view
    conn = connect(cal.db)
    try:
        return [(v["change"], v["contact_id"], v["slot_date"], v["late"])
                for v in version_view(get_all_versions(conn, rid))]
    finally:
        conn.close()


def handle_of(cal, rid: str, contact_id: str, slot_date: str) -> str:
    """The ledger handle of *contact_id*'s state version of *rid* at *slot_date*."""
    from olo.ledger import get_all_versions
    conn = connect(cal.db)
    try:
        [n] = [v["version"] for v in get_all_versions(conn, rid)
               if v["contact_id"] == contact_id and v["slot_date"] == slot_date
               and v["change"] != "counterparty_changed"]
    finally:
        conn.close()
    return f"ledger:{rid}:v{n}"


def _without_the_business(ev: dict) -> dict:
    """The event as seen on a calendar the business is not on (no attendee is its own)."""
    return {**ev, "attendees": [a for a in ev["attendees"] if not a.get("self")]}


def _previously_held(db, email: str, at: datetime) -> None:
    """Carol held *email* and lost it: CRM sync at *at*, then a snapshot without it."""
    crm(db, "crm1", at, (CAROL_ID, "Carol", (email,)))
    crm(db, "crm1", at.replace(day=at.day + 1),
        (CAROL_ID, "Carol", ("carol@elsewhere.example",)), snapshot=True)


def _given_back(db, email: str, at: datetime) -> None:
    """Carol's CRM entry names *email* again (a verified source re-activates it)."""
    crm(db, "crm1", at, (CAROL_ID, "Carol", (email,)), snapshot=True)


class TestFirstSettlementOnly:
    def test_a_later_dispute_suspends_nothing_and_closes_under_the_date_rule(
            self, tmp_path) -> None:
        """Ruling 1: a settled signal is never made ambiguous — resolved or unresolved.  The
        newly contested address stays unsettled while the dispute is open, and when it closes
        it is settled under the date rule, without the resolved-dispute exception."""
        p = pipeline(tmp_path)
        alice = "cid_alice0000000000000"
        crm(p.db, "crm1", AT, (alice, NAMES[ALICE], (ALICE,)))
        p.run(mail("m1", sent=False, day=1, frm=ALICE, to=(DAVE,)),          # the business: Bcc
              mail("m2", sent=False, day=2, frm="noreply@shop.example", to=(DAVE,)))
        assert identity(p, "m1") == ("resolved", alice) and identity(p, "m2")[0] == "unresolved"
        crm(p.db, "crm1", datetime(2024, 3, 5, tzinfo=UTC),
            ("cid_dave00000000000000", NAMES[DAVE], (DAVE,)))
        crm(p.db, "crm2", datetime(2024, 3, 6, tzinfo=UTC),
            ("cid_eve000000000000000", "Eve", (DAVE,)))                       # a dispute
        p.run()
        assert identity(p, "m2")[0] == "unresolved"                 # never made ambiguous
        assert identity(p, "m1") == ("resolved", alice)
        assert [e.handle for e in with_conn(p, timeline, alice)] == [handle("m1")]
        assert awaiting_operator(p)["identity_ambiguous"] == 0
        resolve(p.db, DAVE, "cid_eve000000000000000")
        p.run()
        for msg in ("m1", "m2"):                 # Eve acquired it after both: no exception
            assert dispositions(p, msg)[("to", DAVE)] == ("unknown", "")
        assert with_conn(p, timeline, "cid_eve000000000000000") == []
        assert [e.handle for e in with_conn(p, timeline, alice)] == [handle("m1")]


class TestCalendarEvidence:
    def test_an_event_the_business_is_not_on_creates_no_contact(self, tmp_path) -> None:
        """Ruling 2: neither the organiser nor the attendees of an event the business is not on
        get a contact; they are recorded as unknown."""
        with calendar(tmp_path) as cal:
            cal.put(_without_the_business(event(
                "x1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", organiser_self=False,
                guests=(("alice@customer.example", "accepted"), ("bob@other.example", "accepted")))))
            cal.run()
            assert cal.query("SELECT COUNT(*) FROM contact_identifiers") == [(0,)]
            assert {r for r in cal.query("SELECT DISTINCT email, disposition FROM"
                                          " signal_addresses")} == {
                ("alice@customer.example", "unknown"), ("bob@other.example", "unknown")}

    def test_observation_never_creates_a_contact_for_a_previously_held_address(
            self, tmp_path) -> None:
        """Ruling 2, last row: a recycled address gets no contact by observation, from mail or
        from an event the business organises; only a verified source gives it a holder."""
        p = pipeline(tmp_path)
        _previously_held(p.db, CAROL, AT)
        p.run(mail("m1", sent=True, day=1, to=(CAROL,)))
        active = with_conn(p, lambda c: c.execute(
            "SELECT COUNT(*) FROM contact_identifiers WHERE identifier_value=?"
            " AND revoked_at IS NULL", (CAROL,)).fetchone()[0])
        assert active == 0 and identity(p, "m1")[0] == "unresolved"
        with calendar(tmp_path / "cal") as cal:
            gone = "carol@third.example"
            _previously_held(cal.db, gone, datetime(2026, 10, 1, tzinfo=UTC))
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                          guests=((gone, "accepted"),)))
            cal.run()
            assert cal.query("SELECT COUNT(*) FROM contact_identifiers WHERE"
                             " identifier_value=? AND revoked_at IS NULL", (gone,)) == [(0,)]


class TestHistoricalMigration:
    def test_a_legacy_contact_is_attributed_no_address_history_does_not_establish(
            self, tmp_path) -> None:
        """Ruling 3: m1 (To Alice, Bcc desk@) was settled on Alice under the one-counterparty
        rule; desk@ was Bob's at the time and is Alice's only since.  Alice keeps the signal
        but is shown no blind copy; Bob is not made a participant."""
        desk = "desk@acme.example"
        p = pipeline(tmp_path)
        alice, bob = "cid_alice0000000000000", "cid_bob000000000000000"
        crm(p.db, "crm1", AT, (alice, NAMES[ALICE], (ALICE,)), (bob, NAMES[BOB], (desk,)))
        p.run(mail("m1", sent=True, day=1, to=(ALICE,), bcc=(desk,)), projection=False)
        _as_before_decision_a(p, {"c:m1": ("resolved", alice, None)})
        crm(p.db, "crm1", datetime(2024, 3, 3, tzinfo=UTC), (bob, NAMES[BOB], (BOB,)),
            snapshot=True)
        crm(p.db, "crm2", datetime(2024, 3, 4, tzinfo=UTC), (alice, NAMES[ALICE], (desk,)))
        p.run(projection=False)
        opened = with_conn(p, read_scoped, alice, handle("m1"))
        assert "bcc" not in opened["record"]["payload"] and desk not in json.dumps(opened)
        assert alice in with_conn(p, lambda c: {r[0] for r in c.execute(
            "SELECT contact_id FROM signal_participants WHERE signal_id='c:m1'")})
        with pytest.raises(UnknownHandle):
            with_conn(p, read_scoped, bob, handle("m1"))
        assert dispositions(p, "m1")[("bcc", desk)] == ("unknown", "")

    def test_a_legacy_calendar_contact_sees_no_attendee_history_does_not_establish(
            self, tmp_path) -> None:
        desk = "desk@acme.example"
        with calendar(tmp_path) as cal:
            alice, bob = "cid_alice0000000000000", "cid_bob000000000000000"
            crm(cal.db, "crm1", datetime(2026, 10, 1, tzinfo=UTC),
                (alice, "Alice", ("alice@customer.example",)), (bob, "Bob", (desk,)))
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                          guests=(("alice@customer.example", "accepted"), (desk, "accepted"))))
            cal.run()
            [(sid,)] = cal.query("SELECT signal_id FROM signal_resolution")
            conn = connect(cal.db)
            conn.execute("DELETE FROM signal_participants")
            conn.execute("DELETE FROM signal_addresses")
            conn.execute("UPDATE signal_resolution SET participants_rule=NULL,"
                         " identity_status='resolved', contact_id=?", (alice,))
            conn.commit()
            conn.close()
            crm(cal.db, "crm1", datetime(2026, 11, 25, tzinfo=UTC), (bob, "Bob", (BOB,)),
                snapshot=True)
            crm(cal.db, "crm2", datetime(2026, 11, 26, tzinfo=UTC), (alice, "Alice", (desk,)))
            cal.run()
            conn = connect(cal.db)
            try:
                opened = read_scoped(conn, alice, f"sig:{_src(cal)}:{sid}")
            finally:
                conn.close()
            assert desk not in json.dumps(opened)


class TestOperatorAttribution:
    def test_an_operator_decision_attributes_no_address_the_date_rule_withholds(
            self, tmp_path) -> None:
        """Ruling 4: m2 (To an automated address, Bcc Carol's former address) predates
        Mallory's acquiring it, so it is unresolved.  An operator makes Mallory its
        participant; the blind copy stays unattributed and Mallory is not shown it."""
        mallory = "cid_mallory00000000000"
        p = pipeline(tmp_path)
        _previously_held(p.db, CAROL, AT)
        p.run(mail("m2", sent=True, day=3, to=("noreply@x.com",), bcc=(CAROL,)))
        crm(p.db, "crm2", datetime(2024, 3, 5, tzinfo=UTC), (mallory, "Mallory", (CAROL,)))
        p.run()
        assert identity(p, "m2")[0] == "unresolved"
        assert decide(p.db, SOURCE, "c:m2", mallory).startswith("applied")
        opened = with_conn(p, read_scoped, mallory, handle("m2"))
        assert "bcc" not in opened["record"]["payload"] and CAROL not in json.dumps(opened)
        assert dispositions(p, "m2")[("bcc", CAROL)] == ("unknown", "")


class TestProviderRecordResettlement:
    UNRESOLVED = "carol@third.example"

    def test_several_parties_with_only_one_resolved_have_no_counterparty(self,
                                                                       tmp_path) -> None:
        with calendar(tmp_path) as cal:
            _previously_held(cal.db, self.UNRESOLVED, datetime(2026, 10, 1, tzinfo=UTC))
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                          guests=(("alice@customer.example", "accepted"),
                                  (self.UNRESOLVED, "accepted"))))
            cal.run()
            alice = cal_contact(cal, "alice@customer.example")
            [(status, cid)] = cal.query("SELECT identity_status, contact_id FROM"
                                        " signal_resolution")
            assert (status, cid) == ("resolved", alice)        # Alice's own signal
            assert holders(cal, cal.record("e1")) == [("scheduled", None)]
            assert processing_state(cal)[0] == NO_ONE_WAITING

    def test_resettlement_redecides_the_newest_revision_and_never_an_older_one(
            self, tmp_path) -> None:
        """Ruling 5: two revisions naming one unresolved party are recorded with none.  Once a
        verified source gives the address back to Carol, both are re-queued: the older is
        recorded as history under Carol and changes nothing current; the newest makes Carol
        the holder, with the state restated as her own version.  Earlier versions are
        untouched, and a repeated re-queue writes nothing."""
        with calendar(tmp_path) as cal:
            gone = self.UNRESOLVED
            _previously_held(cal.db, gone, datetime(2026, 10, 1, tzinfo=UTC))
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                          guests=((gone, "accepted"),)))
            cal.run()
            cal.put(event("e1", "2027-01-16", updated="2026-11-21T10:00:00.000Z",
                          guests=((gone, "accepted"),)))
            cal.run()
            rid = cal.record("e1")
            assert holders(cal, rid) == [("scheduled", None), ("rescheduled", None)]
            _given_back(cal.db, gone, datetime(2026, 11, 26, tzinfo=UTC))
            cal.run()
            carol = CAROL_ID
            got = versions_of(cal, rid)
            assert got[:2] == [("scheduled", None, "2027-01-15", False),
                               ("rescheduled", None, "2027-01-16", False)]   # untouched
            assert sorted(got[2:], key=str) == sorted([
                ("scheduled", carol, "2027-01-15", True),         # the older one: history
                ("counterparty_changed", carol, None, False),     # the newest: ownership
                ("scheduled", carol, "2027-01-16", False)], key=str)
            assert cal.query("SELECT contact_id FROM provider_records WHERE id=?",
                             (rid,)) == [(carol,)]
            assert cal.state(rid)["scheduled_date"] == "2027-01-16"
            docs = ledger_docs(cal, rid)
            assert current_docs(docs) == [f"ledger:{rid}:v5"]
            assert_isolated(docs)
            history = handle_of(cal, rid, carol, "2027-01-15")
            assert named(docs[history]) == {carol}                 # projected for Carol
            from olo.runner import _requeue_provider_record
            conn = connect(cal.db)
            try:
                assert {e.handle for e in timeline(conn, carol)
                        if e.handle.startswith("ledger:")} == {f"ledger:{rid}:v{n}"
                                                               for n in (3, 4, 5)}
                for (sid,) in conn.execute("SELECT signal_id FROM signal_resolution"):
                    conn.execute("BEGIN IMMEDIATE")
                    _requeue_provider_record(conn, sid, _src(cal), "calendar.event.changed",
                                             "2026-12-14T12:00:00Z")
                    conn.execute("COMMIT")
            finally:
                conn.close()
            cal.run()
            assert versions_of(cal, rid) == got               # nothing written again

    def test_an_operator_holder_ends_at_a_revision_naming_an_unresolved_party(
            self, tmp_path) -> None:
        """Only a revision naming no outside party keeps an operator-established holder; one
        naming a party whose identity is not resolved ends it (Alice gets her ended marker),
        and re-settlement then makes that party the holder — provider-established."""
        from tests.olo.test_x11_operator_assignment import assign, unowned_record
        with calendar(tmp_path) as cal:
            gone = self.UNRESOLVED
            _previously_held(cal.db, gone, datetime(2026, 10, 1, tzinfo=UTC))
            rid, alice, (_, _, s2) = unowned_record(cal)
            assign(cal, s2, alice)
            assert holders(cal, rid)[-1][1] == alice
            cal.put(event("n1", "2027-01-16", updated="2026-11-25T10:00:00.000Z",
                          guests=((gone, "accepted"),)))
            cal.run()
            assert holders(cal, rid)[-2:] == [("counterparty_changed", None), ("scheduled", None)]
            assert any(d.endswith(":ended") for d in ledger_docs(cal, rid))
            _given_back(cal.db, gone, datetime(2026, 11, 26, tzinfo=UTC))
            cal.run()
            assert holders(cal, rid)[-2:] == [("counterparty_changed", CAROL_ID),
                                              ("scheduled", CAROL_ID)]
            assert cal.query("SELECT contact_id FROM provider_records WHERE id=?",
                             (rid,)) == [(CAROL_ID,)]

    def test_an_older_revision_is_history_under_its_newly_resolved_counterparty(
            self, tmp_path) -> None:
        """N1: the event's first revision named an unresolved party; a later one made Bob its
        holder.  When the party resolves to Carol, her older revision is recorded as history
        under her — on her timeline and projected for her — while Bob keeps the record, its
        current state and his own versions; a repeated re-queue writes nothing."""
        from olo.runner import _requeue_provider_record
        with calendar(tmp_path) as cal:
            gone = self.UNRESOLVED
            _previously_held(cal.db, gone, datetime(2026, 10, 1, tzinfo=UTC))
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                          guests=((gone, "accepted"),)))
            cal.run()
            cal.put(event("e1", "2027-01-16", updated="2026-11-21T10:00:00.000Z",
                          guests=(("bob@other.example", "accepted"),)))
            cal.run()
            rid, bob = cal.record("e1"), cal_contact(cal, "bob@other.example")
            before = versions_of(cal, rid)
            current = cal.state(rid)
            bob_docs = {d: i for d, i in ledger_docs(cal, rid).items() if bob in named(i)}
            _given_back(cal.db, gone, datetime(2026, 11, 26, tzinfo=UTC))
            cal.run()
            after = versions_of(cal, rid)
            assert after[:len(before)] == before                    # nothing rewritten
            assert after[len(before):] == [("scheduled", CAROL_ID, "2027-01-15", True)]
            assert cal.query("SELECT contact_id FROM provider_records WHERE id=?",
                             (rid,)) == [(bob,)]
            assert cal.state(rid) == current
            docs = ledger_docs(cal, rid)
            assert_isolated(docs)
            history = handle_of(cal, rid, CAROL_ID, "2027-01-15")
            assert named(docs[history]) == {CAROL_ID} and history not in current_docs(docs)
            assert {d: i for d, i in docs.items() if bob in named(i)} == bob_docs
            conn = connect(cal.db)
            try:
                assert [e.handle for e in timeline(conn, CAROL_ID)
                        if e.handle.startswith("ledger:")] == [history]
                assert history not in {e.handle for e in timeline(conn, bob)}
            finally:
                conn.close()
            for _ in range(2):                                 # repeated re-queues
                conn = connect(cal.db)
                try:
                    for (sid,) in conn.execute("SELECT signal_id FROM signal_resolution"
                                               ).fetchall():
                        conn.execute("BEGIN IMMEDIATE")
                        _requeue_provider_record(conn, sid, _src(cal), "calendar.event.changed",
                                                 "2026-12-14T12:00:00Z")
                        conn.execute("COMMIT")
                finally:
                    conn.close()
                cal.run()
                assert versions_of(cal, rid) == after


class TestProviderCounterpartyHelpers:
    UNRESOLVED = "carol@third.example"

    def _outside_event(self, cal, eid: str, **extra) -> str:
        """An event Alice organises, naming her and an unresolved party, that the business has
        not accepted: no record; Alice is its participant, the record would have none."""
        _previously_held(cal.db, self.UNRESOLVED, datetime(2026, 10, 1, tzinfo=UTC))
        cal.put(event(eid, "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                      organiser_self=False, my_response="needsAction",
                      guests=(("alice@customer.example", "accepted"),
                              (self.UNRESOLVED, "accepted")), **extra))
        cal.run()
        return cal_contact(cal, "alice@customer.example")

    def test_a_deletion_stub_inherits_no_counterparty_from_a_several_party_revision(
            self, tmp_path) -> None:
        """D1: the stub of an event whose revision named several outside parties inherits
        none — not the one resolved participant — so it is never Alice's."""
        with calendar(tmp_path) as cal:
            alice = self._outside_event(cal, "x1")
            assert cal.query("SELECT COUNT(*) FROM provider_records") == [(0,)]
            cal.put(cancelled("x1", updated="2026-11-22T10:00:00.000Z"))
            cal.run()
            stub = cal.query("SELECT sr.identity_status, sr.contact_id FROM signal_resolution sr"
                             " JOIN signals s ON s.external_id=sr.signal_id"
                             " WHERE json_extract(s.payload, '$.status')='cancelled'")
            assert stub == [("unresolved", None)]
            conn = connect(cal.db)
            try:
                assert len([e for e in timeline(conn, alice)
                            if e.handle.startswith("sig:")]) == 1     # her revision only
            finally:
                conn.close()

    def test_an_occurrence_is_requeued_by_its_provider_counterparty(self, tmp_path) -> None:
        """D1: an occurrence naming Alice and an unresolved party belongs, for its series'
        re-queue, to the series with no counterparty — never to Alice's."""
        from olo.calendar_commitments import requeue_series_occurrences
        with calendar(tmp_path) as cal:
            self._outside_event(cal, "s1_20270115T200000Z", recurringEventId="s1",
                                originalStartTime={"dateTime": "2027-01-15T15:00:00-05:00"})
            alice = cal_contact(cal, "alice@customer.example")
            [(outcome,)] = cal.query("SELECT commitment_outcome FROM signal_resolution")
            assert outcome == "no_commitment"
            conn = connect(cal.db)
            try:
                series = {"event_id": "s1", "calendar_id": "primary"}
                conn.execute("BEGIN IMMEDIATE")
                assert requeue_series_occurrences(conn, series, alice, "t", "why") == 0
                assert requeue_series_occurrences(conn, series, "", "t", "why") == 1
                conn.execute("ROLLBACK")
            finally:
                conn.close()
