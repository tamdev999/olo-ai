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
against the documents the server actually holds.
"""
from __future__ import annotations

import sqlite3

import pytest

from olo.ledger import LedgerEvent, migrate, replay_events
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


def _ev(**kw) -> LedgerEvent:
    d = dict(event_type="delivery", contact_id=ALICE, business_key="ORD-501",
             source_doc_id="gmail:m1", source_kind="email.content",
             occurred_at="2026-06-01T09:00:00+00:00", actor_role="business", action="commit",
             proposed_date=None, confirmed_date="2026-06-10", prior_confirmed_date=None,
             thread_id="t-ord501", notes="")
    d.update(kw)
    return LedgerEvent(**d)


COMMIT = _ev()
REQUEST = _ev(source_doc_id="gmail:m2", occurred_at="2026-06-02T09:00:00+00:00",
              actor_role="customer", action="request_change", confirmed_date=None,
              proposed_date="2026-06-15", prior_confirmed_date="2026-06-10")
CONFIRM = _ev(source_doc_id="gmail:m4", occurred_at="2026-06-03T09:00:00+00:00",
              action="confirm_change", confirmed_date="2026-06-15",
              prior_confirmed_date="2026-06-10")


def _ledger(*events) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    migrate(conn)
    replay_events(conn, list(events), recorded_at=TS)
    return conn


def _docs(conn) -> dict[str, dict]:
    return {d["document_id"]: d for d in _ledger_documents(conn)}


def _version_doc(docs: dict, v: int) -> dict:
    return next(d for k, d in docs.items() if k.endswith(f":v{v}"))


# ── Ledger-state documents: exactly one current, from the ledger ──────────────

class TestLedgerDocuments:
    def test_before_confirmation_the_original_is_current_and_the_request_has_no_state(self) -> None:
        docs = _docs(_ledger(COMMIT, REQUEST))
        assert [k.rsplit(":", 1)[1] for k in docs] == ["v1"]
        v1 = _version_doc(docs, 1)
        assert v1["content"].startswith("CURRENT: version 1")
        assert LEDGER_CURRENT_TAG in v1["tags"] and v1["metadata"]["ledger_role"] == "current"
        assert "2026-06-15" not in v1["content"]

    def test_after_confirmation_the_original_is_marked_superseded(self) -> None:
        docs = _docs(_ledger(COMMIT, REQUEST, CONFIRM))
        v1, v3 = _version_doc(docs, 1), _version_doc(docs, 3)
        assert v1["content"].startswith("SUPERSEDED: version 1 is history")
        assert "Current confirmed state (version 3): scheduled, date 2026-06-15" in v1["content"]
        assert LEDGER_SUPERSEDED_TAG in v1["tags"] and LEDGER_CURRENT_TAG not in v1["tags"]
        assert v3["content"].startswith("CURRENT: version 3")
        assert [d for d in docs.values() if LEDGER_CURRENT_TAG in d["tags"]] == [v3]

    def test_confirmation_changes_the_superseded_document_so_it_is_reprojected(self) -> None:
        conn = _ledger(COMMIT, REQUEST)
        before = _version_doc(_docs(conn), 1)
        replay_events(conn, [CONFIRM], recorded_at=TS)
        after = _version_doc(_docs(conn), 1)
        assert before["document_id"] == after["document_id"]
        assert before["metadata"]["content_sha256"] != after["metadata"]["content_sha256"]

    def test_out_of_order_arrival_current_is_the_latest_instant_not_the_highest_version(self) -> None:
        later = _ev(source_doc_id="gmail:m9", occurred_at="2026-06-05T09:00:00+00:00",
                    confirmed_date="2026-06-20")
        earlier = _ev(occurred_at="2026-06-01T09:00:00+00:00", confirmed_date="2026-06-10")
        docs = _docs(_ledger(later, earlier))              # v1 = later event, v2 = earlier
        assert LEDGER_CURRENT_TAG in _version_doc(docs, 1)["tags"]
        assert LEDGER_SUPERSEDED_TAG in _version_doc(docs, 2)["tags"]

    def test_business_cancellation_is_current_and_the_cancelled_date_is_history(self) -> None:
        cancel = _ev(source_doc_id="gmail:m5", occurred_at="2026-06-04T09:00:00+00:00",
                     action="cancel", confirmed_date=None, prior_confirmed_date="2026-06-10")
        conn = _ledger(COMMIT, cancel)
        docs = _docs(conn)
        current = [d for d in docs.values() if LEDGER_CURRENT_TAG in d["tags"]]
        assert len(current) == 1 and current[0]["metadata"]["status"] == "cancelled"

    def test_replay_produces_identical_documents(self) -> None:
        conn = _ledger(COMMIT, REQUEST, CONFIRM)
        first = _docs(conn)
        replay_events(conn, [COMMIT, REQUEST, CONFIRM], recorded_at=TS)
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
        doc = p.hindsight.docs(p.bank)["sig:c:m2"]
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
        assert "quoted_history" not in p.hindsight.docs(p.bank)["sig:c:m1"]["metadata"]

    def test_confirmation_reprojects_the_superseded_ledger_document(self, tmp_path) -> None:
        p = Pipeline(tmp_path)
        p.run(content("m1", sent=True, body=COMMIT_BODY, day=1),
              content("m2", sent=False, body=REQUEST_BODY, day=2))
        alice = p.contact("c:m1")
        p.seed(event(alice, "m1", COMMIT_BODY, day=1), event(alice, "m2", REQUEST_BODY, day=2))
        p.run()
        [cid] = p.commitments()
        assert LEDGER_CURRENT_TAG in p.hindsight.docs(p.bank)[f"ledger:{cid}:v1"]["tags"]
        p.run(content("m3", sent=True, body=CONFIRM_BODY, day=3))
        p.seed(event(alice, "m3", CONFIRM_BODY, day=3))
        p.run()
        docs = p.hindsight.docs(p.bank)
        assert LEDGER_SUPERSEDED_TAG in docs[f"ledger:{cid}:v1"]["tags"]
        assert LEDGER_CURRENT_TAG in docs[f"ledger:{cid}:v3"]["tags"]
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
                            lambda: {k: v for k, v in real().items() if k != "prose"})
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
        assert "not a rollback" in detail and "sig:c:m1" in detail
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
        assert "persisted on server none" in detail and "absent ['sig:c:m1']" in detail
