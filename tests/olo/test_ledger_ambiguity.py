"""Provider keys and email commitments on the same day (hostile audit, post-audit batch 3).

A provider (``gcal:``) key is carried by calendar events only, and a calendar
event never claims an email commitment that falls on its day.
"""
from __future__ import annotations

import sqlite3

import pytest

from olo.ledger import LedgerEvent, OutcomeKind, apply_event, migrate
from olo.store import connect

NOW = "2026-11-26T12:00:00.000000Z"
ALICE = "cid_alice"


@pytest.fixture()
def db(tmp_path) -> sqlite3.Connection:
    from olo.store import migrate as migrate_store
    conn = connect(tmp_path / "olo.db")
    migrate_store(conn)
    migrate(conn)
    return conn


def ev(doc: str, action: str, *, contact=ALICE, thread="", key="", confirmed=None,
       prior=None, proposed=None, actor=None, day=1) -> LedgerEvent:
    return LedgerEvent(
        event_type="delivery", contact_id=contact, business_key=key, source_doc_id=doc,
        source_kind="email.content", occurred_at=f"2024-03-{day:02d}T09:00:00+00:00",
        actor_role=actor or ("customer" if action == "request_change" else "business"),
        action=action, confirmed_date=confirmed, prior_confirmed_date=prior,
        proposed_date=proposed, thread_id=thread, notes=f"sig:{doc}")


def apply(db, event) -> OutcomeKind:
    out = apply_event(db, event, recorded_at=NOW).outcome
    db.commit()
    return out


class TestProviderKeys:
    def test_a_provider_key_from_an_email_is_invalid(self, db) -> None:
        bad = ev("x1", "commit", key="gcal:primary:e1", confirmed="2024-04-10")
        assert apply(db, bad) == OutcomeKind.INVALID

    def test_a_calendar_event_never_claims_a_same_day_email_commitment(self, db) -> None:
        apply(db, ev("d1", "commit", key="ORD-1", confirmed="2024-04-10"))
        cal = LedgerEvent(
            event_type="delivery", contact_id=ALICE, business_key="gcal:primary:e1",
            source_doc_id="gcal:primary:e1@1", source_kind="calendar.event.changed",
            occurred_at="2024-03-02T09:00:00+00:00", actor_role="business", action="commit",
            confirmed_date="2024-04-10", thread_id="gcal:primary:e1")
        assert apply(db, cal) == OutcomeKind.CREATED
        assert db.execute("SELECT COUNT(*) FROM commitments").fetchone()[0] == 2
