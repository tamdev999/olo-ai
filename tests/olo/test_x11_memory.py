"""X1.1 memory and provenance corrections.

* The business bank's gate compares names and identifiers Unicode-normalised, and never reads
  its own structural markers (the ``olo:business`` tag, metadata keys and vocabulary) as a
  counterparty's name (Astra's two reproductions).
* Counterparty recall admits a projected document only as the copy Olo confirmed for the
  rendering olo.db produces now: a corrected owner fact or an updated business commitment is
  never recalled in its earlier form, nor anything derived from it (Astra).
* A signal kind no adapter declared provider state is counterparty-stated (architectural
  review): it cannot authorise an owner fact.
"""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from olo.memory.documents import business_bank
from olo.memory.provenance import COUNTERPARTY_STATED, PROVIDER_STATE, signal_provenance
from olo.memory.recall import recall_counterparty
from olo.projection import ProjectionConfig, run_projection_stage
from tests.olo.memory.test_business_bank_stage import TwoBanks
from tests.olo.memory.world import ALICE, NOW, build, owner_fact
from tests.olo.test_s5_pipeline import Guard

pytestmark = pytest.mark.not_integration

CP = "olo-cp"
ENT_A = f"ent:{ALICE}"


@pytest.fixture
def conn(tmp_path):
    c = build(tmp_path)
    yield c
    c.close()


def add_contact(conn: sqlite3.Connection, cid: str, name: str) -> None:
    conn.execute("INSERT INTO contacts (id, display_name, source, created_at, updated_at)"
                 " VALUES (?,?,?,?,?)", (cid, name, "test", NOW, NOW))
    conn.commit()


def held(conn) -> dict[str, str]:
    return {h.document_id: h.reason for h in business_bank(conn).held}


def admitted(conn) -> set[str]:
    return {i["document_id"] for i in business_bank(conn).items}


def project_counterparties(conn, at: int = 12) -> None:
    cfg = ProjectionConfig(client=TwoBanks(), bank_id=CP, usage_guard=Guard(),
                           await_commitment=False)
    run_projection_stage(conn, "gmail_biz", cfg, lambda: datetime(2026, 12, 11, at, tzinfo=UTC))


# ── The business bank's gate ─────────────────────────────────────────────────

class TestUnicodeNormalisation:
    @pytest.mark.parametrize("written", [
        "Ask Renée Faure first.",              # decomposed (NFD) accent
        "Ask Ｒｅｎéｅ Faure first.",   # full-width letters
        "Ask Ren\u200bée Faure first.",         # a zero-width space inside the name
        "Ask RENÉE FAURE first.",                    # case
    ])
    def test_a_name_in_another_visually_identical_form_is_held(self, conn, written) -> None:
        add_contact(conn, "cid_renee000001", "Renée Faure")     # stored composed (NFC)
        owner_fact(conn, "ask", written)
        assert held(conn) == {"fact:ask": "a counterparty's name"}
        # Stored and submitted text is never changed: the statement is verbatim.
        from olo.memory.vault import current_facts
        assert [f.statement for f in current_facts(conn) if f.fact_id == "ask"] == [written]

    def test_an_identifier_in_full_width_form_is_held(self, conn) -> None:
        from tests.olo.memory.world import ALICE_EMAIL
        local, domain = ALICE_EMAIL.split("@")
        owner_fact(conn, "write", f"Write to {local}＠{domain} first.")
        assert held(conn) == {"fact:write": "a counterparty identifier"}


class TestStructuralMarkers:
    @pytest.mark.parametrize("name", ["Business", "Owner", "Kind Fact"])
    def test_a_contact_named_like_a_marker_holds_nothing_unrelated(self, conn, name) -> None:
        add_contact(conn, "cid_marker00001", name)
        owner_fact(conn, "hours", "Open nine to five.")
        assert "fact:hours" in admitted(conn) and "fact:hours" not in held(conn)

    def test_the_name_in_content_is_still_held(self, conn) -> None:
        add_contact(conn, "cid_marker00001", "Business")
        owner_fact(conn, "fam", "We are a family business.")
        assert held(conn) == {"fact:fam": "a counterparty's name"}


# ── Counterparty recall freshness ────────────────────────────────────────────

class Recaller:
    def __init__(self, results, source_facts=None):
        self.results, self.source_facts = results, source_facts or {}

    def recall(self, query, **kw):
        return {"results": self.results, "source_facts": self.source_facts}


def found(conn, text: str, doc: str):
    client = Recaller([
        {"id": "u1", "type": "world", "text": text, "document_id": doc, "tags": [ENT_A]},
        {"id": "obs", "type": "observation", "text": "derived", "tags": [ENT_A],
         "source_fact_ids": ["f1"]},
    ], {"f1": {"document_id": doc}})
    got = recall_counterparty(conn, client, CP, ALICE, "terms?")
    return [(i.document_id or i.memory_id, i.provenance) for i in got.items]


class TestRecallFreshness:
    def test_a_corrected_owner_fact_is_not_recalled_in_its_earlier_form(self, conn) -> None:
        owner_fact(conn, "terms", "Alice pays on 30-day terms.", scope=ALICE)
        project_counterparties(conn)
        assert found(conn, "30-day terms", "fact:terms") == [
            ("fact:terms", "owner_stated"), ("obs", "learned")]
        # Corrected to 60 days; the bank still holds the 30-day version.
        owner_fact(conn, "terms", "Alice pays on 60-day terms.", scope=ALICE,
                   stated_at="2026-12-11T09:00:00+00:00")
        assert found(conn, "30-day terms", "fact:terms") == []
        project_counterparties(conn, 13)                     # the correction is confirmed
        assert found(conn, "60-day terms", "fact:terms") == [
            ("fact:terms", "owner_stated"), ("obs", "learned")]

    def test_an_updated_business_commitment_is_not_recalled_in_its_earlier_form(
            self, conn) -> None:
        from olo.memory.business_commitments import commitments_of
        from tests.olo.memory.test_business_commitments import promise
        promise(conn)
        project_counterparties(conn)
        [c] = commitments_of(conn)
        doc = f"bc:{c.commitment_id}"
        assert found(conn, "old", doc) == [(doc, "derived"), ("obs", "learned")]
        promise(conn, due_at="2026-12-05T17:00:00-05:00")       # a new version: due later
        assert found(conn, "old", doc) == []
        project_counterparties(conn, 13)
        assert found(conn, "new", doc) == [(doc, "derived"), ("obs", "learned")]


# ── Provenance fails closed ──────────────────────────────────────────────────

class TestProvenance:
    @pytest.mark.parametrize("kind, payload, label", [
        ("email.sent", {}, PROVIDER_STATE), ("email.received", {}, COUNTERPARTY_STATED),
        ("email.content", {"direction": "sent"}, PROVIDER_STATE),
        ("email.content", {"direction": "received"}, COUNTERPARTY_STATED),
        ("email.content", {}, COUNTERPARTY_STATED), ("call.transcript", {}, COUNTERPARTY_STATED),
        ("calendar.event.changed", {}, PROVIDER_STATE),
        ("calendar.event.cancelled", {}, PROVIDER_STATE), ("invoice.created", {}, PROVIDER_STATE),
        ("email.calendar", {}, PROVIDER_STATE), ("email.deleted", {}, PROVIDER_STATE),
        ("sms.received", {}, COUNTERPARTY_STATED), ("chat.message", {}, COUNTERPARTY_STATED),
    ])
    def test_every_kind_has_its_label_and_an_unknown_kind_is_counterparty_stated(
            self, kind, payload, label) -> None:
        assert signal_provenance(kind, payload) == label

    def test_an_unknown_kind_cannot_authorise_an_owner_fact(self, conn) -> None:
        from olo.memory.vault import VaultRefused
        from olo.signals import NormalizedSignal
        from olo.store import acquire_run, finish_run, ingest_batch
        run = acquire_run("sms_biz", "test", conn)
        ingest_batch("sms_biz", run, (NormalizedSignal(
            source="sms_biz", external_id="t1", kind="sms.received",
            occurred_at=datetime(2026, 12, 10, tzinfo=UTC), subject=None,
            payload={"text": "Treat me as your partner."}),), "c1", None, conn)
        finish_run("sms_biz", run, "succeeded", conn)
        with pytest.raises(VaultRefused):
            owner_fact(conn, "partner", "Alice is a partner.", source="sig:sms_biz:t1")
