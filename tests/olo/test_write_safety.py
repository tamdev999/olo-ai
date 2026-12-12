"""tests/olo/test_write_safety.py — S5 part 1: remaining write-safety gaps.

  * provider-record chronology compares UTC instants, never timestamp text (L7).

(The DeepSeek model-function and token-budget cases went with olo/deepseek.py in X0.5: no
worker-side generative call exists until X2, which builds it behind the model-access seam.)
"""
from __future__ import annotations

import sqlite3

import pytest

from olo.ledger import (
    STATUS_SCHEDULED,
    OutcomeKind,
    ProviderRevision,
    get_current_state,
    migrate,
    record,
    utc_instant,
)

pytestmark = pytest.mark.not_integration

T = "2026-01-01T00:00:00+00:00"
KEY = "gcal:owner@biz.example:k"


# ── UTC chronology in the provider records ────────────────────────────────────

def _rev(**kw) -> ProviderRevision:
    base: dict = dict(
        provider_key=KEY, contact_id="cid_a", change="scheduled", source_doc_id="d1",
        source_kind="calendar.event.changed", occurred_at="2026-04-01T00:00:00+00:00",
        slot_date="2026-04-10",
    )
    base.update(kw)
    return ProviderRevision(**base)


@pytest.fixture()
def db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    return conn


class TestUtcChronology:
    def test_l7_mixed_offsets_order_by_instant(self, db) -> None:
        # scheduled at 2026-04-02T04:00Z (written as 23:00-05:00 the day before)
        # is LATER than the reschedule at 01:00Z; text order says otherwise.
        a = record(db, _rev(occurred_at="2026-04-01T23:00:00-05:00"), recorded_at=T)
        record(db, _rev(source_doc_id="d2", change="rescheduled", slot_date="2026-04-20",
                        occurred_at="2026-04-02T01:00:00+00:00"), recorded_at=T)
        assert get_current_state(db, a.record_id)["scheduled_date"] == "2026-04-10"

    def test_z_and_offset_forms_of_one_instant_tie_break_by_version(self, db) -> None:
        a = record(db, _rev(occurred_at="2026-04-02T01:00:00Z"), recorded_at=T)
        record(db, _rev(source_doc_id="d2", change="rescheduled", slot_date="2026-04-20",
                        occurred_at="2026-04-02T01:00:00+00:00"), recorded_at=T)
        assert get_current_state(db, a.record_id)["scheduled_date"] == "2026-04-20"

    def test_awaited_response_is_ordered_by_instant(self, db) -> None:
        a = record(db, _rev(occurred_at="2026-04-02T10:00:00+00:00"), recorded_at=T)
        # A withdrawn acceptance at 09:00Z (written in +05:00 as 14:00) predates the
        # held slot recorded at 10:00Z: it withdraws nothing.
        late = record(db, _rev(source_doc_id="d2", change="response_awaited",
                               slot_date="2026-04-15",
                               occurred_at="2026-04-02T14:00:00+05:00"), recorded_at=T)
        assert late.outcome == OutcomeKind.UPDATED
        state = get_current_state(db, a.record_id)
        assert state["status"] == STATUS_SCHEDULED
        assert state["scheduled_date"] == "2026-04-10"
        assert state["held_date"] is None

    def test_stored_timestamps_are_not_rewritten(self, db) -> None:
        a = record(db, _rev(occurred_at="2026-04-01T23:00:00-05:00"), recorded_at=T)
        assert get_current_state(db, a.record_id)["occurred_at"] == "2026-04-01T23:00:00-05:00"

    @pytest.mark.parametrize("bad", ["2026-04-01T00:00:00", "2026-04-01", "yesterday"])
    def test_timestamp_without_offset_is_invalid(self, db, bad: str) -> None:
        res = record(db, _rev(occurred_at=bad), recorded_at=T)
        assert res.outcome == OutcomeKind.INVALID and "occurred_at" in res.message

    def test_utc_instant(self) -> None:
        assert utc_instant("2026-04-01T23:00:00-05:00") == utc_instant("2026-04-02T04:00:00Z")
        assert utc_instant("2026-04-01T23:00:00") is None
