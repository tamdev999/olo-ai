"""X1.1 final corrections, found by the X1.1 reviews of 050ae30518.

* D1: a counterparty's phone number written with invisible format characters between its
  digits (zero-width space, word joiner, soft hyphen, byte-order mark) reaches the business
  bank: phone matching read the raw text, not the normalised text the other checks use.
* D2: an operator's identity assignment refused for its grant left the database transaction
  open, so the connection could not write again.
* D4: an infinite token count crashed usage accounting (OverflowError) instead of failing
  closed as unreadable statistics.
* D5: assigning a signal whose revision changed nothing said "a later revision exists", which
  is not why the record is unchanged.  The behaviour is unchanged; only the reason.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from olo.hindsight.budget import StatsUnavailableError, UsageGuard, parse_stats
from olo.ledger import AuthorizationError
from olo.memory.documents import business_bank
from olo.operator import OperatorGrant, assign_signal_identity, authorize, enroll
from olo.store import connect
from olo.store import migrate as migrate_store
from tests.olo.memory.world import ALICE, NOW, build, owner_fact
from tests.olo.test_calendar_commitments import calendar, event
from tests.olo.test_x11_operator_assignment import (
    assign,
    identity_of,
    signals_of,
    unowned_record,
    versions,
)

pytestmark = pytest.mark.not_integration

ALICE_PHONE = "+15551234567"


# ── D1: phone numbers are matched on normalised text ─────────────────────────

@pytest.fixture
def bank(tmp_path):
    c = build(tmp_path)
    c.execute("INSERT INTO contact_identifiers (identifier_type, identifier_value, contact_id,"
              " source, verified_at) VALUES ('phone', ?, ?, 'test', ?)", (ALICE_PHONE, ALICE, NOW))
    c.commit()
    yield c
    c.close()


@pytest.mark.parametrize("mark", ["\u200b", "\u2060", "\u00ad", "\ufeff", "\u200d"],
                         ids=["zero-width-space", "word-joiner", "soft-hyphen", "bom", "zwj"])
@pytest.mark.parametrize("layout", ["555{m}123{m}4567", "5{m}5{m}5{m}1{m}2{m}3{m}4{m}5{m}6{m}7",
                                    "+1{m}555-123-4567"])
def test_a_phone_number_split_by_format_characters_is_held(bank, mark, layout) -> None:
    owner_fact(bank, "call", "Call " + layout.format(m=mark) + " for the delivery.")
    chosen = business_bank(bank)
    assert [(h.document_id, h.reason) for h in chosen.held] == [
        ("fact:call", "a counterparty identifier")]


def test_an_unrelated_number_with_format_characters_is_not_held(bank) -> None:
    owner_fact(bank, "orders", "Orders over 2\u200b500 ship free.")
    assert "fact:orders" in {i["document_id"] for i in business_bank(bank).items}


# ── D2: a refused grant leaves no transaction open ───────────────────────────

class TestRefusedGrant:
    def _db(self, tmp_path):
        conn = connect(tmp_path / "olo.db")
        migrate_store(conn)
        return conn

    @pytest.mark.parametrize("grant", [
        OperatorGrant("ops", "0000000000000000", "not-the-secret"),
        "not a grant",
    ], ids=["unknown-grant", "not-a-grant"])
    def test_an_unrecognised_grant_leaves_no_transaction(self, tmp_path, grant) -> None:
        conn = self._db(tmp_path)
        enroll(conn, "ops", "correct horse battery staple", now=NOW)
        with pytest.raises(AuthorizationError):
            assign_signal_identity(conn, grant, "gmail_biz", "m1", ALICE, reason="r", now=NOW)
        assert not conn.in_transaction
        authorize(conn, "ops", "correct horse battery staple", now=NOW)   # it writes again
        conn.close()

    def test_an_expired_grant_leaves_no_transaction(self, tmp_path) -> None:
        conn = self._db(tmp_path)
        enroll(conn, "ops", "correct horse battery staple", now=NOW)
        grant = authorize(conn, "ops", "correct horse battery staple", now=NOW)
        later = (datetime.fromisoformat(NOW) + timedelta(hours=1)).isoformat()
        with pytest.raises(AuthorizationError, match="expired"):
            assign_signal_identity(conn, grant, "gmail_biz", "m1", ALICE, reason="r", now=later)
        assert not conn.in_transaction
        other = connect(tmp_path / "olo.db")            # nor does it hold the write lock
        other.execute("BEGIN IMMEDIATE")
        other.execute("ROLLBACK")
        other.close()
        conn.close()


# ── D4: infinite token counts fail closed ────────────────────────────────────

@pytest.mark.parametrize("tokens", [
    {"input": float("inf"), "output": 1}, {"input": 1, "output": float("-inf")},
    {"input": 1, "output": 1, "thoughts": float("inf")}, {"input": float("nan"), "output": 1},
    json.loads('{"input": Infinity, "output": 1}'),
], ids=["input-inf", "output-neg-inf", "thoughts-inf", "nan", "json-Infinity"])
def test_an_infinite_token_count_is_unavailable_statistics(tokens) -> None:
    with pytest.raises(StatsUnavailableError):
        parse_stats({"buckets": [{"tokens": tokens}]})


def test_the_usage_guard_fails_closed_on_an_infinite_count(monkeypatch) -> None:
    class Server:
        _cfg = object()

        def _bank_path(self, path, bank):
            return f"/v1/default/banks/{bank}{path}"

    def answer(cfg, method, path, params=None, **kw):
        if path == "/version":
            return {"features": {"llm_trace": True}}
        return json.loads('{"buckets": [{"time": "2026-12-11T11:00:00Z",'
                          ' "tokens": {"input": Infinity, "output": 1}}]}')

    monkeypatch.setattr("olo.hindsight.client._request", answer)
    with pytest.raises(StatsUnavailableError):
        UsageGuard(Server(), bank_id="olo-cp", budget_usd=1.0).hourly_usage()


# ── D5: the reason given for a revision that changed nothing ─────────────────

def test_assigning_a_revision_that_changed_nothing_says_so(tmp_path) -> None:
    with calendar(tmp_path) as cal:
        rid, alice, _ = unowned_record(cal)
        # The provider repeats the record's current state: the calendar stage changes nothing.
        cal.put(event("n1", "2027-01-16", updated="2026-11-23T10:00:00.000Z", guests=()))
        cal.run()
        repeat = signals_of(cal, "n1")[-1]
        before = versions(cal, rid)
        result = assign(cal, repeat, alice)
        assert "later revision" not in result
        assert f"record {rid} unchanged: this signal's revision changed nothing" in result
        # Behaviour unchanged: the signal is resolved and the record is left as it was.
        assert identity_of(cal, repeat) == ("resolved", alice)
        assert versions(cal, rid) == before
        assert cal.query("SELECT contact_id FROM provider_records WHERE id=?", (rid,)) == [("",)]
