"""Commitment-aware memory classification (pre-M4 B).

The audit's defect: a memory saying an order is "confirmed and on track",
with no date, linked to an order the ledger has cancelled, was labelled
``consistent`` and shown to the agent as ``supporting``.  These tests read
the real ``olo_customer_context`` tool output (the Olo plugin loaded by
Hermes's plugin discovery, a business built by the real worker and projected
to a loopback Hindsight) and pin the label of each kind of memory against
cancelled, pending, superseded and withdrawn ledger states.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import hermes_yaml as yaml
from olo.commitments import CommitmentStageConfig
from olo.current_state import (
    CONSISTENT,
    CONTEXT,
    HISTORICAL,
    UNCERTAIN,
    CommitmentState,
    label_memories,
    status_claims,
)
from olo.projection import ProjectionConfig, ProjectionLimits
from olo.runner import run_source
from olo.store import connect
from tests.olo.fake_s5_services import FakeHindsight
from tests.olo.test_customer_context_tool import TOOL_ROUTES, call, contact
from tests.olo.test_s5_pipeline import (
    COMMIT_BODY,
    CONFIRM_BODY,
    REQUEST_BODY,
    Adapter,
    Guard,
    Model,
    answer,
    content,
)

ORD2 = "Your order ORD-2 is confirmed for delivery on 2024-04-15."
ORD2_MOVE = "Could we move order ORD-2 from 2024-04-15 to 2024-04-20?"
ORD3 = "Your order ORD-3 is confirmed for delivery on 2024-04-12."
ORD3_CANCEL = "Order ORD-3 for 2024-04-12 is cancelled."
ROUTES = {
    **TOOL_ROUTES,
    ORD3: answer("commit", ORD3.rstrip("."), key="ORD-3", confirmed="2024-04-12"),
    ORD3_CANCEL: answer("cancel", ORD3_CANCEL.rstrip("."), key="ORD-3", prior="2024-04-12"),
}
ROOT = Path(__file__).resolve().parents[2]
KEY = "tenant-key-for-biz"

#: Planted memories (Hindsight recall results the ledger never wrote).
PLANTED = {
    "dateless_active_on_cancelled": "Order ORD-3 is confirmed and on track.",
    "dateless_cancel_on_cancelled": "ORD-3 was cancelled by the business.",
    "superseded_date": "Order ORD-1 is confirmed for delivery on 2024-04-10.",
    "pending_request": "Order ORD-2 is moving to 2024-04-20.",
    "current_date": "Order ORD-1 is confirmed for delivery on 2024-04-15.",
    "cancel_claim_on_scheduled": "Order ORD-1 was cancelled on 2024-04-15.",
    "negated": "Order ORD-1 is not confirmed yet.",
    "narrative": "Alice prefers deliveries before noon and a call on arrival.",
}


@pytest.fixture()
def business(tmp_path, monkeypatch):
    """The tool fixture's business plus ORD-3, committed then cancelled."""
    from hermes_cli import plugins
    from olo.activation import bind_business
    from olo.m3.hindsight.client import HindsightClient, HindsightConfig

    home = tmp_path / "home"
    shutil.copytree(ROOT / "olo" / "hermes_plugin", home / "plugins" / "olo",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (home / "config.yaml").write_text(yaml.safe_dump({"plugins": {"enabled": ["olo"]}}),
                                      encoding="utf-8")
    (home / "businesses" / "biz").mkdir(parents=True)
    (home / "businesses" / "biz" / ".env").write_text(f"HINDSIGHT_API_TENANT_API_KEY={KEY}\n",
                                                       encoding="utf-8")
    (home / "olo").mkdir()
    bundled = tmp_path / "no-bundled-plugins"
    bundled.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_BUNDLED_PLUGINS", str(bundled))
    with FakeHindsight(KEY) as hs:
        (home / "hindsight_port_registry.json").write_text(
            json.dumps({"biz": {"port": hs.port, "bank_id": "olo-biz"}}), encoding="utf-8")
        cfg = HindsightConfig.for_business("biz", registry_path=str(home / "hindsight_port_registry.json"))
        adapter = Adapter()
        adapter.queue.extend([
            content("m1", sent=True, body=COMMIT_BODY, day=1),
            content("m2", sent=False, body=REQUEST_BODY, day=2),
            content("m3", sent=True, body=CONFIRM_BODY, day=3),
            content("m4", sent=True, body=ORD2, day=4, thread="t2"),
            content("m5", sent=False, body=ORD2_MOVE, day=5, thread="t2"),
            content("m8", sent=True, body=ORD3, day=6, thread="t3"),
            content("m9", sent=True, body=ORD3_CANCEL, day=8, thread="t3"),
        ])
        db = home / "olo" / "olo.db"
        r = run_source(adapter, db_path=db,
                       commitment=CommitmentStageConfig(model_fn=Model(ROUTES)),
                       projection=ProjectionConfig(client=HindsightClient(cfg), bank_id="olo-biz",
                                                   usage_guard=Guard(), limits=ProjectionLimits()))
        assert r.status == "succeeded", r.error
        conn = connect(db)
        bind_business(conn, "biz", "2026-11-26T00:00:00Z")
        conn.commit()
        conn.close()
        plugins._reset_plugin_managers_for_tests()
        plugins.discover_plugins()
        yield home, hs
        plugins._reset_plugin_managers_for_tests()


def _grouped(memory: dict) -> dict[str, str]:
    """text -> group, over every group of the tool's memory section."""
    return {m["text"]: group for group in ("supporting", "no_longer_true", "unconfirmed",
                                           "uncertain", "context")
            for m in memory[group]}


def test_the_tool_never_supports_a_dateless_claim_against_a_cancelled_order(business) -> None:
    home, hs = business
    alice = contact(home, "alice@x.com")
    hs.recall_extra = [{"type": "observation", "text": t, "tags": [f"ent:{alice}"]}
                       for t in PLANTED.values()]
    brief = call("alice@x.com", "what is the status of my orders?")
    orders = {c["key"]: c for c in brief["current"]}
    assert orders["ORD-3"]["status"] == "cancelled" and orders["ORD-3"]["date"] is None
    group = _grouped(brief["memory"])
    # Before B: 'supporting' (a cancelled order shown as confirmed and on track).
    assert group[PLANTED["dateless_active_on_cancelled"]] == "uncertain"
    assert group[PLANTED["dateless_cancel_on_cancelled"]] == "uncertain"   # no version provenance
    assert group[PLANTED["superseded_date"]] == "no_longer_true"
    assert group[PLANTED["pending_request"]] == "unconfirmed"
    assert group[PLANTED["current_date"]] == "supporting"
    assert group[PLANTED["cancel_claim_on_scheduled"]] == "uncertain"
    assert group[PLANTED["negated"]] == "uncertain"
    assert group[PLANTED["narrative"]] == "context"
    # The ledger's own projections and the evidence of the cancellation.
    supporting = [m["text"] for m in brief["memory"]["supporting"]]
    assert any(t.startswith("CURRENT: version 2") and "cancelled" in t for t in supporting)
    assert any(ORD3_CANCEL in t for t in supporting)      # the cancellation itself, in force
    notes = {m["text"]: m.get("notes", []) for g in brief["memory"].values()
             if isinstance(g, list) for m in g}
    assert any("ledger has it cancelled" in n for n in notes[PLANTED["dateless_active_on_cancelled"]])


def test_the_brief_groups_are_bounded_by_the_memories_recalled(business) -> None:
    """Nothing is invented or duplicated: every recalled memory is in exactly one group."""
    home, hs = business
    alice = contact(home, "alice@x.com")
    hs.recall_extra = [{"type": "observation", "text": t, "tags": [f"ent:{alice}"]}
                       for t in PLANTED.values()]
    memory = call("alice@x.com")["memory"]
    texts = [m["text"] for g in ("supporting", "no_longer_true", "unconfirmed", "uncertain",
                                 "context") for m in memory[g]]
    assert len(texts) == len(set(texts))
    assert set(PLANTED.values()) <= set(texts)


# ── Label rules (pure) ────────────────────────────────────────────────────────

def _state(**kw) -> CommitmentState:
    base = dict(commitment_id="c1", event_type="meeting", business_key="MTG-1",
                status="scheduled", current_date="2026-12-10", current_version=1)
    return CommitmentState(**{**base, **kw})


WITHDRAWN = _state(status="reschedule_pending", current_date=None, superseded_dates=("2026-12-10",),
                   pending_action="request_change", pending_date="2026-12-11",
                   withdrawn_date="2026-12-10")


@pytest.mark.parametrize("text, state, label", [
    ("MTG-1 is confirmed.", WITHDRAWN, UNCERTAIN),                       # withdrawn slot
    ("MTG-1 is confirmed for 2026-12-10.", WITHDRAWN, HISTORICAL),       # the withdrawn date
    ("MTG-1 now on 2026-12-11.", WITHDRAWN, "unconfirmed_request"),      # the revision
    ("MTG-1 is confirmed for 2026-12-10.", _state(), CONSISTENT),
    ("MTG-1 was cancelled on 2026-12-10.", _state(), UNCERTAIN),         # contradicts scheduled
    ("MTG-1: bring the floor plans.", _state(), CONTEXT),
    ("MTG-1 is not confirmed for 2026-12-10.", _state(), UNCERTAIN),     # negated
])
def test_key_linked_labels(text, state, label) -> None:
    [m], _ = label_memories([{"type": "observation", "text": text, "tags": ["ent:cid_a"]}],
                            [state], "ent:cid_a")
    assert m.label == label, m.notes


def test_iso_date_times_are_dates() -> None:
    from olo.current_state import dates_mentioned
    assert dates_mentioned('{"start":{"dateTime":"2026-12-05T16:00:00Z"}}', {2026}) == {"2026-12-05"}
    assert dates_mentioned("ref 2026-12-05-A1 and 12026-12-05", {2026}) == set()


def test_the_withdrawn_current_ledger_document_is_not_current(tmp_path) -> None:
    [m], _ = label_memories([{"type": "world", "text": "CURRENT: version 1 ...",
                              "document_id": "ledger:c1:v1", "tags": ["ent:cid_a"]}],
                            [WITHDRAWN], "ent:cid_a")
    assert m.label == HISTORICAL and "no slot is in force" in m.notes[-1]


@pytest.mark.parametrize("text, claims", [
    ("Order ORD-1 is confirmed and on track.", {"active"}),
    ("We confirm the cancellation of ORD-1.", {"ended"}),
    ("The delivery is not confirmed yet.", {"negated"}),
    ("Customer asked to move delivery to 2026-06-15.", {"change"}),
    ("Alice prefers morning visits.", set()),
])
def test_status_claims(text, claims) -> None:
    assert set(status_claims(text)) == claims
