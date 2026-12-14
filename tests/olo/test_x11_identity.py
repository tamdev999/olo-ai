"""X1.1 identity corrections, through the production ingestion path (run_source).

* A1 — a disputed identifier stays ambiguous all the way through ingestion: the identity stage
  never creates or adopts a contact for it, a signal payload never rewrites an established
  contact (name, organisation, source), and so the business bank's name gate keeps holding an
  owner fact that names that contact.  The same holds when the run's rolodex index is stale:
  a contact or a dispute another writer committed after the index was read.
* A4 — an identifier its CRM source revoked from one contact can be assigned by that same
  source to another, without weakening conflict detection.
"""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from olo.adapters import FetchBatch
from olo.adapters.contacts import migrate_contacts, populate_contacts_from_crm
from olo.ledger import migrate as migrate_ledger
from olo.memory.documents import business_bank
from olo.memory.schema import migrate as migrate_memory
from olo.memory.timeline import timeline
from olo.memory.vault import bind_owner, state_fact
from olo.runner import run_source
from olo.signals import NormalizedSignal
from olo.store import connect, migrate

pytestmark = pytest.mark.not_integration

SOURCE = "gmail_owner"
OWNER = "owner@biz.example"
SHARED = "shared@acme.example"
PHONE = "+14155550101"
ALICE, BOB = "cid_alice0000000000000000", "cid_bob00000000000000000000"
NOW = "2026-12-13T10:00:00.000000Z"
ALICE_CRM = {"contact_id": ALICE, "canonical_email": SHARED, "display_name": "Alice Chen",
             "organization_name": "Acme Corp", "identifiers": [("email", SHARED), ("phone", PHONE)]}


class Adapter:
    """Serves the queued signals once."""

    def __init__(self, *signals: NormalizedSignal) -> None:
        self.source, self.queue, self.n = SOURCE, list(signals), 0

    def fetch(self, cursor, *, limit):
        batch, self.queue = self.queue, []
        self.n += 1
        return FetchBatch(signals=batch, has_more=False, next_cursor=f"c{self.n}")


def email_from(sid: str, address: str, name: str = "Someone") -> NormalizedSignal:
    return NormalizedSignal(
        source=SOURCE, external_id=sid, kind="email.received",
        occurred_at=datetime(2026, 12, 1, tzinfo=UTC), subject=None,
        payload={"headers": {"from": [{"email": address, "name": name}],
                             "to": [{"email": OWNER, "name": "Owner"}]}})


def call_from(sid: str, phone: str) -> NormalizedSignal:
    return NormalizedSignal(source=SOURCE, external_id=sid, kind="call.transcript",
                            occurred_at=datetime(2026, 12, 1, tzinfo=UTC), subject=None,
                            payload={"phone": phone})


def database(tmp_path: Path) -> Path:
    db = tmp_path / "olo.db"
    conn = connect(db)
    migrate(conn)
    migrate_contacts(conn)
    migrate_ledger(conn)
    migrate_memory(conn)
    populate_contacts_from_crm([ALICE_CRM], conn, source="crm_v1")
    conn.close()
    return db


def crm_row(conn: sqlite3.Connection, cid: str) -> tuple:
    return tuple(conn.execute(
        "SELECT c.display_name, o.name, c.source FROM contacts c"
        " LEFT JOIN organizations o ON o.id = c.organization_id WHERE c.id=?", (cid,)).fetchone())


def resolution(conn: sqlite3.Connection) -> dict[str, tuple]:
    return {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT signal_id, identity_status, contact_id FROM signal_resolution")}


def dispute(conn: sqlite3.Connection) -> None:
    """Bob, from another CRM, claims Alice's email and phone: both become disputed."""
    populate_contacts_from_crm([{
        "contact_id": BOB, "canonical_email": "bob@override.example", "display_name": "Bob Override",
        "organization_name": "Override Org", "identifiers": [("email", SHARED), ("phone", PHONE)],
    }], conn, source="crm_v2")
    assert conn.execute("SELECT COUNT(*) FROM identifier_conflicts"
                        " WHERE resolved_contact_id IS NULL").fetchone()[0] == 2


class TestDisputedIdentifiersStayAmbiguous:
    def test_a_disputed_email_and_phone_never_reach_a_claimant(self, tmp_path) -> None:
        db = database(tmp_path)
        conn = connect(db)
        dispute(conn)
        # An owner fact naming Alice is held from the business bank by her CRM name.
        bind_owner(conn, OWNER, verified_via="test", now=NOW)
        state_fact(conn, "f1", "Give Alice Chen at Acme Corp priority.", author=OWNER,
                   approver=OWNER, approval="test", source_handle="owner:test", stated_at=NOW,
                   recorded_at=NOW)
        before = business_bank(conn)
        assert ([i["document_id"] for i in before.items], [h.document_id for h in before.held]) \
            == ([], ["fact:f1"])
        contacts_before = conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]
        conn.close()

        result = run_source(Adapter(email_from("e1", SHARED, "Mallory"), call_from("p1", PHONE)),
                            db_path=db)
        assert result.status == "succeeded"

        conn = connect(db)
        try:
            assert resolution(conn) == {"e1": ("ambiguous", None), "p1": ("ambiguous", None)}
            # No contact created or adopted; Alice's CRM row is the CRM's.
            assert conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0] == contacts_before
            assert crm_row(conn, ALICE) == ("Alice Chen", "Acme Corp", "crm_v1")
            assert not [e for e in timeline(conn, ALICE) if e.handle.startswith("sig:")]
            assert not [e for e in timeline(conn, BOB) if e.handle.startswith("sig:")]
            after = business_bank(conn)
            assert [h.document_id for h in after.held] == ["fact:f1"]
            assert after.items == []
        finally:
            conn.close()


class TestStaleIndex:
    def test_a_contact_missing_from_a_stale_index_is_returned_unchanged(
            self, tmp_path, monkeypatch) -> None:
        """The run's index does not have Alice (a CRM sync committed after it was read): the
        signal still resolves to her, and her CRM name, organisation and source stay."""
        from olo.adapters import contacts
        db = database(tmp_path)
        # Every index read misses her: the stage finds her only inside its write transaction.
        monkeypatch.setattr(contacts, "load_contact_index", lambda conn: ({}, {}))
        result = run_source(Adapter(email_from("e1", SHARED, "Payload Name")), db_path=db)
        assert result.status == "succeeded"
        conn = connect(db)
        try:
            assert resolution(conn) == {"e1": ("resolved", ALICE)}
            assert crm_row(conn, ALICE) == ("Alice Chen", "Acme Corp", "crm_v1")
            assert conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM contact_name_history").fetchone()[0] == 0
        finally:
            conn.close()

    def test_a_dispute_committed_after_the_index_was_read_is_never_bypassed(
            self, tmp_path, monkeypatch) -> None:
        """Another writer disputes Alice's email after the run read the rolodex index: the
        signal is never attributed to her.  (X2: an email is settled from the rolodex tables
        inside its own write transaction, so it is recorded ambiguous at once; before X2 it was
        left pending for the next run.)"""
        from olo.adapters import contacts
        db = database(tmp_path)
        real = contacts.load_contact_index
        injected = []

        def read_then_dispute(*a, **k):
            out = real(*a, **k)
            if not injected:
                injected.append(True)
                other = connect(db)          # a concurrent CRM sync, on its own connection
                dispute(other)
                other.close()
            return out

        monkeypatch.setattr(contacts, "load_contact_index", read_then_dispute)
        run_source(Adapter(email_from("e1", SHARED)), db_path=db)
        conn = connect(db)
        try:
            assert resolution(conn)["e1"] in (("pending", None), ("ambiguous", None))
        finally:
            conn.close()
        monkeypatch.setattr(contacts, "load_contact_index", real)
        run_source(Adapter(), db_path=db)
        conn = connect(db)
        try:
            assert resolution(conn) == {"e1": ("ambiguous", None)}
            assert crm_row(conn, ALICE) == ("Alice Chen", "Acme Corp", "crm_v1")
        finally:
            conn.close()

    def test_an_undisputed_new_counterparty_still_gets_a_contact(self, tmp_path) -> None:
        db = database(tmp_path)
        run_source(Adapter(email_from("e1", "new@customer.example", "New Customer")), db_path=db)
        conn = connect(db)
        try:
            status, cid = resolution(conn)["e1"]
            assert status == "resolved" and cid not in (ALICE, BOB)
            assert crm_row(conn, cid) == ("New Customer", None, SOURCE)
        finally:
            conn.close()


class TestRevokedIdentifierReassignment:
    def test_the_same_source_reassigns_an_identifier_it_revoked(self, tmp_path) -> None:
        conn = connect(tmp_path / "olo.db")
        migrate(conn)
        migrate_contacts(conn)
        desk = "desk@acme.example"
        alice = {"contact_id": ALICE, "canonical_email": SHARED, "display_name": "Alice Chen",
                 "organization_name": "Acme Corp", "identifiers": [("email", SHARED), ("email", desk)]}
        populate_contacts_from_crm([alice], conn, source="crm_sync")
        # The CRM's snapshot no longer gives Alice the desk address: revoked.
        populate_contacts_from_crm([{**alice, "identifiers": [("email", SHARED)]}], conn,
                                   source="crm_sync", snapshot_mode=True)
        # The same CRM now gives it to Bob: assigned, not an IntegrityError.
        populate_contacts_from_crm([{"contact_id": BOB, "canonical_email": desk,
                                     "display_name": "Bob Baker", "organization_name": "Acme Corp",
                                     "identifiers": [("email", desk)]}], conn, source="crm_sync")
        active = conn.execute("SELECT contact_id FROM contact_identifiers WHERE identifier_value=?"
                              " AND revoked_at IS NULL", (desk,)).fetchall()
        assert [r[0] for r in active] == [BOB]
        history = [tuple(r) for r in conn.execute(
            "SELECT contact_id, event_type FROM identifier_ownership_history"
            " WHERE identifier_value=? ORDER BY id", (desk,))]
        assert history[-2:] == [(ALICE, "revoked"), (BOB, "assigned")]
        assert conn.execute("SELECT COUNT(*) FROM identifier_conflicts").fetchone()[0] == 0
        conn.close()

    def test_an_active_claim_is_still_a_conflict(self, tmp_path) -> None:
        conn = connect(tmp_path / "olo.db")
        migrate(conn)
        migrate_contacts(conn)
        populate_contacts_from_crm([ALICE_CRM], conn, source="crm_sync")
        populate_contacts_from_crm([{"contact_id": BOB, "canonical_email": SHARED,
                                     "display_name": "Bob Baker", "organization_name": "",
                                     "identifiers": [("email", SHARED)]}], conn, source="crm_sync")
        assert [r[0] for r in conn.execute(
            "SELECT contact_id FROM contact_identifiers WHERE identifier_value=?"
            " AND revoked_at IS NULL", (SHARED,))] == [ALICE]
        assert conn.execute("SELECT COUNT(*) FROM identifier_conflicts WHERE new_contact_id=?"
                            " AND resolved_contact_id IS NULL", (BOB,)).fetchone()[0] == 1
        conn.close()
