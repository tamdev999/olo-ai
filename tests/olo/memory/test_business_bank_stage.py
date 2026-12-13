"""The projection stage for both banks (olo.projection with olo.memory.documents), against the
offline Hindsight double of test_s5_pipeline: bindings, the gate (a held document alone; a
systemic failure refuses the bank), retirement of what olo.db no longer wants, the business
consolidation scope, the mental models and the refresh owed after a deletion."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from olo.memory.documents import BUSINESS_SCOPE_TAG
from olo.memory.mental_models import MENTAL_MODELS
from olo.memory.outcomes import record_outcome
from olo.projection import ProjectionConfig, ProjectionRefused, run_projection_stage
from tests.olo.memory.test_vault import executor_config
from tests.olo.memory.world import ALICE, NOW, SOURCE, build, owner_fact
from tests.olo.test_s5_pipeline import Guard, Hindsight

pytestmark = pytest.mark.not_integration

CP, BIZ = "olo-cp", "olo-biz"


class TwoBanks(Hindsight):
    """The S5 double, with deletion, per-bank consolidation scopes and mental models."""

    def __init__(self) -> None:
        super().__init__()
        self.deleted: list[tuple[str, str]] = []
        self.models: dict[tuple[str, str], dict] = {}
        self.model_error = None
        self.refreshes: list[tuple[str, str]] = []
        self.refresh_error = None
        #: The trigger each model held when a refresh of it was requested.
        self.refreshed_with: list[dict] = []
        #: When the double's mental models say they were last refreshed by a refresh request,
        #: and the status a refresh operation reports.
        self.refreshed_at = "2026-12-11T12:30:00Z"
        self.refresh_status = "completed"

    def retain(self, items, *, operation_id, async_, bank_id):
        out = super().retain(items, operation_id=operation_id, async_=async_, bank_id=bank_id)
        if self.next_status == "completed":
            n = sum(1 for i in items if BUSINESS_SCOPE_TAG in i.get("tags", []))
            self.pending[bank_id] = self.pending.get(bank_id, 0) + n
        return out

    def count_memories(self, *, consolidation_state, tags, bank_id=None):
        assert tags == (["olo:business"] if bank_id == BIZ else ["olo:prose"])
        return self.pending.get(bank_id, 0) if consolidation_state == "pending" else 0

    def delete_document(self, document_id, bank_id=None):
        from olo.hindsight.client import HindsightAPIError
        if document_id not in self.docs(bank_id):
            raise HindsightAPIError("document not found", status_code=404)
        self.retained[bank_id] = [i for i in self.retained[bank_id]
                                  if i["document_id"] != document_id]
        self.deleted.append((bank_id, document_id))
        return {"deleted": True}

    def get_mental_model(self, model_id, bank_id=None):
        from olo.hindsight.client import HindsightAPIError
        if (bank_id, model_id) not in self.models:
            raise HindsightAPIError("not found", status_code=404)
        return dict(self.models[(bank_id, model_id)])

    def create_mental_model(self, model, bank_id=None):
        # As Hindsight 1.2.1: with no model configured the create fails (HTTP 500) but the
        # definition is kept, with no content (docs/olo/x1/HINDSIGHT_PROBE_AFTER.md).
        generated = {} if self.model_error else {"content": "summary",
                                                 "last_refreshed_at": "2026-12-11T11:00:00Z"}
        self.models[(bank_id, model["id"])] = {**model, **generated}
        if self.model_error is not None:
            raise self.model_error
        # As Hindsight: the operation the reply names can be polled.
        self.ops[f"mm-{model['id']}"] = "completed"
        return {"operation_id": f"mm-{model['id']}"}

    def refresh_mental_model(self, model_id, bank_id=None):
        self.refreshes.append((bank_id, model_id))
        self.refreshed_with.append(dict(self.models[(bank_id, model_id)].get("trigger") or {}))
        if self.refresh_error is not None:
            raise self.refresh_error
        op = f"refresh-{model_id}-{len(self.refreshes)}"
        self.ops[op] = self.refresh_status
        if self.refresh_status == "completed":
            self.models[(bank_id, model_id)].update(content="refreshed",
                                                    last_refreshed_at=self.refreshed_at)
        return {"operation_id": op}

    def update_mental_model(self, model_id, changes, bank_id=None):
        # As Hindsight 1.2.1: the trigger fields sent are patched over the model's trigger.
        model = self.models[(bank_id, model_id)]
        changes = dict(changes)
        if "trigger" in changes:
            changes["trigger"] = {**(model.get("trigger") or {}), **changes["trigger"]}
        model.update(changes)
        return {}


def clock():
    return datetime(2026, 12, 11, 12, tzinfo=UTC)


@pytest.fixture
def world(tmp_path):
    conn = build(tmp_path)
    owner_fact(conn, "hours", "We open at nine and close at five on weekdays.")
    owner_fact(conn, "alice-terms", "Alice pays on 60-day terms.", scope=ALICE)
    record_outcome(conn, "o1", contact_id=ALICE, action_type="calendar.move",
                   facets={"day_kind": "weekday", "local_time": "08:00", "notice": "next_day"},
                   proposal="Move Alice to Thursday 8:00", decision="rejected",
                   result="not_executed", source_handle="sig:gmail_biz:m-a1",
                   decided_at="2026-12-09T15:30:00+00:00", recorded_at=NOW,
                   owner_reason="Too early")
    hs = TwoBanks()
    cfg = ProjectionConfig(client=hs, bank_id=BIZ, usage_guard=Guard(), role="business",
                           enforced_config=executor_config(tmp_path), await_commitment=False)
    yield conn, hs, cfg
    conn.close()


def test_the_business_bank_receives_its_documents_and_models(world) -> None:
    conn, hs, cfg = world
    counts = run_projection_stage(conn, SOURCE, cfg, clock)
    assert counts["refused"] == 0 and counts["submitted"] == 3
    held = hs.docs(BIZ)
    assert sorted(held) == sorted(["fact:hours", "config:enforced",
                                   next(d for d in held if d.startswith("bizoutcome:"))])
    assert hs.get_bank_config(BIZ)["config"]["retain_strategies"]["business"] == {
        "retain_extraction_mode": "chunks", "enable_observations": True}
    assert conn.execute("SELECT value FROM olo_bindings WHERE name='hindsight_business_bank_id'"
                        ).fetchone()[0] == BIZ
    # Consolidation over the business scope only, and both mental models defined on it.
    assert hs.scopes == [[[BUSINESS_SCOPE_TAG]]]
    assert counts["mental_models"] == {m["id"]: "created" for m in MENTAL_MODELS}
    assert all(m["tags"] == [BUSINESS_SCOPE_TAG] and m["trigger"]["refresh_after_consolidation"]
               and m["trigger"]["exclude_mental_models"] is True for m in hs.models.values())
    again = run_projection_stage(conn, SOURCE, cfg, clock)
    assert again["submitted"] == 0 and again["unchanged"] == 3
    assert again["mental_models"] == {m["id"]: "unchanged" for m in MENTAL_MODELS}


@pytest.mark.parametrize("held", [{}, {"exclude_mental_models": False}])
def test_a_model_that_may_read_the_other_is_corrected_before_its_refresh(world, held) -> None:
    """R2 (Neon's re-audit): a business mental model whose trigger lacks exclude_mental_models,
    or sets it false, is updated to exclude the other model (refresh_after_consolidation kept),
    and the refresh owed after a deletion runs on the corrected definition."""
    conn, hs, cfg = world
    run_projection_stage(conn, SOURCE, cfg, clock)
    for model in MENTAL_MODELS:          # as defined before the correction
        hs.models[(BIZ, model["id"])]["trigger"] = {"refresh_after_consolidation": True, **held}
    _retract_hours(conn)
    counts = run_projection_stage(conn, SOURCE, cfg, clock)
    assert counts["mental_models"] == {m["id"]: "updated" for m in MENTAL_MODELS}
    assert all(hs.models[(BIZ, m["id"])]["trigger"] == {
        "refresh_after_consolidation": True, "exclude_mental_models": True} for m in MENTAL_MODELS)
    assert counts["retired"] == 1 and len(hs.refreshed_with) == len(MENTAL_MODELS)
    assert all(t["exclude_mental_models"] is True and t["refresh_after_consolidation"]
               for t in hs.refreshed_with)
    assert run_projection_stage(conn, SOURCE, cfg, clock)["mental_models"] == {
        m["id"]: "unchanged" for m in MENTAL_MODELS}


def test_the_two_banks_are_never_one(world) -> None:
    conn, hs, cfg = world
    run_projection_stage(conn, SOURCE, cfg, clock)
    with pytest.raises(ProjectionRefused, match="other bank"):
        run_projection_stage(conn, SOURCE, ProjectionConfig(
            client=hs, bank_id=BIZ, usage_guard=Guard(), await_commitment=False), clock)
    with pytest.raises(ProjectionRefused, match="bound to"):
        run_projection_stage(conn, SOURCE, ProjectionConfig(
            client=hs, bank_id="olo-other", usage_guard=Guard(), role="business"), clock)


def _owed(conn) -> bool:
    return conn.execute("SELECT COUNT(*) FROM hindsight_refresh_due WHERE bank_id=?",
                        (BIZ,)).fetchone()[0] == 1


def test_retracting_or_scoping_a_fact_retires_it_from_the_business_bank(world) -> None:
    conn, hs, cfg = world
    owner_fact(conn, "closed", "We are closed on public holidays.")
    run_projection_stage(conn, SOURCE, cfg, clock)
    owner_fact(conn, "hours", "We open at nine and close at five on weekdays.", retract=True,
               stated_at="2026-12-11T09:00:00+00:00")
    owner_fact(conn, "closed", "We are closed on public holidays.", scope=ALICE,
               stated_at="2026-12-11T09:00:00+00:00")
    counts = run_projection_stage(conn, SOURCE, cfg, clock)
    assert counts["retired"] == 2
    assert sorted(hs.deleted) == [(BIZ, "fact:closed"), (BIZ, "fact:hours")]
    # The deletion owes a mental-model refresh, requested now; it is settled only when the
    # models report a refresh after the deletion.
    assert sorted(hs.refreshes) == sorted((BIZ, m["id"]) for m in MENTAL_MODELS)
    assert counts["mental_models_refresh"] == "owed" and _owed(conn)
    settled = run_projection_stage(conn, SOURCE, cfg, clock)
    assert settled["mental_models_refresh"] == "done" and not _owed(conn)
    assert not {"fact:hours", "fact:closed"} & set(hs.docs(BIZ))
    assert conn.execute("SELECT COUNT(*) FROM hindsight_projection WHERE bank_id=? AND"
                        " signal_id LIKE 'fact:%'", (BIZ,)).fetchone()[0] == 0
    # The scoped fact is now the counterparty's memory only.
    cp = ProjectionConfig(client=hs, bank_id=CP, usage_guard=Guard(), await_commitment=False)
    run_projection_stage(conn, SOURCE, cp, clock)
    assert hs.docs(CP)["fact:closed"]["tags"] == [f"ent:{ALICE}", "kind:owner_fact"]


def _held(conn) -> list[tuple[str, str]]:
    return [tuple(r) for r in conn.execute(
        "SELECT document_id, version FROM business_bank_holds ORDER BY document_id")]


def test_an_offending_fact_is_held_alone_and_released_when_the_owner_corrects_it(world) -> None:
    """B3 (Neon's reproduction): a fact edited to name a counterparty is held and its projected
    version retired, while a new valid fact is projected and a retracted one retired; the hold
    is in health, and correcting, scoping or retracting the fact releases it."""
    from olo.health import assess
    conn, hs, cfg = world
    owner_fact(conn, "policy", "Deposits are refundable within a week.")
    run_projection_stage(conn, SOURCE, cfg, clock)
    assert {"fact:hours", "fact:policy"} <= set(hs.docs(BIZ))

    owner_fact(conn, "hours", "Alice Archer: we open at nine.", stated_at="2026-12-11T09:00:00+00:00")
    owner_fact(conn, "newgood", "We accept card payments.")
    owner_fact(conn, "policy", "Deposits are refundable within a week.", retract=True,
               stated_at="2026-12-11T09:00:00+00:00")
    counts = run_projection_stage(conn, SOURCE, cfg, clock)
    assert counts["refused"] == 0 and counts["held"] == 1
    assert _held(conn) == [("fact:hours", "2")]
    docs = hs.docs(BIZ)
    assert "fact:newgood" in docs                                 # valid work goes on
    assert "fact:policy" not in docs                              # retirement goes on
    assert "fact:hours" not in docs                               # the earlier version too
    assert "Alice" not in repr(docs)
    held = [c.message for c in assess(conn, clock()) if c.stage == "business_bank"]
    assert any("held fact:hours (version 2)" in m and "counterparty's name" in m for m in held)

    # The owner corrects it: projected, hold released.
    owner_fact(conn, "hours", "We open at nine.", stated_at="2026-12-11T10:00:00+00:00")
    counts = run_projection_stage(conn, SOURCE, cfg, clock)
    assert counts["held"] == 0 and _held(conn) == []
    assert hs.docs(BIZ)["fact:hours"]["content"] == "We open at nine."


@pytest.mark.parametrize("remedy", ["scope", "retract"])
def test_scoping_or_retracting_a_held_fact_releases_it(world, remedy) -> None:
    conn, hs, cfg = world
    owner_fact(conn, "vip", "Alice Archer gets priority booking.")
    run_projection_stage(conn, SOURCE, cfg, clock)
    assert _held(conn) == [("fact:vip", "1")] and "fact:vip" not in hs.docs(BIZ)
    if remedy == "scope":
        owner_fact(conn, "vip", "Alice Archer gets priority booking.", scope=ALICE,
                   stated_at="2026-12-11T10:00:00+00:00")
    else:
        owner_fact(conn, "vip", "Alice Archer gets priority booking.", retract=True,
                   stated_at="2026-12-11T10:00:00+00:00")
    run_projection_stage(conn, SOURCE, cfg, clock)
    assert _held(conn) == [] and "fact:vip" not in hs.docs(BIZ)
    if remedy == "scope":
        cp = ProjectionConfig(client=hs, bank_id=CP, usage_guard=Guard(), await_commitment=False)
        run_projection_stage(conn, SOURCE, cp, clock)
        assert hs.docs(CP)["fact:vip"]["tags"][0] == f"ent:{ALICE}"


def _retract_hours(conn) -> None:
    owner_fact(conn, "hours", "We open at nine and close at five on weekdays.", retract=True,
               stated_at="2026-12-11T09:00:00+00:00")


def test_an_owed_refresh_survives_failures_stops_and_restarts(world, tmp_path) -> None:
    """B6 (Neon's reproduction): the refresh after a deletion is persisted with it.  An HTTP
    failure, a statistics outage, a budget stop and a new process keep it owed; the next run
    that can, requests it; it clears only when the models report a later refresh."""
    from olo.hindsight.client import HindsightAPIError
    from olo.store import connect
    conn, hs, cfg = world
    run_projection_stage(conn, SOURCE, cfg, clock)
    _retract_hours(conn)

    hs.refresh_error = HindsightAPIError("unavailable", status_code=503)
    first = run_projection_stage(conn, SOURCE, cfg, clock)
    assert first["retired"] == 1 and _owed(conn)
    assert set(first["mental_models_refreshed"].values()) == {"unavailable: HTTP 503"}

    hs.refresh_error = None
    cfg.usage_guard.unavailable = True                   # statistics down: no refresh, owed
    stopped = run_projection_stage(conn, SOURCE, cfg, clock)
    assert stopped["stats_unavailable"] == 1 and _owed(conn)
    cfg.usage_guard.unavailable = False
    # Over budget this window (the server reports $12 spent this hour): no refresh, owed.
    cfg.usage_guard.hours["2026-12-11T12:00:00Z"] = (0, 10_000_000)
    over = run_projection_stage(conn, SOURCE, cfg, clock)
    assert over["budget_exceeded"] == 1 and _owed(conn)
    calls = len(hs.refreshes)

    conn.close()                                         # a new process, a day later
    conn = connect(tmp_path / "olo.db")
    def next_day():                                       # a new budget window
        return datetime(2026, 12, 12, 13, tzinfo=UTC)
    hs.refreshed_at = "2026-12-12T13:30:00Z"
    later = run_projection_stage(conn, SOURCE, cfg, next_day)
    assert later["retired"] == 0 and len(hs.refreshes) == calls + len(MENTAL_MODELS)
    assert later["mental_models_refresh"] == "owed" and _owed(conn)
    done = run_projection_stage(conn, SOURCE, cfg, next_day)
    assert done["mental_models_refresh"] == "done" and not _owed(conn)
    conn.close()


def test_refresh_times_compare_as_instants_not_text(world) -> None:
    """NB-R1 (Neon's re-audit): a request recorded as "+00:00" at the instant of a deletion
    recorded as "Z" is not before it, so the completed refresh settles and none is re-requested
    (as text, "+" sorts before "." and the request would look older than the deletion)."""
    conn, hs, cfg = world
    run_projection_stage(conn, SOURCE, cfg, clock)
    _retract_hours(conn)
    run_projection_stage(conn, SOURCE, cfg, clock)
    assert _owed(conn)
    since = conn.execute("SELECT since FROM hindsight_refresh_due").fetchone()[0]
    same = datetime.fromisoformat(since).astimezone(UTC).replace(microsecond=0)
    conn.execute("UPDATE hindsight_refresh_due SET since=?, requested_at=?",
                 (same.strftime("%Y-%m-%dT%H:%M:%S.000000Z"), same.isoformat()))
    conn.commit()
    calls = len(hs.refreshes)
    done = run_projection_stage(conn, SOURCE, cfg, clock)
    assert done["mental_models_refresh"] == "done" and not _owed(conn)
    assert len(hs.refreshes) == calls


def test_a_held_document_counts_as_attention_in_the_run_health(world) -> None:
    """NB-R2 (Neon's re-audit): a held business-bank document is in the run's attention total,
    as it is in the operator's conditions, and leaves it when released."""
    from olo.health import record_run
    conn, _, cfg = world

    def attention():
        return record_run(conn, SOURCE, NOW, run_status="succeeded", error=None, fetched=0,
                          inserted=0, identity=(0, 0, 0), commitment_enabled=False,
                          commitment={}, projection_enabled=True, projection={})
    run_projection_stage(conn, SOURCE, cfg, clock)
    assert attention().attention_total == 0
    owner_fact(conn, "vip", "Alice Archer gets priority booking.")
    run_projection_stage(conn, SOURCE, cfg, clock)
    held = attention()
    assert (held.attention_total, held.attention_new) == (1, 1)
    owner_fact(conn, "vip", "Alice Archer gets priority booking.", retract=True,
               stated_at="2026-12-11T10:00:00+00:00")
    run_projection_stage(conn, SOURCE, cfg, clock)
    assert attention().attention_total == 0


def test_a_refresh_is_not_settled_by_deleting_the_document(world) -> None:
    """Deleting the document settles nothing: the refresh stays owed while Olo's refresh is
    still running, and when a model reports no refresh since Olo's request."""
    conn, hs, cfg = world
    run_projection_stage(conn, SOURCE, cfg, clock)
    _retract_hours(conn)
    hs.refresh_status = "processing"
    run_projection_stage(conn, SOURCE, cfg, clock)
    assert (BIZ, "fact:hours") in hs.deleted and _owed(conn)
    again = run_projection_stage(conn, SOURCE, cfg, clock)
    assert again["mental_models_refresh"] == "requested" and _owed(conn)
    for op in list(hs.ops):
        if op.startswith("refresh-"):
            hs.ops[op] = "completed"                     # completed, but no new content
    stale = run_projection_stage(conn, SOURCE, cfg, clock)
    assert stale["mental_models_refresh"] == "requested" and _owed(conn)


def test_outcome_documents_under_derived_identifiers_are_retired(world) -> None:
    """B2: a business-bank outcome document projected under the digest Olo used before is not
    desired under the stored identifier, so the normal retirement deletes it and owes a
    refresh; a run again creates no new identifier."""
    import hashlib
    conn, hs, cfg = world
    old = "bizoutcome:" + hashlib.sha256(b"olo-business-outcome\0o1").hexdigest()[:24]
    hs.ensure_bank(BIZ)
    hs.retained[BIZ] = [{"document_id": old, "content": "A proposed calendar move", "tags": []}]
    conn.execute("INSERT INTO hindsight_projection (signal_id, bank_id, content_sha256,"
                 " operation_id, status, confirmed_at) VALUES (?, ?, 'x', 'op0', 'confirmed', ?)",
                 (old, BIZ, NOW))
    conn.commit()
    ref = conn.execute("SELECT business_ref FROM outcome_records WHERE id='o1'").fetchone()[0]
    counts = run_projection_stage(conn, SOURCE, cfg, clock)
    assert (BIZ, old) in hs.deleted and old not in hs.docs(BIZ)
    assert f"bizoutcome:{ref}" in hs.docs(BIZ) and counts["retired"] == 1 and _owed(conn)
    for _ in range(2):
        run_projection_stage(conn, SOURCE, cfg, clock)
    assert conn.execute("SELECT business_ref FROM outcome_records WHERE id='o1'"
                        ).fetchone()[0] == ref
    assert [d for d in hs.docs(BIZ) if d.startswith("bizoutcome:")] == [f"bizoutcome:{ref}"]


def test_reconciliation_finds_orphan_outcome_documents_and_the_stage_deletes_them(world) -> None:
    """An outcome document the bank holds that no record's identifier names and the outbox does
    not track (an orphan) is found by reconciliation and deleted by the next run."""
    from olo.hindsight_reconcile import reconcile_bank
    conn, hs, cfg = world
    run_projection_stage(conn, SOURCE, cfg, clock)
    orphan = "bizoutcome:" + "a" * 32
    hs.retained[BIZ].append({"document_id": orphan, "content": "x", "tags": [BUSINESS_SCOPE_TAG]})
    report = reconcile_bank(conn, hs, BIZ, NOW, trigger="operator",
                            enforced_config=cfg.enforced_config)
    assert report.orphaned == [orphan]
    counts = run_projection_stage(conn, SOURCE, cfg, clock)
    assert (BIZ, orphan) in hs.deleted and counts["retired"] == 1 and _owed(conn)
    assert conn.execute("SELECT COUNT(*) FROM hindsight_pending_retirements").fetchone()[0] == 0


def test_an_unreadable_enforced_configuration_refuses(world, tmp_path) -> None:
    conn, hs, _ = world
    broken = ProjectionConfig(client=hs, bank_id=BIZ, usage_guard=Guard(), role="business",
                              enforced_config=tmp_path / "missing.json")
    counts = run_projection_stage(conn, SOURCE, broken, clock)
    assert counts["refused"] == 1 and hs.submits == []


def test_without_a_model_mental_models_are_reported_unavailable(world) -> None:
    from olo.hindsight.client import HindsightAPIError
    conn, hs, cfg = world
    hs.model_error = HindsightAPIError("no LLM", status_code=500)
    counts = run_projection_stage(conn, SOURCE, cfg, clock)
    assert set(counts["mental_models"].values()) == {"unavailable: HTTP 500"}
    assert counts["submitted"] == 3                     # documents are retained regardless
    # Hindsight kept the empty definitions: never reported as unchanged.
    again = run_projection_stage(conn, SOURCE, cfg, clock)
    assert set(again["mental_models"].values()) == {"not_generated"}


def test_a_version_moved_to_legacy_storage_is_retired_from_the_counterparty_bank(world) -> None:
    """X1 acceptance 15: a document Olo projected for an interpretation no longer in force
    (here a pre-X1 email version's document) is deleted, so it is no longer recallable."""
    conn, hs, _ = world
    cp = ProjectionConfig(client=hs, bank_id=CP, usage_guard=Guard(), await_commitment=False)
    hs.ensure_bank(CP)
    hs.retained[CP] = [{"document_id": "ledger:old:v4", "content": "customer request", "tags": []}]
    conn.execute("INSERT INTO hindsight_projection (signal_id, bank_id, content_sha256,"
                 " operation_id, status, confirmed_at) VALUES ('ledger:old:v4', ?, 'x', 'op0',"
                 " 'confirmed', ?)", (CP, NOW))
    conn.commit()
    counts = run_projection_stage(conn, SOURCE, cp, clock)
    assert counts["retired"] == 1 and (CP, "ledger:old:v4") in hs.deleted
    assert "ledger:old:v4" not in hs.docs(CP)
