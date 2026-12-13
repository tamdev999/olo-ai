"""The exact path (olo.memory.timeline): a counterparty's complete timeline, and every original by
its handle.  Known-answer questions must be answered in full, every time."""
from __future__ import annotations

import pytest

from olo.ledger import reassign
from olo.memory.business_commitments import record_commitment
from olo.memory.outcomes import record_outcome
from olo.memory.timeline import UnknownHandle, read_handle, timeline
from tests.olo.memory.world import ALICE, BOB, NOW, build, owner_fact, schedule

pytestmark = pytest.mark.not_integration


@pytest.fixture
def world(tmp_path):
    c = build(tmp_path)
    rid = schedule(c)
    record_commitment(c, "bc1", contact_id=ALICE, promise="Send the intake form",
                      status="open", source_handle="sig:gmail_biz:m-a2", derived_by="fixture",
                      recorded_at="2026-12-02T10:00:00+00:00")
    record_outcome(c, "o1", contact_id=ALICE, action_type="message.reply",
                   facets={"message_role": "answer"}, proposal="Reply with the form",
                   decision="approved", result="verified", source_handle="sig:gmail_biz:m-a1",
                   decided_at="2026-12-07T10:00:00+00:00", recorded_at=NOW)
    owner_fact(c, "alice-terms", "Alice pays on 60-day terms.", scope=ALICE,
               stated_at="2026-12-08T09:00:00+00:00")
    yield c, rid
    c.close()


def test_alices_timeline_is_complete_and_ordered(world) -> None:
    conn, rid = world
    got = [(e.handle, e.provenance) for e in timeline(conn, ALICE)]
    assert got == [
        ("sig:gmail_biz:m-a1", "counterparty_stated"),
        ("sig:gmail_biz:m-a2", "provider_state"),
        ("bc:bc1:v1", "derived"),
        (f"ledger:{rid}:v1", "provider_state"),
        (f"ledger:{rid}:v2", "provider_state"),
        ("outcome:o1", "derived"),
        ("fact:alice-terms:v1", "owner_stated"),
    ]
    assert [e.handle for e in timeline(conn, BOB)] == ["sig:gmail_biz:m-b1", "sig:gmail_biz:m-b2"]


def test_every_entry_opens_its_original(world) -> None:
    conn, rid = world
    for entry in timeline(conn, ALICE) + timeline(conn, BOB):
        assert read_handle(conn, entry.handle)["verified"] is True
        original = read_handle(conn, entry.original)
        assert original["verified"] is True, entry
    assert read_handle(conn, f"ledger:{rid}:v2")["original"] == "sig:gmail_biz:m-a2"


def test_a_signal_is_read_in_full_and_hash_verified(world) -> None:
    conn, _ = world
    got = read_handle(conn, "sig:gmail_biz:m-a1")
    assert got["content"] == "Hi, can we book the consultation for next week?"
    assert (got["signal_sha256_ok"], got["content_status"]) == (True, "ok")
    conn.execute("UPDATE signals SET subject='tampered' WHERE external_id='m-a1'")
    assert read_handle(conn, "sig:gmail_biz:m-a1")["verified"] is False
    conn.execute("UPDATE content_blobs SET data=? WHERE sha256=(SELECT json_extract(payload,"
                 " '$.content_refs[0].sha256') FROM signals WHERE external_id='m-a2')",
                 (b"forged",))
    assert read_handle(conn, "sig:gmail_biz:m-a2")["content_status"] == "corrupt"


def test_a_reassigned_record_stays_in_the_earlier_timeline_up_to_the_change(world) -> None:
    """Fable F2: the earlier counterparty keeps its own versions and the marker that its
    association ended (``:ended``); the version that made Bob the holder is Bob's."""
    conn, rid = world
    reassign(conn, rid, BOB, source_doc_id="gcal:owner@biz.example:evt1@3#counterparty",
             source_kind="calendar.event.changed", occurred_at="2026-12-09T10:00:00+00:00",
             recorded_at=NOW, notes="sig:gmail_biz:m-b2")
    conn.commit()
    alice = [e.handle for e in timeline(conn, ALICE) if e.handle.startswith("ledger:")]
    bob = [e.handle for e in timeline(conn, BOB) if e.handle.startswith("ledger:")]
    assert alice == [f"ledger:{rid}:v1", f"ledger:{rid}:v2", f"ledger:{rid}:v3:ended"]
    assert bob == [f"ledger:{rid}:v3"]


def test_retracting_a_scoped_fact_stays_in_that_counterpartys_timeline(world) -> None:
    """NB5: the retraction inherits the fact's scope, so it appears in Alice's timeline (and
    opens), and never becomes a business-wide version."""
    conn, _ = world
    owner_fact(conn, "alice-terms", "Alice pays on 60-day terms.", retract=True,
               stated_at="2026-12-10T09:00:00+00:00")
    facts = [(e.handle, e.summary) for e in timeline(conn, ALICE) if e.kind == "owner_fact"]
    assert facts == [("fact:alice-terms:v1", "stated"), ("fact:alice-terms:v2", "retracted")]
    assert read_handle(conn, "fact:alice-terms:v2")["record"]["scope_contact_id"] == ALICE
    assert [e.handle for e in timeline(conn, BOB) if e.kind == "owner_fact"] == []


def test_a_business_outcome_handle_opens_to_its_statement_alone(world) -> None:
    """B2: the business bank's outcome identifier opens the de-identified statement, never the
    record, its counterparty or its source; it is in no counterparty's timeline."""
    conn, _ = world
    ref = conn.execute("SELECT business_ref FROM outcome_records WHERE id='o1'").fetchone()[0]
    opened = read_handle(conn, f"bizoutcome:{ref}")
    assert opened == {"handle": f"bizoutcome:{ref}", "kind": "business_outcome",
                      "provenance": "derived", "verified": True,
                      "statement": "A proposed reply answering a question was approved by the "
                                   "owner. It was executed and verified."}
    everything = repr([read_handle(conn, e.handle) for e in timeline(conn, ALICE)])
    assert ref not in everything and ref not in repr(timeline(conn, ALICE))
    from olo.memory.outcomes import resolve_business_outcome
    found = resolve_business_outcome(conn, ref)
    assert (found.id, found.contact_id, found.source_handle) == ("o1", ALICE, "sig:gmail_biz:m-a1")


@pytest.mark.parametrize("handle", ["sig:nope", "ledger:x:v1", "bc:bc1:v9", "outcome:none",
                                    "fact:none:v1", "gmail:abc", "", "bizoutcome:" + "0" * 32,
                                    "bizoutcome:o1", "proposal:p1"])
def test_an_unknown_handle_is_refused(world, handle) -> None:
    conn, _ = world
    with pytest.raises(UnknownHandle):
        read_handle(conn, handle)
