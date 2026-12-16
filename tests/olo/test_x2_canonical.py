"""X2 Stage 2, increment 1: canonicalization (Fable's rulings R1–R16; specification §6, One
event, one signal; olo.canonical).

A Gmail message is one canonical signal from its first record onward: its metadata record
(``email.sent`` / ``email.received``) and its content record (``email.content``) are two
representations of it, combined by code from ``(source, provider message id)``.  Each test is
one case of Fable's required verification inventory, through Olo's own paths (run_source,
participants settlement, projection, timeline, scoped reads, recall, operator decisions and
health), with synthetic data and in-process doubles only.

Carried forward to discovery (no placeholder discovery is built here): that every arrival order
gives at most one *work item*; that a dismissed decision is judged again, and an opened one
keeps its work item at a new version, on a representation upgrade; and that a business-side
upgrade runs the promise check once.  What those rest on is verified here: one canonical signal
per message, and the processed record's basis contract (``owed`` is the trigger, exactly once,
and ``record_decision`` discards a judgement whose basis changed during it).
"""
from __future__ import annotations

import base64
import dataclasses
import json
from datetime import UTC, datetime

import pytest

from olo.adapters.gmail import GmailAdapter
from olo.adapters.gmail_full import build_email_content_signal
from olo.canonical import (Basis, Waiting, ambiguous_signals, basis, canonical_signals, owed,
                           participant_conflicts, record_decision, representation, summary)
from olo.memory.timeline import read_scoped, timeline
from olo.store import connect
from tests.olo.test_x2_participants import (ALICE, BOB, CAROL, NAMES, OWNER, SOURCE, crm,
                                            decide, dispute, mentions, pipeline, resolve,
                                            with_conn)

pytestmark = pytest.mark.not_integration

AT = datetime(2024, 2, 1, tzinfo=UTC)
A_ID, B_ID, C_ID = "cid_a1ce0000000000000001", "cid_b0b00000000000000002", \
    "cid_ca401000000000000003"


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _fmt(*emails: str) -> str:
    return ", ".join(f"{NAMES[e]} <{e}>" if e in NAMES else e for e in emails)


def raw(msg_id: str, *, sent: bool, day: int = 1, frm: str = OWNER, to=(OWNER,), cc=(),
        bcc=(), body: str = "Your order ORD-1 is confirmed for 2024-04-10.",
        labels=None) -> dict:
    headers = [("From", _fmt(frm)), ("To", _fmt(*to)), ("Subject", "Order"),
               ("Message-ID", f"<{msg_id}@m>")]
    headers += [("Cc", _fmt(*cc))] if cc else []
    headers += [("Bcc", _fmt(*bcc))] if bcc else []
    return {
        "id": msg_id, "threadId": "t1", "historyId": "1",
        "labelIds": labels or (["SENT"] if sent else ["INBOX"]),
        "internalDate": str(int(datetime(2024, 3, day, 9, tzinfo=UTC).timestamp() * 1000)),
        "sizeEstimate": 100,
        "payload": {
            "mimeType": "multipart/alternative", "filename": "", "body": {"size": 0},
            "headers": [{"name": n, "value": v} for n, v in headers],
            "parts": [{"partId": "0", "mimeType": "text/plain", "filename": "",
                       "body": {"size": len(body), "data": _b64(body)}}],
        },
    }


def message(msg_id: str, *, source: str = SOURCE, metadata_labels=None, **kw):
    """``(metadata record, content record)`` of one Gmail message, as the adapter builds them
    (the metadata carries no Bcc)."""
    r = raw(msg_id, **kw)
    md = GmailAdapter({"account": "biz"})._message_to_signal(
        {**r, "labelIds": metadata_labels or r["labelIds"]}, "1")
    ct = build_email_content_signal(SOURCE, r, "1")
    if source != SOURCE:
        md, ct = (dataclasses.replace(md, source=source),
                  dataclasses.replace(ct, source=source))
    return md, ct


def sig(msg_id: str, content: bool = False, source: str = SOURCE) -> str:
    return f"sig:{source}:{'c:' if content else ''}{msg_id}"


def people(p) -> None:
    crm(p.db, "crm1", AT, (A_ID, "Alice Able", (ALICE,)), (B_ID, "Bob Baker", (BOB,)),
        (C_ID, "Carol Cole", (CAROL,)))


def held(p) -> set[str]:
    return set(p.hindsight.docs(p.bank))


def _blob_rows(c, msg_id: str) -> list[str]:
    payload = c.execute("SELECT payload FROM signals WHERE external_id=?",
                        (f"c:{msg_id}",)).fetchone()[0]
    return [ref["sha256"] for ref in json.loads(payload).get("content_refs") or []]


def lose_blob(p, msg_id: str) -> None:
    """The content record's stored blob becomes unreadable (its bytes no longer verify)."""
    def go(c) -> None:
        for sha in _blob_rows(c, msg_id):
            c.execute("UPDATE content_blobs SET data=X'00', encoding='identity' WHERE sha256=?",
                      (sha,))
        c.commit()
    with_conn(p, go)


def restore_blob(p, ct) -> None:
    def go(c) -> None:
        for b in ct.blobs:
            c.execute("UPDATE content_blobs SET data=?, encoding='identity' WHERE sha256=?",
                      (b.data, b.sha256))
        c.commit()
    with_conn(p, go)


def store_unreadable(p, ct) -> None:
    """The content record stored, its blob unreadable before any later stage reads it."""
    def crash(name: str) -> None:
        if name == "after_ingest":
            raise RuntimeError("stop after ingest")
    with pytest.raises(RuntimeError):
        p.run(ct, _fault=crash)
    lose_blob(p, ct.external_id[2:])


# ── R1, R4: one canonical signal whatever the arrival order ───────────────────

ORDERS = {
    "together": lambda md, ct: [(md, ct)],
    "metadata first": lambda md, ct: [(md,), (ct,)],
    "content first": lambda md, ct: [(ct,), (md,)],
    "metadata only": lambda md, ct: [(md,)],
    "content only": lambda md, ct: [(ct,)],
}


@pytest.mark.parametrize("order", sorted(ORDERS))
def test_every_arrival_order_gives_one_canonical_signal_and_repeats_change_nothing(
        tmp_path, order) -> None:
    p = pipeline(tmp_path)
    people(p)
    md, ct = message("m1", sent=True, to=(ALICE,))
    delivered = ORDERS[order](md, ct)
    for batch in delivered:
        p.run(*batch)
    assert with_conn(p, canonical_signals) == [(SOURCE, "m1")]
    entries = [e for e in with_conn(p, timeline, A_ID) if e.handle.startswith("sig:")]
    expected = sig("m1", content=order != "metadata only")
    assert [e.handle for e in entries] == [expected]               # one entry per message
    assert {d for d in held(p) if "m1" in d} == {expected}         # one representation
    before = (with_conn(p, lambda c: c.execute("SELECT COUNT(*) FROM signals").fetchone()[0]),
              with_conn(p, lambda c: basis(c, SOURCE, "m1")), held(p))
    p.run(*[r for batch in delivered for r in batch])              # repeats of each record
    after = (with_conn(p, lambda c: c.execute("SELECT COUNT(*) FROM signals").fetchone()[0]),
             with_conn(p, lambda c: basis(c, SOURCE, "m1")), held(p))
    assert after == before


def test_content_documents_keep_their_handles(tmp_path) -> None:
    """R14: no mass re-rendering — a content document keeps its Stage 1 identifier."""
    p = pipeline(tmp_path)
    people(p)
    md, ct = message("m1", sent=True, to=(ALICE,))
    p.run(md, ct)
    assert sig("m1", content=True) in held(p)
    assert with_conn(p, lambda c: representation(c, SOURCE, "m1")) == ("content", "c:m1")


# ── R2, R3, R5, R6: the processed record and its basis ────────────────────────

class TestProcessedRecord:
    def test_a_metadata_decision_is_reconsidered_once_when_content_arrives(self, tmp_path):
        """Metadata dismissed, then content: one re-judgement (the trigger, exactly once)."""
        p = pipeline(tmp_path)
        people(p)
        md, ct = message("m1", sent=True, to=(ALICE,))
        p.run(md)
        judged = with_conn(p, lambda c: basis(c, SOURCE, "m1"))
        assert isinstance(judged, Basis) and judged.representation == "metadata"
        assert with_conn(p, lambda c: owed(c, SOURCE, "m1")) == "undecided"

        def decide_now(b, what):
            def go(c):
                ok = record_decision(c, SOURCE, "m1", what, b, "2026-12-16T00:00:00Z")
                c.commit()
                return ok
            return with_conn(p, go)
        assert decide_now(judged, "dismissed")
        assert with_conn(p, lambda c: owed(c, SOURCE, "m1")) is None
        p.run(ct)
        assert with_conn(p, lambda c: owed(c, SOURCE, "m1")) == "representation upgrade"
        again = with_conn(p, lambda c: basis(c, SOURCE, "m1"))
        assert again.representation == "content" and decide_now(again, "dismissed")
        assert with_conn(p, lambda c: owed(c, SOURCE, "m1")) is None
        p.run(ct, md)                                              # repeats: nothing owed
        assert with_conn(p, lambda c: owed(c, SOURCE, "m1")) is None
        rows = with_conn(p, lambda c: c.execute(
            "SELECT seq, representation FROM processed_signals ORDER BY seq").fetchall())
        assert [tuple(r) for r in rows] == [(1, "metadata"), (2, "content")]   # appended

    def test_content_arriving_during_a_judgement_discards_its_result(self, tmp_path) -> None:
        """R6: the basis changed during the model call — the result is discarded and the
        signal is judged again."""
        p = pipeline(tmp_path)
        people(p)
        md, ct = message("m1", sent=True, to=(ALICE,))
        p.run(md)
        judged = with_conn(p, lambda c: basis(c, SOURCE, "m1"))
        p.run(ct)                                                  # arrives meanwhile
        assert not with_conn(p, lambda c: record_decision(c, SOURCE, "m1", "opened", judged,
                                                          "2026-12-16T00:00:00Z"))
        assert with_conn(p, lambda c: owed(c, SOURCE, "m1")) == "undecided"

    def test_a_participant_gained_owes_reconsideration(self, tmp_path) -> None:
        """R5: a settlement that adds a participant (a Bcc recipient only content names)."""
        p = pipeline(tmp_path)
        people(p)
        md, ct = message("m1", sent=True, to=(ALICE,), bcc=(BOB,))
        p.run(md)
        b = with_conn(p, lambda c: basis(c, SOURCE, "m1"))
        assert with_conn(p, lambda c: (record_decision(c, SOURCE, "m1", "dismissed", b, "x"),
                                       c.commit())[0])
        p.run(ct)
        now = with_conn(p, lambda c: basis(c, SOURCE, "m1"))
        assert set(now.participants) == {A_ID, B_ID}
        assert with_conn(p, lambda c: owed(c, SOURCE, "m1")) == "representation upgrade"

    def test_a_mailbox_that_provides_content_waits_for_it_until_evidence(self, tmp_path):
        """R3: no timer; content, a deletion or a failed fetch ends the wait; health shows it."""
        p = pipeline(tmp_path)
        people(p)
        p.run(*message("m0", sent=True, to=(ALICE,)))             # the mailbox provides content
        md1, _ = message("m1", sent=True, to=(ALICE,))
        md2, _ = message("m2", sent=True, to=(ALICE,))
        p.run(md1, md2)
        assert isinstance(with_conn(p, lambda c: basis(c, SOURCE, "m1")), Waiting)
        assert with_conn(p, summary)["waiting_for_content"] == 2
        from olo.signals import NormalizedSignal
        gone = NormalizedSignal(source=SOURCE, external_id="h9:m1:deleted", kind="email.deleted",
                                occurred_at=AT, subject=None,
                                payload={"message_id": "m1", "history_id": "9"})
        missing = NormalizedSignal(source=SOURCE, external_id="u:m2",
                                   kind="email.content_unavailable", occurred_at=AT,
                                   subject=None, payload={"message_id": "m2",
                                                          "reason": "not found"})
        p.run(gone, missing)
        for m in ("m1", "m2"):
            assert with_conn(p, lambda c, m=m: basis(c, SOURCE, m)).representation == "metadata"
        assert with_conn(p, summary)["waiting_for_content"] == 0


# ── R3: two mailboxes ─────────────────────────────────────────────────────────

def test_a_metadata_only_mailbox_beside_one_with_content(tmp_path) -> None:
    """Content is judged per mailbox and matched only within it, even for the same id."""
    from olo.commitments import CommitmentStageConfig
    from olo.runner import run_source
    from tests.olo.test_s5_pipeline import Adapter
    p = pipeline(tmp_path)
    people(p)
    p.run(*message("m1", sent=True, to=(ALICE,)))                 # gmail_biz: both records
    other = Adapter()
    other.source = "gmail_owner"
    md_b, _ = message("m1", source="gmail_owner", sent=True, to=(ALICE,))
    md_b2, _ = message("m2", source="gmail_owner", sent=True, to=(ALICE,))
    other.queue.extend([md_b, md_b2])
    run_source(other, db_path=p.db, commitment=CommitmentStageConfig(), projection=None)
    assert sorted(with_conn(p, canonical_signals)) == [
        ("gmail_biz", "m1"), ("gmail_owner", "m1"), ("gmail_owner", "m2")]
    for m in ("m1", "m2"):           # never waits: that mailbox provides no content
        b = with_conn(p, lambda c, m=m: basis(c, "gmail_owner", m))
        assert isinstance(b, Basis) and b.representation == "metadata"
    outcomes = dict(with_conn(p, lambda c: c.execute(
        "SELECT source || '/' || signal_id, COALESCE(commitment_outcome, '') FROM"
        " signal_resolution WHERE signal_id IN ('m1','m2')").fetchall()))
    assert outcomes == {"gmail_biz/m1": "superseded", "gmail_owner/m1": "",
                        "gmail_owner/m2": ""}                      # not the other mailbox's


# ── R7–R10: combining participants ────────────────────────────────────────────

class TestCombinedParticipants:
    def test_a_settled_entry_stands_against_a_later_contested_one(self, tmp_path) -> None:
        """R9 row 1 (and R8): settled on the metadata; the address contested before content."""
        p = pipeline(tmp_path)
        people(p)
        md, ct = message("m1", sent=True, to=(ALICE,))
        p.run(md)
        dispute(p, ALICE, B_ID)
        p.run(ct)
        rows = with_conn(p, lambda c: c.execute(
            "SELECT signal_id, disposition, contact_id FROM signal_addresses WHERE email=?",
            (ALICE,)).fetchall())
        assert {tuple(r) for r in rows} == {("m1", "participant", A_ID),
                                            ("c:m1", "participant", A_ID)}
        assert with_conn(p, ambiguous_signals) == []

    def test_an_address_transferred_between_arrivals_keeps_its_holder(self, tmp_path) -> None:
        """R8: a later holder of an address does not gain an older message."""
        p = pipeline(tmp_path)
        people(p)
        md, ct = message("m1", sent=True, day=1, to=(ALICE,))
        p.run(md)
        dispute(p, ALICE, B_ID)
        resolve(p.db, ALICE, B_ID)                     # transferred to Bob, after the message
        from olo.participants import _holder
        assert with_conn(p, lambda c: _holder(c, ALICE)) == B_ID
        p.run(ct)
        from olo.participants import participants_of
        assert set(with_conn(p, lambda c: participants_of(c, SOURCE, "c:m1"))) == {A_ID}

    def test_unknown_against_contested_on_a_settled_signal_stays_unsettled(self, tmp_path):
        """R9 row 2 / R10: a contested address arriving later is attributed to no claimant."""
        p = pipeline(tmp_path)
        people(p)
        md, ct = message("m1", sent=True, to=(ALICE,), bcc=(CAROL,))
        p.run(md)                                                  # settled; Carol not on it
        dispute(p, CAROL, B_ID)
        p.run(ct)
        row = with_conn(p, lambda c: c.execute(
            "SELECT disposition FROM signal_addresses WHERE signal_id='c:m1' AND email=?",
            (CAROL,)).fetchone())
        assert row[0] == "unknown" and with_conn(p, ambiguous_signals) == []
        from olo.canonical import identity_status
        assert with_conn(p, lambda c: identity_status(c, SOURCE, "m1")) == "resolved"

    def test_an_operator_decision_applies_to_the_whole_message(self, tmp_path) -> None:
        """R9 row 3 / R10: one question per contested address per message; decided once."""
        p = pipeline(tmp_path)
        people(p)
        dispute(p, ALICE, B_ID)
        md, ct = message("m1", sent=True, to=(ALICE,))
        p.run(md, ct)                                              # together: both ambiguous
        review = with_conn(p, ambiguous_signals)
        assert len(review) == 1 and sorted(review[0]["records"]) == ["c:m1", "m1"]
        assert list(review[0]["addresses"]) == [ALICE]             # one question
        decide(p.db, SOURCE, "m1", A_ID)
        p.run()                                                    # the other record settles
        assert with_conn(p, ambiguous_signals) == []
        rows = with_conn(p, lambda c: c.execute(
            "SELECT signal_id, decided_contact_id FROM signal_addresses WHERE email=?",
            (ALICE,)).fetchall())
        assert {tuple(r) for r in rows} == {("m1", A_ID), ("c:m1", A_ID)}

    def test_conflicting_entries_settled_before_canonicalization_both_stand(self, tmp_path):
        """R9 rows 4 and 5: participant A against participant B, own against participant."""
        from olo.participants import participants_of
        p = pipeline(tmp_path)
        people(p)
        md, ct = message("m1", sent=True, to=(ALICE, CAROL))
        p.run(md, ct)

        def as_before(c) -> None:          # what two independent settlements once left
            c.execute("UPDATE signal_addresses SET contact_id=? WHERE signal_id='c:m1'"
                      " AND email=?", (B_ID, ALICE))
            c.execute("UPDATE signal_addresses SET disposition='own', contact_id=NULL"
                      " WHERE signal_id='c:m1' AND email=?", (CAROL,))
            c.execute("INSERT OR REPLACE INTO signal_participants VALUES (?, 'c:m1', ?, 'to')",
                      (SOURCE, B_ID))
            c.commit()
        with_conn(p, as_before)
        assert with_conn(p, participant_conflicts) == {"participant_vs_participant": 1,
                                                       "own_vs_participant": 1}
        assert {A_ID, B_ID, C_ID} <= set(with_conn(p, lambda c: participants_of(
            c, SOURCE, "m1")))


class TestContestedAddresses:
    def test_contested_in_the_first_record(self, tmp_path) -> None:
        p = pipeline(tmp_path)
        people(p)
        dispute(p, ALICE, B_ID)
        md, ct = message("m1", sent=True, to=(ALICE,))
        p.run(md)
        p.run(ct)
        review = with_conn(p, ambiguous_signals)
        assert len(review) == 1 and list(review[0]["addresses"]) == [ALICE]

    def test_contested_in_the_second_record_only(self, tmp_path) -> None:
        p = pipeline(tmp_path)
        people(p)
        md, ct = message("m1", sent=True, to=(ALICE,), bcc=(CAROL,))
        p.run(md)
        dispute(p, CAROL, B_ID)
        p.run(ct)
        assert with_conn(p, ambiguous_signals) == []               # settled: never ambiguous

    def test_contested_in_both_records_together(self, tmp_path) -> None:
        p = pipeline(tmp_path)
        people(p)
        dispute(p, CAROL, B_ID)
        md, ct = message("m1", sent=True, to=(ALICE,), bcc=(CAROL,))
        p.run(md, ct)                      # Carol only on the content: both records ambiguous
        review = with_conn(p, ambiguous_signals)
        assert len(review) == 1 and list(review[0]["addresses"]) == [CAROL]
        assert with_conn(p, lambda c: c.execute(
            "SELECT COUNT(*) FROM signal_resolution WHERE identity_status='ambiguous'"
        ).fetchone()[0]) == 2
        assert with_conn(p, lambda c: c.execute(
            "SELECT COUNT(*) FROM contacts").fetchone()[0]) == 3      # nobody created


# ── R11: Bcc isolation ────────────────────────────────────────────────────────

@pytest.mark.parametrize("together", [True, False])
def test_a_bcc_recipient_only_in_content_is_isolated(tmp_path, together) -> None:
    from olo.memory.recall import recall_counterparty
    p = pipeline(tmp_path)
    people(p)
    md, ct = message("m1", sent=True, to=(ALICE,), bcc=(BOB,))
    if together:
        p.run(md, ct)
    else:
        p.run(md)
        p.run(ct)
    bob = {BOB, NAMES[BOB], B_ID}
    # Bob gains access: his own entry, his own copy.
    assert [e.handle for e in with_conn(p, timeline, B_ID)
            if e.handle.startswith("sig:")] == [sig("m1", content=True)]
    assert with_conn(p, lambda c: read_scoped(c, B_ID, sig("m1", content=True)))
    # Alice's timeline, exact reads of both handles, projected text and recall reveal nothing.
    alice_view = [with_conn(p, timeline, A_ID)]
    alice_view += [with_conn(p, lambda c, h=h: read_scoped(c, A_ID, h))
                   for h in (sig("m1"), sig("m1", content=True))]
    alice_docs = [d for k, d in p.hindsight.docs(p.bank).items() if A_ID in k or (
        k.startswith("sig:") and "ent:" + A_ID in d.get("tags", []))]
    assert alice_docs
    got = with_conn(p, lambda c: recall_counterparty(c, p.hindsight, p.bank, A_ID, "order?"))
    assert not mentions(alice_view + alice_docs + [i.text for i in got.items]) & bob


def test_a_contact_in_to_and_bcc_takes_the_visible_role(tmp_path) -> None:
    from olo.participants import participants_of
    p = pipeline(tmp_path)
    people(p)
    md, ct = message("m1", sent=True, to=(ALICE,), bcc=(ALICE,))
    p.run(md, ct)
    assert with_conn(p, lambda c: participants_of(c, SOURCE, "m1")) == {A_ID: "to"}


# ── R12: direction ────────────────────────────────────────────────────────────

def test_records_disagreeing_on_direction_are_counterparty_authored(tmp_path) -> None:
    from olo.canonical import provenance
    p = pipeline(tmp_path)
    people(p)
    md, ct = message("m1", sent=False, frm=ALICE, to=(OWNER,), metadata_labels=["SENT"])
    p.run(md, ct)
    for ext, kind in (("m1", "email.sent"), ("c:m1", "email.content")):
        payload = with_conn(p, lambda c, e=ext: json.loads(c.execute(
            "SELECT payload FROM signals WHERE external_id=?", (e,)).fetchone()[0]))
        assert with_conn(p, lambda c, e=ext, k=kind, pl=payload: provenance(
            c, SOURCE, e, k, pl)) == "counterparty_stated"
    assert with_conn(p, summary)["direction_disagreements"] == 1


# ── R13, R16: one representation, retired through the superseded path ─────────

class TestRepresentation:
    def test_unreadable_content_keeps_metadata_and_readability_retires_it(self, tmp_path):
        p = pipeline(tmp_path)
        people(p)
        md, ct = message("m1", sent=True, to=(ALICE,))
        p.run(md)
        store_unreadable(p, ct)
        p.run()
        assert sig("m1") in held(p) and sig("m1", content=True) not in held(p)
        assert with_conn(p, summary)["unreadable_content"] == 1
        assert with_conn(p, lambda c: basis(c, SOURCE, "m1")).representation == "metadata"
        restore_blob(p, ct)
        p.run()
        assert sig("m1") not in held(p) and sig("m1", content=True) in held(p)
        lose_blob(p, "m1")                                         # one-way
        p.run()
        assert sig("m1") not in held(p)
        assert with_conn(p, lambda c: representation(c, SOURCE, "m1"))[0] == "content"

    @pytest.mark.parametrize("before", ["ambiguous", "settled"])
    def test_metadata_projected_before_content_is_retired_whatever_its_identity(
            self, tmp_path, before) -> None:
        p = pipeline(tmp_path)
        people(p)
        if before == "ambiguous":
            dispute(p, ALICE, B_ID)
        md, ct = message("m1", sent=True, to=(ALICE,))
        p.run(md)
        assert sig("m1") in held(p)
        if before == "ambiguous":
            decide(p.db, SOURCE, "m1", A_ID)                       # settles before content
        p.run(ct)
        assert sig("m1") not in held(p)
        assert any(d.endswith("c:m1") for d in held(p))

    def test_existing_duplicates_retire_in_one_pass(self, tmp_path) -> None:
        """R16: every metadata duplicate of a counterparty retires in one run, so its scope is
        cleared once."""
        p = pipeline(tmp_path)
        people(p)
        pairs = [message(m, sent=True, to=(ALICE,)) for m in ("m1", "m2")]
        p.run(*[md for md, _ in pairs])
        for _, ct in pairs:
            store_unreadable(p, ct)
        p.run()
        assert {sig("m1"), sig("m2")} <= held(p)
        for _, ct in pairs:
            restore_blob(p, ct)
        deleted = len(p.hindsight.deleted)
        r = p.run()
        assert {(p.bank, sig("m1")), (p.bank, sig("m2"))} <= set(p.hindsight.deleted[deleted:])
        assert r.projection.get("retired") == 2
        rows = with_conn(p, lambda c: c.execute(
            "SELECT scope, discharged_at IS NOT NULL FROM hindsight_invalidation_due WHERE"
            " scope=?", (f"ent:{A_ID}",)).fetchall())
        assert [tuple(x) for x in rows] == [(f"ent:{A_ID}", 1)]


# ── Crashes ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("step", ["after_ingest", "before_identity", "after_backfill"])
def test_a_crash_at_each_step_leaves_one_canonical_signal(tmp_path, step) -> None:
    p = pipeline(tmp_path)
    people(p)
    md, ct = message("m1", sent=True, to=(ALICE,), bcc=(BOB,))
    p.run(md)

    def crash(name: str) -> None:
        if name == step:
            raise RuntimeError("power cut")
    try:
        p.run(ct, _fault=crash)
    except RuntimeError:
        pass
    p.run()
    from olo.participants import participants_of
    assert with_conn(p, canonical_signals) == [(SOURCE, "m1")]
    assert set(with_conn(p, lambda c: participants_of(c, SOURCE, "m1"))) == {A_ID, B_ID}
    assert {d for d in held(p) if "m1" in d} == {f"sigfor:{A_ID}:{sig('m1', True)}",
                                                  f"sigfor:{B_ID}:{sig('m1', True)}"}


def test_a_failed_switch_is_recorded_and_made_next_run(tmp_path, monkeypatch) -> None:
    """The durable switch is its own transaction: if it fails the run is degraded and nothing
    acts on the switch (neither representation is projected meanwhile); the next run records
    it."""
    p = pipeline(tmp_path)
    people(p)
    md, ct = message("m1", sent=True, to=(ALICE,))
    monkeypatch.setattr("olo.canonical.record_switches", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("disk full")))
    p.run(md, ct)
    assert sig("m1", content=True) not in held(p) and sig("m1") not in held(p)
    monkeypatch.undo()
    p.run()
    assert with_conn(p, lambda c: c.execute(
        "SELECT record_id FROM canonical_representation").fetchone()[0]) == "c:m1"
    assert sig("m1", content=True) in held(p) and sig("m1") not in held(p)
