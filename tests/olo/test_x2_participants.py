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
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime

import pytest

from olo.adapters.gmail_full import build_email_content_signal
from olo.memory.recall import recall_counterparty
from olo.memory.timeline import UnknownHandle, read_handle, read_scoped, timeline
from olo.projection import ProjectionConfig, ProjectionLimits, run_projection_stage
from olo.store import connect
from tests.olo.memory.test_business_bank_stage import TwoBanks
from tests.olo.test_calendar_commitments import OWNER as CAL_OWNER
from tests.olo.test_calendar_commitments import calendar, event
from tests.olo.test_counterparty_records import NO_ONE_WAITING, holders, processing_state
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

    def test_received_mail_whose_business_address_is_unknown_counts_only_its_sender(
            self, tmp_path) -> None:
        """No sent mail yet, so the business's own address is unknown: its recipients cannot be
        told from the business, and only the sender is a participant (no contact for the
        business's own address or the copied one)."""
        p = pipeline(tmp_path)
        p.run(mail("m1", sent=False, day=1, frm=ALICE, to=(OWNER,), cc=(BOB,)))
        assert participants(p, "m1") == {ALICE: "from"}
        assert contacts(p) == {ALICE}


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

    def test_a_dispute_committed_after_the_lookup_is_never_bypassed(self, tmp_path,
                                                                  monkeypatch) -> None:
        """Another writer disputes one of several participants' addresses between the stage's
        lookup and its record: nothing is attributed; the next run records it ambiguous."""
        from olo.adapters import contacts as contacts_module
        p = pipeline(tmp_path)
        p.run(mail("m0", sent=True, day=1, to=(ALICE, BOB)))
        real = contacts_module.resolve_signal_identity
        injected = []

        def lookup_then_dispute(*a, **k):
            out = real(*a, **k)
            if not injected:
                injected.append(True)
                dispute(p, BOB, "cid_other00000000000000")
            return out

        monkeypatch.setattr(contacts_module, "resolve_signal_identity", lookup_then_dispute)
        p.run(mail("m1", sent=True, day=2, to=(ALICE, BOB)))
        assert identity(p, "m1") == ("pending", None) and participants(p, "m1") == {}
        monkeypatch.setattr(contacts_module, "resolve_signal_identity", real)
        p.run()
        assert identity(p, "m1")[0] == "ambiguous"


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
    """Rewrite signal_resolution as the one-counterparty rule left it: no participant set,
    each row's status and single contact as given."""
    conn = connect(p.db)
    try:
        conn.execute("DELETE FROM signal_participants")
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
        from olo import participants as participants_module
        p, _, _ = self._legacy(tmp_path)
        real = participants_module.contested

        def unavailable(conn, emails):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(participants_module, "contested", unavailable)
        p.run(projection=False)
        assert p.resolution()["c:m3"]["participants_rule"] is None      # left as it was
        assert identity(p, "m3") == ("ambiguous", None)
        assert participants(p, "m3") == {}
        monkeypatch.setattr(participants_module, "contested", real)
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
