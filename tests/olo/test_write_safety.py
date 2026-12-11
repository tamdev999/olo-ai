"""tests/olo/test_write_safety.py — S5 part 1: remaining write-safety gaps.

  * ledger chronology compares UTC instants, never timestamp text (L7).

(The DeepSeek model-function and token-budget cases went with olo/deepseek.py in X0.5: no
worker-side generative call exists until X2, which builds it behind the model-access seam.)
"""
from __future__ import annotations

import sqlite3

import pytest

from olo.ledger import (
    LedgerEvent,
    OutcomeKind,
    apply_event,
    get_current_state,
    get_pending_proposal,
    migrate,
    utc_instant,
)

pytestmark = pytest.mark.not_integration

T = "2026-01-01T00:00:00+00:00"


# ── UTC chronology in the ledger ──────────────────────────────────────────────

def _ev(**kw) -> LedgerEvent:
    base: dict = dict(
        event_type="delivery", contact_id="cid_a", business_key="K", source_doc_id="d1",
        source_kind="email.sent", occurred_at="2026-04-01T00:00:00+00:00",
        actor_role="business", action="commit", confirmed_date="2026-04-10",
    )
    base.update(kw)
    return LedgerEvent(**base)


@pytest.fixture()
def db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    return conn


class TestUtcChronology:
    def test_l7_mixed_offsets_order_by_instant(self, db) -> None:
        # commit at 2026-04-02T04:00Z (written as 23:00-05:00 the day before)
        # is LATER than the confirm_change at 01:00Z; text order says otherwise.
        a = apply_event(db, _ev(occurred_at="2026-04-01T23:00:00-05:00"), recorded_at=T)
        apply_event(db, _ev(source_doc_id="d2", action="confirm_change",
                            confirmed_date="2026-04-20", prior_confirmed_date="2026-04-10",
                            occurred_at="2026-04-02T01:00:00+00:00"), recorded_at=T)
        assert get_current_state(db, a.commitment_id)["scheduled_date"] == "2026-04-10"

    def test_z_and_offset_forms_of_one_instant_tie_break_by_version(self, db) -> None:
        a = apply_event(db, _ev(occurred_at="2026-04-02T01:00:00Z"), recorded_at=T)
        apply_event(db, _ev(source_doc_id="d2", action="confirm_change",
                            confirmed_date="2026-04-20", prior_confirmed_date="2026-04-10",
                            occurred_at="2026-04-02T01:00:00+00:00"), recorded_at=T)
        assert get_current_state(db, a.commitment_id)["scheduled_date"] == "2026-04-20"

    def test_pending_proposal_suppression_uses_instants(self, db) -> None:
        a = apply_event(db, _ev(occurred_at="2026-04-02T10:00:00+00:00"), recorded_at=T)
        # Customer request at 09:00Z (written in +05:00 as 14:00) predates the
        # later confirmed reaffirm at 09:30Z.
        apply_event(db, _ev(source_doc_id="d2", actor_role="customer",
                            action="request_change", confirmed_date=None,
                            proposed_date="2026-04-15", prior_confirmed_date="2026-04-10",
                            occurred_at="2026-04-02T14:00:00+05:00"), recorded_at=T)
        state = get_current_state(db, a.commitment_id)
        assert state["pending_action"] is None      # predates the confirmed commit
        assert get_pending_proposal(db, a.commitment_id)["proposed_date"] == "2026-04-15"

    def test_stored_timestamps_are_not_rewritten(self, db) -> None:
        a = apply_event(db, _ev(occurred_at="2026-04-01T23:00:00-05:00"), recorded_at=T)
        assert get_current_state(db, a.commitment_id)["occurred_at"] == "2026-04-01T23:00:00-05:00"

    @pytest.mark.parametrize("bad", ["2026-04-01T00:00:00", "2026-04-01", "yesterday"])
    def test_timestamp_without_offset_is_invalid(self, db, bad: str) -> None:
        res = apply_event(db, _ev(occurred_at=bad), recorded_at=T)
        assert res.outcome == OutcomeKind.INVALID and "occurred_at" in res.message

    def test_utc_instant(self) -> None:
        assert utc_instant("2026-04-01T23:00:00-05:00") == utc_instant("2026-04-02T04:00:00Z")
        assert utc_instant("2026-04-01T23:00:00") is None
