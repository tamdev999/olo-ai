"""tests/olo/test_write_safety.py — S5 part 1: remaining write-safety gaps.

  * ledger chronology compares UTC instants, never timestamp text (L7);
  * a DeepSeek model function declares its identity and output cap;
  * output tokens are priced as output; per-call token limits are enforced
    before a call is made.
"""
from __future__ import annotations

import sqlite3

import pytest

from olo.deepseek import (
    _DEEPSEEK_INPUT_PER_M,
    _DEEPSEEK_OUTPUT_PER_M,
    Budget,
    call,
    make_deepseek_model_fn,
)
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


# ── Model identity ────────────────────────────────────────────────────────────

GOOD = '{"answer": null}'
#: Long enough that its estimate (~3 chars/token + the 400-token output cap) exceeds 500.
PROMPT = "Delivery confirmed for 2024-03-15. " * 10


def _counting(model_id: str | None):
    calls = []

    def fn(prompt):
        calls.append(1)
        return GOOD, 10
    if model_id is not None:
        fn.model_id = model_id
    return fn, calls


class TestModelIdentity:
    def test_deepseek_fn_declares_identity_and_output_cap(self) -> None:
        fn = make_deepseek_model_fn(system="Answer in JSON.", api_key="sk-test-not-real",
                                    max_tokens=321, temperature=0)
        assert fn.model_id.startswith("deepseek:deepseek-flash@")
        assert ":thinking=disabled:" in fn.model_id and "max_tokens=321" in fn.model_id
        assert fn.max_output_tokens == 321
        other = make_deepseek_model_fn(system="Answer in JSON.", api_key="sk-test-not-real",
                                       model="deepseek-reasoner")
        assert other.model_id != fn.model_id


# ── Cost accounting and per-call limits ───────────────────────────────────────

class TestTokenAccounting:
    def test_split_usage_priced_exactly(self) -> None:
        b = Budget()
        call(lambda p: (GOOD, 1000, 100), PROMPT, b)
        assert b.tokens_used == 1100
        assert b.cost_usd == pytest.approx(
            1000 * _DEEPSEEK_INPUT_PER_M / 1e6 + 100 * _DEEPSEEK_OUTPUT_PER_M / 1e6)

    def test_combined_usage_priced_as_output_upper_bound(self) -> None:
        b = Budget()
        call(lambda p: (GOOD, 1100), PROMPT, b)
        assert b.tokens_used == 1100
        assert b.cost_usd == pytest.approx(1100 * _DEEPSEEK_OUTPUT_PER_M / 1e6)
        exact = 1000 * _DEEPSEEK_INPUT_PER_M / 1e6 + 100 * _DEEPSEEK_OUTPUT_PER_M / 1e6
        assert b.cost_usd >= exact

    def test_per_call_limit_blocks_before_the_call(self) -> None:
        b = Budget(max_tokens_per_call=100)
        fn, calls = _counting("m")
        out = call(fn, PROMPT, b)
        assert out.refused
        assert "per-call limit" in out.refused
        assert calls == [] and b.calls_used == 0

    def test_declared_output_cap_counts_toward_the_limit(self) -> None:
        def fn(prompt):
            return GOOD, 10
        fn.max_output_tokens = 5_000
        out = call(fn, PROMPT, Budget(max_tokens_per_call=3_000))
        assert out.refused

    def test_total_budget_counts_the_estimate(self) -> None:
        b = Budget(max_total_tokens=500)
        out = call(lambda p: (GOOD, 10), PROMPT, b)
        assert out.refused

    def test_reported_overrun_is_counted(self) -> None:
        b = Budget(max_tokens_per_call=3_000)
        call(lambda p: (GOOD, 4_000, 100), PROMPT, b)
        assert b.per_call_overruns == 1 and b.report()["per_call_overruns"] == 1

    def test_malformed_reply_is_model_error(self) -> None:
        out = call(lambda p: GOOD, PROMPT, Budget())
        assert out.failed
