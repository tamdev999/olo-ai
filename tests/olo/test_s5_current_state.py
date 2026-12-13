"""S5 live findings — ledger documents, evidence scope, strategies and
cancellation (offline; Hindsight is a mock).

The first live S5 acceptance showed, after the business confirmed a move
from 2026-06-10 to 2026-06-15:
  * an observation still leading with "confirmed for 2026-06-10";
  * ledger-state documents v1 and v3 side by side with nothing marking v3 as
    current;
  * a fact extracted from the quoted part of the customer's reply;
  * "Unknown retain strategy 'prose'" fallbacks;
  * a cancelled retain whose document was persisted anyway.
These tests pin the deterministic corrections: ledger documents are marked
current / superseded from the ledger, prose is retained as authored text
only, strategies are registered or refused, and cancellations are reconciled
against the documents the server actually holds.  Since X1 the ledger holds
provider records only: the move is the order's Calendar event revised, and
every provider state (including the event awaiting the business's response)
is a document.
"""
from __future__ import annotations

import sqlite3

import pytest

from olo.ledger import ProviderRevision, migrate, record
from olo.projection import LEDGER_CURRENT_TAG, LEDGER_SUPERSEDED_TAG, _ledger_documents
from olo.signal_content import load_content
from olo.blobs import get_blob_raw
from olo.store import connect
from tests.olo.test_projection_guard import Clock, _ops
from tests.olo.test_s5_pipeline import (
    COMMIT_BODY,
    CONFIRM_BODY,
    REQUEST_BODY,
    Pipeline,
    content,
    event,
)

pytestmark = pytest.mark.not_integration

ALICE = "cid_alice"
TS = "2026-06-30T00:00:00+00:00"
KEY = "gcal:owner@biz.example:ord-501"


def _ev(**kw) -> ProviderRevision:
    """One revision of the order's Calendar event (each a source document of its own)."""
    d = dict(provider_key=KEY, contact_id=ALICE, change="scheduled",
             source_kind="calendar.event.changed", occurred_at="2026-06-01T09:00:00+00:00",
             slot_date="2026-06-10", organizer="business", notes="")
    d.update(kw)
    d.setdefault("source_doc_id", f"{KEY}@{d['occurred_at']}")
    return ProviderRevision(**d)


COMMIT = _ev()
#: The customer moved the event to the 15th: Google withdrew the business's acceptance.
REQUEST = _ev(occurred_at="2026-06-02T09:00:00+00:00", change="response_awaited",
              slot_date="2026-06-15", organizer="counterparty")
#: The business accepted the 15th.
CONFIRM = _ev(occurred_at="2026-06-03T09:00:00+00:00", change="rescheduled",
              slot_date="2026-06-15", organizer="counterparty")


def _record(conn, events) -> None:
    for e in events:
        assert record(conn, e, recorded_at=TS).outcome.value != "invalid", e
    conn.commit()


def _ledger(*events) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    migrate(conn)
    _record(conn, events)
    return conn


def _docs(conn) -> dict[str, dict]:
    return {d["document_id"]: d for d in _ledger_documents(conn)}


def _version_doc(docs: dict, v: int) -> dict:
    return next(d for k, d in docs.items() if k.endswith(f":v{v}"))


# ── Ledger-state documents: exactly one current, from the ledger ──────────────

class TestLedgerDocuments:
    def test_before_the_business_responds_no_slot_is_current(self) -> None:
        """X1: the moved event awaiting the business's response is provider state and is the
        current document; the slot the business held is history, never presented as current."""
        docs = _docs(_ledger(COMMIT, REQUEST))
        assert [k.rsplit(":", 1)[1] for k in docs] == ["v1", "v2"]
        v1, v2 = _version_doc(docs, 1), _version_doc(docs, 2)
        assert v2["content"].startswith("CURRENT: version 2")
        assert LEDGER_CURRENT_TAG in v2["tags"] and v2["metadata"]["ledger_role"] == "current"
        assert (v2["metadata"]["change"], v2["metadata"]["in_force"]) == (
            "response_awaited", "false")
        assert "the event is at 2026-06-15 and awaits the business's response" in v2["content"]
        assert v1["content"].startswith("SUPERSEDED: version 1 is history")
        assert LEDGER_SUPERSEDED_TAG in v1["tags"] and LEDGER_CURRENT_TAG not in v1["tags"]
        assert [d for d in docs.values() if LEDGER_CURRENT_TAG in d["tags"]] == [v2]

    def test_after_confirmation_the_original_is_marked_superseded(self) -> None:
        docs = _docs(_ledger(COMMIT, REQUEST, CONFIRM))
        v1, v3 = _version_doc(docs, 1), _version_doc(docs, 3)
        assert v1["content"].startswith("SUPERSEDED: version 1 is history")
        assert ("Current state (version 3): scheduled, held by the business at 2026-06-15"
                in v1["content"])
        assert LEDGER_SUPERSEDED_TAG in v1["tags"] and LEDGER_CURRENT_TAG not in v1["tags"]
        assert v3["content"].startswith("CURRENT: version 3")
        assert [d for d in docs.values() if LEDGER_CURRENT_TAG in d["tags"]] == [v3]

    def test_confirmation_changes_the_superseded_document_so_it_is_reprojected(self) -> None:
        conn = _ledger(COMMIT, REQUEST)
        before = _version_doc(_docs(conn), 1)
        _record(conn, [CONFIRM])
        after = _version_doc(_docs(conn), 1)
        assert before["document_id"] == after["document_id"]
        assert before["metadata"]["content_sha256"] != after["metadata"]["content_sha256"]

    def test_out_of_order_arrival_current_is_the_latest_instant_not_the_highest_version(self) -> None:
        later = _ev(occurred_at="2026-06-05T09:00:00+00:00", slot_date="2026-06-20")
        earlier = _ev(occurred_at="2026-06-01T09:00:00+00:00", slot_date="2026-06-10")
        docs = _docs(_ledger(later, earlier))              # v1 = later event, v2 = earlier
        assert LEDGER_CURRENT_TAG in _version_doc(docs, 1)["tags"]
        assert LEDGER_SUPERSEDED_TAG in _version_doc(docs, 2)["tags"]

    def test_business_cancellation_is_current_and_the_cancelled_date_is_history(self) -> None:
        cancel = _ev(occurred_at="2026-06-04T09:00:00+00:00", change="cancelled",
                     source_kind="calendar.event.cancelled")
        conn = _ledger(COMMIT, cancel)
        docs = _docs(conn)
        current = [d for d in docs.values() if LEDGER_CURRENT_TAG in d["tags"]]
        assert len(current) == 1 and current[0]["metadata"]["change"] == "cancelled"
        assert current[0]["metadata"]["in_force"] == "false"
        assert "no slot is held (it was 2026-06-10)" in current[0]["content"]

    def test_replay_produces_identical_documents(self) -> None:
        conn = _ledger(COMMIT, REQUEST, CONFIRM)
        first = _docs(conn)
        _record(conn, [COMMIT, REQUEST, CONFIRM])
        assert _docs(conn) == first


# ── Projection: authored prose, strategies, cancellation ──────────────────────

def _committed(p: Pipeline):
    """m1 ingested, the commitment it stood for recorded, then the run that projects both."""
    p.run(content("m1", sent=True, body=COMMIT_BODY, day=1), projection=False)
    p.seed(event(p.contact("c:m1"), "m1", COMMIT_BODY, day=1))
    return p.run()


QUOTED_REPLY = (REQUEST_BODY + "\n\nThanks,\nAlice\n\nOn Mon, 1 Jun 2026, Owner wrote:\n"
                "> Your order ORD-1 is confirmed for delivery on 2024-04-10.")


class TestProjectionCorrections:
    def test_quoted_history_is_not_retained_and_the_original_is_kept(self, tmp_path) -> None:
        p = Pipeline(tmp_path)
        p.run(content("m1", sent=True, body=COMMIT_BODY, day=1),
              content("m2", sent=False, body=QUOTED_REPLY, day=2))
        doc = p.hindsight.docs(p.bank)["sig:gmail_biz:c:m2"]
        assert "Owner wrote" not in doc["content"] and "> Your order" not in doc["content"]
        assert "Could we move order ORD-1" in doc["content"]
        assert doc["metadata"]["text_scope"] == "authored"
        assert doc["metadata"]["quoted_history"] == "omitted"
        conn = connect(p.db)
        payload = conn.execute("SELECT payload FROM signals WHERE external_id='c:m2'").fetchone()[0]
        import json
        loaded = load_content(json.loads(payload), lambda sha: get_blob_raw(
            "gmail_biz", sha, conn))
        conn.close()
        assert "> Your order ORD-1 is confirmed" in loaded.rendered      # evidence intact
        assert doc["metadata"]["content_sha256"] == loaded.sha256
        assert "quoted_history" not in p.hindsight.docs(p.bank)["sig:gmail_biz:c:m1"]["metadata"]

    def test_confirmation_reprojects_the_superseded_ledger_document(self, tmp_path) -> None:
        p = Pipeline(tmp_path)
        p.run(content("m1", sent=True, body=COMMIT_BODY, day=1),
              content("m2", sent=False, body=REQUEST_BODY, day=2))
        alice = p.contact("c:m1")
        p.seed(event(alice, "m1", COMMIT_BODY, day=1), event(alice, "m2", REQUEST_BODY, day=2))
        p.run()
        [cid] = p.commitments()
        docs = p.hindsight.docs(p.bank)
        assert LEDGER_CURRENT_TAG in docs[f"ledger:{cid}:v2"]["tags"]
        superseded = docs[f"ledger:{cid}:v1"]
        assert LEDGER_SUPERSEDED_TAG in superseded["tags"]
        p.run(content("m3", sent=True, body=CONFIRM_BODY, day=3))
        p.seed(event(alice, "m3", CONFIRM_BODY, day=3))
        p.run()
        docs = p.hindsight.docs(p.bank)
        assert LEDGER_SUPERSEDED_TAG in docs[f"ledger:{cid}:v1"]["tags"]
        assert LEDGER_SUPERSEDED_TAG in docs[f"ledger:{cid}:v2"]["tags"]
        assert LEDGER_CURRENT_TAG in docs[f"ledger:{cid}:v3"]["tags"]
        # v1 names the current state, so the confirmation re-projected it.
        assert (docs[f"ledger:{cid}:v1"]["metadata"]["content_sha256"]
                != superseded["metadata"]["content_sha256"])
        assert p.hindsight.unknown_strategy_retains == []

    def test_every_submitted_strategy_is_registered(self, tmp_path) -> None:
        p = Pipeline(tmp_path)
        _committed(p)
        assert {i["strategy"] for i in p.hindsight.retained[p.bank]} == {"prose", "structured-no-llm"}
        assert p.hindsight.unknown_strategy_retains == []

    def test_an_unregistered_strategy_is_never_submitted(self, tmp_path, monkeypatch) -> None:
        from olo import projection
        real = projection.olo_strategies
        monkeypatch.setattr(projection, "olo_strategies",
                            lambda role="counterparty": {k: v for k, v in real(role).items()
                                                         if k != "prose"})
        p = Pipeline(tmp_path)
        r = _committed(p)
        assert r.projection["unregistered_strategy"] == 1
        assert all(i["strategy"] != "prose" for i in p.hindsight.retained[p.bank])
        assert p.hindsight.unknown_strategy_retains == []

    def test_cancellation_reports_documents_it_did_not_roll_back(self, tmp_path) -> None:
        clock = Clock()
        p = Pipeline(tmp_path)
        p.hindsight.next_status = "processing"
        p.run(content("m1", sent=True, body="Thanks for the call today.", day=1), clock=clock)
        clock.advance(minutes=61)
        r = p.run(clock=clock)
        assert r.projection["cancelled"] == 1
        assert r.projection["cancelled_persisted"] == 1          # the fake kept the document
        conn = connect(p.db)
        detail = conn.execute(
            "SELECT detail FROM hindsight_operations WHERE status='cancelled'").fetchone()[0]
        conn.close()
        assert "not a rollback" in detail and "sig:gmail_biz:c:m1" in detail
        assert "cancelled" in _ops(p).values()

    def test_cancellation_reports_absent_documents_as_absent(self, tmp_path) -> None:
        clock = Clock()
        p = Pipeline(tmp_path)
        p.hindsight.next_status = "processing"
        p.run(content("m1", sent=True, body="Thanks for the call today.", day=1), clock=clock)
        p.hindsight.retained[p.bank] = []                        # nothing reached the server
        clock.advance(minutes=61)
        r = p.run(clock=clock)
        assert r.projection["cancelled_persisted"] == 0
        conn = connect(p.db)
        detail = conn.execute(
            "SELECT detail FROM hindsight_operations WHERE status='cancelled'").fetchone()[0]
        conn.close()
        assert "persisted on server none" in detail and "absent ['sig:gmail_biz:c:m1']" in detail
