"""Scoped semantic recall (olo.memory.recall): scope set by code, re-checked against olo.db, every
item labelled with its provenance; anything out of scope is dropped (fail closed).

The Hindsight double below returns whatever the test says, tags and all: these tests model a
Hindsight that returns stale or wrong tags and metadata, and check that olo.db, not the tags,
decides what is in scope."""
from __future__ import annotations

import pytest

from olo.ledger import ProviderRevision, reassign, record
from olo.memory.documents import BUSINESS_SCOPE_TAG
from olo.memory.outcomes import record_outcome
from olo.memory.recall import recall_business, recall_counterparty
from tests.olo.memory.world import ALICE, BOB, EVENT, NOW, build, owner_fact, schedule

pytestmark = pytest.mark.not_integration
ENT_A, ENT_B = f"ent:{ALICE}", f"ent:{BOB}"


class Recaller:
    def __init__(self, results, source_facts=None):
        self.results, self.source_facts, self.calls = results, source_facts or {}, []

    def recall(self, query, **kw):
        self.calls.append(kw)
        return {"results": self.results, "source_facts": self.source_facts}


@pytest.fixture
def conn(tmp_path):
    c = build(tmp_path)
    yield c
    c.close()


def item(doc, tags, kind="world", text="t"):
    return {"id": f"u-{doc}", "type": kind, "text": text, "document_id": doc, "tags": tags}


def observation(oid, tags, *sources):
    return {"id": oid, "type": "observation", "text": "derived", "tags": tags,
            "source_fact_ids": list(sources)}


def _project_counterparties(conn) -> None:
    """Project the counterparty bank once, so its documents are confirmed in the outbox (X1.1: a
    projected document is recalled only as the copy Olo confirmed for its current rendering)."""
    from datetime import UTC, datetime
    from olo.projection import ProjectionConfig, run_projection_stage
    from tests.olo.memory.test_business_bank_stage import TwoBanks
    from tests.olo.test_s5_pipeline import Guard
    cfg = ProjectionConfig(client=TwoBanks(), bank_id="olo-cp", usage_guard=Guard(),
                           await_commitment=False)
    run_projection_stage(conn, "gmail_biz", cfg, lambda: datetime(2026, 12, 11, 12, tzinfo=UTC))


def test_counterparty_recall_is_scoped_and_labelled(tmp_path) -> None:
    conn = build(tmp_path)
    rid = schedule(conn)
    owner_fact(conn, "alice-terms", "Alice pays on 60-day terms.", scope=ALICE)
    owner_fact(conn, "hours", "Open nine to five.")
    _project_counterparties(conn)
    client = Recaller([
        item("sig:gmail_biz:m-a1", [ENT_A]), item("sig:gmail_biz:m-a2", [ENT_A]),
        item(f"ledger:{rid}:v2", [ENT_A]), item("fact:alice-terms", [ENT_A]),
        observation("obs1", [ENT_A], "f-a1"),
        item("sig:gmail_biz:m-b1", [ENT_A]),            # Bob's message mis-tagged with Alice's scope
        item("fact:hours", [ENT_A]),          # an unscoped fact is not Alice's memory
        item("sig:gmail_biz:m-a1", [ENT_B]),            # Alice's message outside the requested scope
        item("gmail:raw", [ENT_A]),           # not a document Olo projected
    ], {"f-a1": {"document_id": "sig:gmail_biz:m-a1"}})
    got = recall_counterparty(conn, client, "olo-cp", ALICE, "what does she need?")
    assert client.calls[0]["tags"] == [ENT_A] and client.calls[0]["tags_match"] == "all_strict"
    assert client.calls[0]["include_source_facts"] is True
    assert [(i.document_id, i.provenance) for i in got.items] == [
        ("sig:gmail_biz:m-a1", "counterparty_stated"), ("sig:gmail_biz:m-a2", "provider_state"),
        (f"ledger:{rid}:v2", "provider_state"), ("fact:alice-terms", "owner_stated"),
        (None, "learned")]
    assert got.dropped == 4
    with pytest.raises(ValueError):
        recall_counterparty(conn, client, "olo-cp", "", "q")
    conn.close()


def _reassigned(conn) -> str:
    """Neon's case: Alice's event (v1, v2) is reassigned to Bob (v3) and moved (v4)."""
    rid = schedule(conn)
    reassign(conn, rid, BOB, source_doc_id=f"{EVENT}@3", source_kind="calendar.event.changed",
             occurred_at="2026-12-07T10:00:00+00:00", recorded_at=NOW)
    record(conn, ProviderRevision(
        provider_key=EVENT, contact_id=BOB, change="rescheduled",
        source_doc_id=f"{EVENT}@4", source_kind="calendar.event.changed",
        occurred_at="2026-12-08T10:00:00+00:00", slot_date="2027-01-25", organizer="business"),
        recorded_at=NOW)
    conn.commit()
    return rid


def test_another_counterpartys_later_version_is_refused_whatever_hindsight_says(conn) -> None:
    """B5: the registry checks the exact version, so Bob's post-reassignment version is never
    Alice's, even tagged with her scope and carrying stale metadata; Alice keeps her own versions
    and the document telling her the association ended, and Bob gets his."""
    rid = _reassigned(conn)
    _project_counterparties(conn)
    stale = {"metadata": {"counterparty": ALICE}}
    client = Recaller([
        item(f"ledger:{rid}:v1", [ENT_A]), item(f"ledger:{rid}:v2", [ENT_A]),
        item(f"ledger:{rid}:v3:ended", [ENT_A]),              # tells Alice it ended
        item(f"ledger:{rid}:v3", [ENT_A]),                    # Bob's assignment: refused
        {**item(f"ledger:{rid}:v4", [ENT_A]), **stale},       # Bob's: refused
        item(f"ledger:{rid}:v3:assigned", [ENT_A]),           # retired identifier: refused
    ])
    got = recall_counterparty(conn, client, "olo-cp", ALICE, "when is it?")
    assert [i.document_id for i in got.items] == [
        f"ledger:{rid}:v1", f"ledger:{rid}:v2", f"ledger:{rid}:v3:ended"]
    assert got.dropped == 3
    bob = recall_counterparty(conn, Recaller([
        item(f"ledger:{rid}:v3", [ENT_B]), item(f"ledger:{rid}:v4", [ENT_B]),
        item(f"ledger:{rid}:v2", [ENT_B]), item(f"ledger:{rid}:v3:ended", [ENT_B]),
        item(f"ledger:{rid}:v3:assigned", [ENT_B])]),
        "olo-cp", BOB, "when is it?")
    assert [i.document_id for i in bob.items] == [f"ledger:{rid}:v3", f"ledger:{rid}:v4"]
    assert bob.dropped == 3


def test_the_exact_timeline_keeps_the_history_recall_refuses(conn) -> None:
    from olo.memory.timeline import timeline
    rid = _reassigned(conn)
    assert [e.handle for e in timeline(conn, ALICE) if e.handle.startswith("ledger:")] == [
        f"ledger:{rid}:v1", f"ledger:{rid}:v2", f"ledger:{rid}:v3:ended"]


def test_a_retracted_or_rescoped_fact_is_refused_whatever_hindsight_says(conn) -> None:
    """B5: a retracted scoped fact is not recalled as a current owner-stated fact, nor one now
    scoped to someone else, even with the old tag."""
    owner_fact(conn, "alice-rel", "Alice is the owner's cousin.", scope=ALICE)
    owner_fact(conn, "alice-rel", "Alice is the owner's cousin.", retract=True,
               stated_at="2026-12-11T09:00:00+00:00")
    owner_fact(conn, "moved", "Prefers mornings.", scope=ALICE)
    owner_fact(conn, "moved", "Prefers mornings.", scope=BOB, stated_at="2026-12-11T09:00:00+00:00")
    client = Recaller([item("fact:alice-rel", [ENT_A]), item("fact:moved", [ENT_A])])
    got = recall_counterparty(conn, client, "olo-cp", ALICE, "who is she?")
    assert got.items == [] and got.dropped == 2


def test_derived_memory_cannot_carry_what_its_sources_could_not(conn) -> None:
    """An observation is admitted only when every source memory it cites comes from a document
    in scope; one built on another counterparty's message, a retracted fact or nothing at all is
    dropped, whatever its tags."""
    rid = _reassigned(conn)
    owner_fact(conn, "alice-rel", "Alice is the owner's cousin.", scope=ALICE)
    owner_fact(conn, "alice-rel", "x", retract=True, stated_at="2026-12-11T09:00:00+00:00")
    _project_counterparties(conn)       # X2 (D4): a source signal counts only as confirmed
    facts = {"fa": {"document_id": "sig:gmail_biz:m-a1"}, "fb": {"document_id": "sig:gmail_biz:m-b1"},
             "fv4": {"document_id": f"ledger:{rid}:v4"}, "fr": {"document_id": "fact:alice-rel"},
             "fnone": {}}
    client = Recaller([
        observation("ok", [ENT_A], "fa"),
        observation("bob-message", [ENT_A], "fa", "fb"),
        observation("bob-version", [ENT_A], "fv4"),
        observation("retracted", [ENT_A], "fr"),
        observation("no-sources", [ENT_A]),
        observation("unknown-source", [ENT_A], "fnone"),
        observation("uncited", [ENT_A], "missing"),
    ], facts)
    got = recall_counterparty(conn, client, "olo-cp", ALICE, "what do we know?")
    assert [i.memory_id for i in got.items] == ["ok"] and got.dropped == 6


def _project_business(conn, config) -> None:
    """Project the business bank once, so its documents are confirmed in the outbox (F3: a
    business document is recalled only as the copy Olo confirmed)."""
    from datetime import UTC, datetime
    from olo.projection import ProjectionConfig, run_projection_stage
    from tests.olo.memory.test_business_bank_stage import TwoBanks
    from tests.olo.test_s5_pipeline import Guard
    cfg = ProjectionConfig(client=TwoBanks(), bank_id="olo-biz", usage_guard=Guard(),
                           role="business", enforced_config=config, await_commitment=False)
    run_projection_stage(conn, "gmail_biz", cfg, lambda: datetime(2026, 12, 11, 12, tzinfo=UTC))


def test_business_recall_admits_business_documents_only(conn, tmp_path) -> None:
    from tests.olo.memory.test_vault import executor_config
    owner_fact(conn, "hours", "Open nine to five.")
    owner_fact(conn, "alice-terms", "Alice pays on 60-day terms.", scope=ALICE)
    record_outcome(conn, "o1", contact_id=ALICE, action_type="message.reply",
                   facets={"message_role": "answer"}, proposal="p", decision="approved",
                   result="verified", source_handle="sig:gmail_biz:m-a1",
                   decided_at="2026-12-07T10:00:00+00:00", recorded_at=NOW)
    ref = "bizoutcome:" + conn.execute("SELECT business_ref FROM outcome_records").fetchone()[0]
    config = executor_config(tmp_path)
    _project_business(conn, config)
    tag = [BUSINESS_SCOPE_TAG]
    client = Recaller([
        item("fact:hours", tag), item("config:enforced", tag), item(ref, tag),
        observation("obs", tag, "fh"),
        item("fact:alice-terms", tag),        # scoped: never business memory
        item("sig:gmail_biz:m-a1", tag), item("bizoutcome:" + "0" * 32, tag), item("fact:hours", []),
        observation("obs-cp", tag, "fcp"),    # derived from a counterparty document
    ], {"fh": {"document_id": "fact:hours"}, "fcp": {"document_id": "sig:gmail_biz:m-a1"}})
    got = recall_business(conn, client, "olo-biz", "how do we work?", enforced_config=config)
    assert [(i.document_id, i.provenance) for i in got.items] == [
        ("fact:hours", "owner_stated"), ("config:enforced", "owner_stated"),
        (ref, "derived"), (None, "learned")]
    assert got.dropped == 5
    # Without the configuration the business bank renders, config:enforced is not admitted.
    assert "config:enforced" not in [
        i.document_id for i in recall_business(conn, client, "olo-biz", "q").items]
