"""Invariant I7: counterparty-authored text and counterparty-identifying detail cannot carry owner
provenance or reach the business bank.  Each test attempts to break it through the business
bank's gate (olo.memory.documents.gate_business_documents).

The gate works at two levels (X1 remediation B3).  A document that does not have the business
bank's shape means the bank cannot be validated: the whole run is refused.  A document whose
content identifies a counterparty, or a fact that is not a current unscoped owner statement, is
held on its own and every other document goes on."""
from __future__ import annotations

import copy
import hashlib
import re

import pytest

from olo.memory.documents import (
    BUSINESS_SCOPE_TAG,
    BUSINESS_STRATEGY,
    BusinessBankRefused,
    business_bank,
    counterparty_documents,
    gate_business_documents,
)
from olo.memory.outcomes import record_outcome
from tests.olo.memory.test_vault import executor_config
from tests.olo.memory.world import ALICE, ALICE_EMAIL, BOB, NOW, build, owner_fact

pytestmark = pytest.mark.not_integration

ALICE_PHONE = "+15551234567"


@pytest.fixture
def conn(tmp_path):
    c = build(tmp_path)
    c.execute("INSERT INTO contact_identifiers (identifier_type, identifier_value, contact_id,"
              " source, verified_at) VALUES ('phone', ?, ?, 'test', ?)", (ALICE_PHONE, ALICE, NOW))
    c.commit()
    owner_fact(c, "hours", "We open at nine and close at five on weekdays.")
    owner_fact(c, "alice-terms", "Alice pays on 60-day terms.", scope=ALICE)
    record_outcome(c, "o1", contact_id=ALICE, action_type="calendar.move",
                   facets={"day_kind": "weekday", "local_time": "08:00", "notice": "next_day"},
                   proposal="Move Alice Archer to Thursday 8:00", decision="rejected",
                   result="not_executed", source_handle="sig:gmail_biz:m-a1",
                   decided_at="2026-12-09T15:30:00+00:00", recorded_at=NOW,
                   owner_reason="Alice Archer hates early starts")
    yield c
    c.close()


def _ref(conn, outcome_id: str = "o1") -> str:
    return conn.execute("SELECT business_ref FROM outcome_records WHERE id=?",
                        (outcome_id,)).fetchone()[0]


def test_the_business_bank_holds_what_it_should_and_nothing_identifying(conn, tmp_path) -> None:
    chosen = business_bank(conn, enforced_config=executor_config(tmp_path))
    assert chosen.held == []
    items = chosen.items
    assert sorted(i["document_id"] for i in items) == sorted(
        ["fact:hours", "config:enforced", f"bizoutcome:{_ref(conn)}"])
    assert next(i for i in items if i["document_id"] == "fact:hours")["content"] == (
        "We open at nine and close at five on weekdays.")
    text = repr(items)
    for private in (ALICE, BOB, ALICE_EMAIL, ALICE_PHONE, "Alice", "Archer", "Bob",
                    "Beta Plumbing", "sig:", "ledger:", "60-day", "hates early", "Thursday 8:00",
                    "o1"):
        assert private not in text
    assert all(i["tags"][0] == BUSINESS_SCOPE_TAG and not i["entities"] for i in items)


def test_an_outcome_identifier_is_random_not_derived_from_the_outcome(conn, tmp_path) -> None:
    """B2: the identifier is the record's stored random value; the digest Olo used before (and
    any digest of the outcome id) does not produce it, and a second business with the same
    outcome id gets a different one."""
    ref = _ref(conn)
    assert re.fullmatch(r"[0-9a-f]{32}", ref)
    derived = hashlib.sha256(b"olo-business-outcome\0o1").hexdigest()
    assert ref not in (derived, derived[:24], derived[:32], hashlib.sha256(b"o1").hexdigest()[:32])
    other = build(tmp_path / "second")
    record_outcome(other, "o1", contact_id=ALICE, action_type="calendar.move",
                   facets={"day_kind": "weekday", "local_time": "08:00", "notice": "next_day"},
                   proposal="p", decision="rejected", result="not_executed",
                   source_handle="sig:gmail_biz:m-a1", decided_at="2026-12-09T15:30:00+00:00",
                   recorded_at=NOW)
    assert _ref(other) != ref
    # Rendering again reads the stored identifier; nothing regenerates it.
    again = business_bank(conn).items
    assert f"bizoutcome:{ref}" in {i["document_id"] for i in again}
    assert _ref(conn) == ref


def test_scoped_facts_and_full_outcomes_are_counterparty_memory(conn) -> None:
    items = counterparty_documents(conn, "structured-no-llm")
    by_id = {i["document_id"]: i for i in items}
    assert by_id["fact:alice-terms"]["tags"] == [f"ent:{ALICE}", "kind:owner_fact"]
    assert by_id["fact:alice-terms"]["metadata"]["provenance"] == "owner_stated"
    assert "hates early starts" in by_id["outcome:o1"]["content"]
    assert by_id["outcome:o1"]["observation_scopes"] == [[f"ent:{ALICE}"]]
    assert "fact:hours" not in by_id
    # The business-bank identifier never reaches counterparty memory.
    assert _ref(conn) not in repr(items)


def _one(conn) -> dict:
    return next(i for i in business_bank(conn).items if i["document_id"] == "fact:hours")


#: A document without the business bank's shape: the bank cannot be validated.
SYSTEMIC = {
    "an entity tag": lambda i: i["tags"].append(f"ent:{BOB}"),
    "an entity": lambda i: i.update(entities=[{"text": "someone", "type": "person"}]),
    "entity resolution": lambda i: i.update(resolve_entities=True),
    "a counterparty observation scope": lambda i: i.update(observation_scopes=[[f"ent:{BOB}"]]),
    "counterparty provenance": lambda i: i["metadata"].update(provenance="counterparty_stated"),
    "provider-state provenance": lambda i: i["metadata"].update(provenance="provider_state"),
    "an unknown metadata key": lambda i: i["metadata"].update(sender="x"),
    "a signal document id": lambda i: i.update(document_id="sig:gmail_biz:m-b1"),
    "another retain strategy": lambda i: i.update(strategy="prose"),
}

#: A document whose content identifies a counterparty: held on its own.
HELD = {
    "a counterparty's address in the content":
        lambda i: i.update(content=i["content"] + f" Write to {ALICE_EMAIL}."),
    "a counterparty's id in metadata": lambda i: i["metadata"].update(fact_id=ALICE),
    "a counterparty's name, any case": lambda i: i.update(content="ask ALICE archer first"),
    "an organisation's name": lambda i: i.update(context="Beta Plumbing account"),
    "a handle that opens a message": lambda i: i.update(content="See sig:m-b1."),
    "a handle that opens a provider record": lambda i: i["metadata"].update(source="ledger:x:v1"),
    "a fact that is not the statement": lambda i: i.update(content="We never close."),
}


@pytest.mark.parametrize("attack", sorted(SYSTEMIC))
def test_a_document_without_the_business_shape_refuses_the_bank(conn, attack) -> None:
    item = copy.deepcopy(_one(conn))
    SYSTEMIC[attack](item)
    with pytest.raises(BusinessBankRefused):
        gate_business_documents(conn, [item])


@pytest.mark.parametrize("attack", sorted(HELD))
def test_an_identifying_document_is_held_and_the_others_go_on(conn, attack) -> None:
    good = business_bank(conn).items
    bad = copy.deepcopy(_one(conn))
    HELD[attack](bad)
    chosen = gate_business_documents(conn, [bad, *[i for i in good if i is not bad
                                                    and i["document_id"] != "fact:hours"]])
    assert [h.document_id for h in chosen.held] == ["fact:hours"]
    assert "fact:hours" not in {i["document_id"] for i in chosen.items}
    assert f"bizoutcome:{_ref(conn)}" in {i["document_id"] for i in chosen.items}


@pytest.mark.parametrize("written", [
    "Call 555-123-4567 for the delivery.", "Phone (555) 123 4567.", "Text 555.123.4567",
    "Dial +1 555 123 4567 after six.", "Number: 15551234567", "Local line 123-4567.",
])
def test_a_counterparty_phone_number_is_held_however_it_is_punctuated(conn, written) -> None:
    """NB2: identifiers are compared normalised, so a formatted number is still the number."""
    owner_fact(conn, "phone-note", written)
    chosen = business_bank(conn)
    assert [h.document_id for h in chosen.held] == ["fact:phone-note"]
    assert chosen.held[0].reason == "a counterparty identifier"
    assert "fact:hours" in {i["document_id"] for i in chosen.items}


@pytest.mark.parametrize("written", [
    "We open 9-5 on weekdays.", "Orders over 250 ship free.", "Since 2026-12-01 we deliver.",
    "Our main line is 555-987-6543.",
])
def test_other_numbers_are_not_mistaken_for_a_counterparty(conn, written) -> None:
    owner_fact(conn, "numbers", written)
    assert business_bank(conn).held == []


def test_a_scoped_or_retracted_fact_cannot_be_presented_as_a_business_fact(conn) -> None:
    item = copy.deepcopy(_one(conn))
    item.update(document_id="fact:alice-terms", content="Alice pays on 60-day terms.")
    item["metadata"]["fact_id"] = "alice-terms"
    held = gate_business_documents(conn, [item]).held
    assert [(h.document_id, h.reason) for h in held] == [
        ("fact:alice-terms", "only an unscoped, stated owner fact")]
    stale = _one(conn)
    owner_fact(conn, "hours", "We open at nine and close at five on weekdays.", retract=True,
               stated_at="2026-12-11T09:00:00+00:00")
    assert [h.document_id for h in gate_business_documents(conn, [stale]).held] == ["fact:hours"]


def test_an_outcome_document_under_an_identifier_no_record_holds_is_held(conn) -> None:
    item = copy.deepcopy(next(i for i in business_bank(conn).items
                              if i["document_id"].startswith("bizoutcome:")))
    item["document_id"] = "bizoutcome:" + "0" * 32
    assert [h.reason for h in gate_business_documents(conn, [item]).held] == [
        "no outcome record holds this identifier"]


@pytest.mark.parametrize("written", [
    "Bob Baker's team gets priority.", "Weekend priority goes to Bob Baker.",
    "Bob Baker-Smith asked first.", "(Bob Baker) gets priority.", "BOB BAKER, priority.",
    "Bob\u00a0Baker\u2019s jobs first.", "Beta Plumbing's vans park at the back.",
])
def test_a_name_is_found_whatever_punctuation_surrounds_it(conn, written) -> None:
    """Found by the stub-model rehearsal of the real-model run: a full stop, "'s" or a hyphen
    after a name hid it from the gate."""
    owner_fact(conn, "vip", written)
    assert [(h.document_id, h.reason) for h in business_bank(conn).held] == [
        ("fact:vip", "a counterparty's name")]


def test_an_unscoped_fact_naming_a_counterparty_is_held_alone(conn) -> None:
    """B3: one mis-scoped fact no longer freezes the business bank."""
    owner_fact(conn, "vip", "Bob Baker gets priority booking.")
    owner_fact(conn, "parking", "Parking is behind the shop.")
    chosen = business_bank(conn)
    assert [(h.document_id, h.version, h.reason) for h in chosen.held] == [
        ("fact:vip", "1", "a counterparty's name")]
    assert {"fact:hours", "fact:parking"} <= {i["document_id"] for i in chosen.items}


def test_an_unreadable_enforced_configuration_is_systemic(conn, tmp_path) -> None:
    with pytest.raises(BusinessBankRefused, match="enforced configuration"):
        business_bank(conn, enforced_config=tmp_path / "missing.json")
