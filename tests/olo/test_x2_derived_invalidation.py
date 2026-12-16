"""X2 Stage 1 derived memory invalidation (§5 Derived invalidation; Fable's combined ruling
D1–D6 and A1, A2, A5; olo.hindsight_derived).

A derived item's citations are Hindsight's claim, not proof of everything its text drew on: one
consolidation call reads up to eight facts and the observations recalled for them, but cites
only the fact that produced the answer, and a fact deleted while a consolidation runs is dropped
from the citations of the text it shaped.  ``Delta``'s ``observe`` writes exactly such text — the
wording of one document, citing another — so each test of finding D here fails on e2393c1625,
whose recall trusted the citations, for the reason the real server would.

Covered (the ruling's verification items, deterministically): 1 replacement and retirement in both
banks with no concurrency; 2 a deletion while a consolidation is held; 3 the recall window before
any projection; 4 a successor consolidation; 5 interruption, a failed or partial clear, and an
Olo restart; 6 rebuilding after a retirement with the attempt limit reached; 7 the business
refresh order; 8 a budget stop with a consolidation and a refresh running; 10 the supervisor's
configuration checks and the one-time upgrade clear; 11 scoped consolidation only.  Item 9 (the
server's own time limits) needs the real server: scripts/olo/x2/hindsight_async_probe.py.
Synthetic data and in-process doubles only."""
from __future__ import annotations

import sqlite3
import subprocess

import pytest

from olo.hindsight.client import HindsightAPIError
from olo.memory.recall import recall_business
from olo.projection import PROSE_STRATEGY, _fingerprint
from olo.store import connect
from tests.olo.memory.world import owner_fact
from tests.olo.test_s5_pipeline import Guard
from tests.olo.test_x1_remediation import BIZ, CP, both_cfg, clock, run_business
from tests.olo.test_x2_participants import SOURCE
from tests.olo.test_x2_replacement import (
    Delta,
    alice_recall,
    deleted_before_retained,
    item,
    renamed_pipeline,
    stage,
)

pytestmark = pytest.mark.not_integration


@pytest.fixture
def db(tmp_path):
    from olo.store import migrate
    c = connect(tmp_path / "olo.db")
    migrate(c)
    yield c
    c.close()


@pytest.fixture
def world(tmp_path):
    from tests.olo.memory.world import build
    c = build(tmp_path)
    c.execute("INSERT INTO olo_bindings VALUES ('business_id', 'biz', ?)",
              ("2026-12-11T12:00:00+00:00",))
    c.commit()
    owner_fact(c, "hours", "We open at nine.")
    yield c
    c.close()


@pytest.fixture
def children():
    procs: list[subprocess.Popen] = []
    yield procs
    for p in procs:
        if p.poll() is None:
            p.kill()
            p.wait(10)


def prose(doc: str, contact: str = "cid_a", **over) -> dict:
    """Verified-counterparty prose: consolidated, under the counterparty's scope."""
    return item(document_id=doc, strategy=PROSE_STRATEGY,
                tags=[f"ent:{contact}", "ym:2024-03", "olo:prose"],
                observation_scopes=[[f"ent:{contact}", "ym:*"], [f"ent:{contact}"]], **over)


def owed(conn, bank: str = CP) -> list[str]:
    return [r[0] for r in conn.execute("SELECT scope FROM hindsight_invalidation_due WHERE"
                                       " bank_id=? AND discharged_at IS NULL ORDER BY scope",
                                       (bank,))]


def texts(hs: Delta, bank: str = CP) -> set[str]:
    return {o["text"] for o in hs.observations.get(bank, [])}


A, B, C = prose("sig:a"), prose("sig:b"), prose("sig:c", contact="cid_c")
B2 = prose("sig:b", content="Order ORD-1 ships on 12 April.")


def three(db, hs, monkeypatch, **limits) -> None:
    """Two documents of one counterparty and one of another, consolidated; an observation
    worded from sig:b but citing only sig:a's fact, and one of the other counterparty."""
    stage(db, hs, monkeypatch, [A, B, C], **limits)
    hs.observe(CP, "Alice's order ships on 10 April (sig:b's wording)", "sig:a")
    hs.observe(CP, "Carol orders", "sig:c")


# ── Item 1: finding D without concurrency ─────────────────────────────────────

class TestCounterpartyScope:
    def test_replacing_one_document_clears_its_counterpartys_learned_memory(
            self, db, monkeypatch) -> None:
        hs = Delta()
        three(db, hs, monkeypatch)
        counts = stage(db, hs, monkeypatch, [A, B2, C])
        assert deleted_before_retained(hs, CP, "sig:b")
        assert texts(hs) == {"Carol orders"}                    # the stale wording is gone
        assert counts["invalidation_cleared"] == 1 and owed(db) == []
        cleared = {m for b, m in hs.clears if b == CP}
        assert cleared == hs.fact_ids(CP, "sig:a")              # per memory, that scope only
        assert hs.consolidations                                # rebuilt once cleared

    def test_retiring_one_document_clears_its_counterpartys_learned_memory(
            self, db, monkeypatch) -> None:
        """sig:b names no stored signal, so it is retired: its scope is still invalidated."""
        hs = Delta()
        three(db, hs, monkeypatch)
        counts = stage(db, hs, monkeypatch, [A, C])
        assert counts["retired"] == 1 and ("delete", CP, "sig:b") in hs.calls
        assert texts(hs) == {"Carol orders"} and owed(db) == []

    @pytest.mark.parametrize("change", ["structured", "unlinked"])
    def test_documents_never_consolidated_invalidate_nothing(
            self, db, monkeypatch, change) -> None:
        """Calendar, ledger and unlinked documents are never consolidated (D1, F4)."""
        hs = Delta()
        other = (item(document_id="ledger:x") if change == "structured"
                 else item(document_id="sig:u", strategy=PROSE_STRATEGY, tags=["ym:2024-03"]))
        stage(db, hs, monkeypatch, [A, other])
        hs.observe(CP, "Alice orders", "sig:a")
        stage(db, hs, monkeypatch, [A, {**other, "content": "Something else entirely."}])
        assert deleted_before_retained(hs, CP, other["document_id"])
        assert texts(hs) == {"Alice orders"} and hs.clears == []
        assert db.execute("SELECT COUNT(*) FROM hindsight_invalidation_due").fetchone()[0] == 0

    def test_a_document_never_deleted_withholds_its_scope_but_not_the_clear(
            self, db, monkeypatch) -> None:
        """A tracked document olo.db no longer wants and no rule retires (a metadata copy
        superseded after it was projected, say) stays on the server: recall withholds its
        scope's learned memory, but it is no deletion the clear waits for — the clear, and the
        bank's consolidation, are not held back by it."""
        from olo.hindsight_derived import learned_current
        hs = Delta()
        orphan = prose("doc:orphan")
        stage(db, hs, monkeypatch, [A, B, orphan])
        hs.observe(CP, "Alice's order ships on 10 April (sig:b's wording)", "sig:a")
        counts = stage(db, hs, monkeypatch, [A, B2])
        assert counts["invalidation_cleared"] == 1 and owed(db) == []
        assert texts(hs) == set() and hs.consolidations[-1:]           # rebuilt
        current = {i["document_id"]: _fingerprint(i) for i in (A, B2)}.get
        assert not learned_current(db, CP, "ent:cid_a", current)        # still withheld
        assert learned_current(db, CP, "ent:cid_c", current)

    def test_a_new_document_invalidates_nothing(self, db, monkeypatch) -> None:
        hs = Delta()
        stage(db, hs, monkeypatch, [A])
        hs.observe(CP, "Alice orders", "sig:a")
        stage(db, hs, monkeypatch, [A, B])
        assert texts(hs) == {"Alice orders"} and hs.clears == []


# ── Item 2: the deletion does not wait for a consolidation ────────────────────

def test_a_deletion_proceeds_while_a_consolidation_is_held_and_is_cleared_after(
        db, monkeypatch) -> None:
    hs = Delta()
    three(db, hs, monkeypatch)
    hs.consolidation_status = "processing"
    stage(db, hs, monkeypatch, [A, B, C, prose("sig:d")])       # a consolidation now runs
    [running] = [op for _, op in hs.consolidations if hs.ops[op] == "processing"]
    counts = stage(db, hs, monkeypatch, [A, B2, C, prose("sig:d")])
    assert deleted_before_retained(hs, CP, "sig:b")             # not held behind it
    assert counts["invalidation_waiting"] == 1 and owed(db) == ["ent:cid_a"]
    assert "Alice's order ships on 10 April (sig:b's wording)" in texts(hs)   # not cleared yet
    from olo.hindsight_derived import learned_current
    assert not learned_current(db, CP, "ent:cid_a", lambda d: None)          # but withheld
    hs.ops[running] = "completed"
    hs.consolidation_status = "completed"
    counts = stage(db, hs, monkeypatch, [A, B2, C, prose("sig:d")])
    assert counts["invalidation_cleared"] == 1 and texts(hs) == {"Carol orders"}


# ── Item 4: a successor consolidation Olo was never told of ───────────────────

def test_the_clear_waits_for_a_successor_consolidation(db, monkeypatch) -> None:
    hs = Delta()
    three(db, hs, monkeypatch)
    hs.server_consolidations.append((CP, "successor-1"))       # queued by the server itself
    hs.ops["successor-1"] = "pending"
    counts = stage(db, hs, monkeypatch, [A, B2, C])
    assert counts["invalidation_waiting"] == 1 and hs.clears == []
    hs.ops["successor-1"] = "completed"
    counts = stage(db, hs, monkeypatch, [A, B2, C])
    assert counts["invalidation_cleared"] == 1 and texts(hs) == {"Carol orders"}


# ── Item 5: interruption at each step ─────────────────────────────────────────

class TestInterruption:
    def test_a_failed_deletion_leaves_the_invalidation_owed(self, db, monkeypatch) -> None:
        """Step 1 is recorded before the deletion is sent: a deletion that fails (or a crash
        after the record) leaves the scope owed and withheld; the next run completes it."""
        hs = Delta()
        three(db, hs, monkeypatch)
        hs.delete_error = HindsightAPIError("unavailable", status_code=503)
        stage(db, hs, monkeypatch, [A, B2, C])
        assert owed(db) == ["ent:cid_a"] and hs.clears == []
        hs.delete_error = None
        stage(db, hs, monkeypatch, [A, B2, C])
        assert deleted_before_retained(hs, CP, "sig:b") and owed(db) == []
        assert texts(hs) == {"Carol orders"}

    def test_a_retirement_owes_before_its_deletion_is_sent(self, db, monkeypatch) -> None:
        """D3 step 1 for a retirement: a deletion that fails still leaves the scope owed (and
        withheld); the retirement completes and the scope is cleared on a later run."""
        hs = Delta()
        three(db, hs, monkeypatch)
        hs.delete_error = HindsightAPIError("unavailable", status_code=503)
        counts = stage(db, hs, monkeypatch, [A, C])
        assert counts["retire_failed"] == 1 and owed(db) == ["ent:cid_a"]
        assert counts["invalidation_waiting"] == 1 and hs.clears == []   # not before it is gone
        hs.delete_error = None
        stage(db, hs, monkeypatch, [A, C])
        assert ("delete", CP, "sig:b") in hs.calls and owed(db) == []
        assert texts(hs) == {"Carol orders"}

    def test_a_failed_clear_is_retried_and_survives_an_olo_restart(
            self, db, monkeypatch, tmp_path) -> None:
        hs = Delta()
        three(db, hs, monkeypatch)
        real = hs.clear_memory_observations
        hs.clear_memory_observations = lambda *a, **k: (_ for _ in ()).throw(
            HindsightAPIError("unavailable", status_code=503))
        counts = stage(db, hs, monkeypatch, [A, B2, C])
        assert counts["invalidation_failed"] == 1 and owed(db) == ["ent:cid_a"]
        assert not hs.consolidations[3:]                        # nothing consolidated meanwhile
        again = connect(tmp_path / "olo.db")                    # Olo restarts
        try:
            assert owed(again) == ["ent:cid_a"]
            hs.clear_memory_observations = real
            counts = stage(again, hs, monkeypatch, [A, B2, C])
            assert counts["invalidation_cleared"] == 1 and owed(again) == []
        finally:
            again.close()

    def test_a_clear_the_server_does_not_complete_is_not_discharged(
            self, db, monkeypatch) -> None:
        hs = Delta()
        three(db, hs, monkeypatch)
        hs.clear_memory_observations = lambda memory_id, bank_id=None: {"deleted_count": 0}
        counts = stage(db, hs, monkeypatch, [A, B2, C])
        assert counts["invalidation_failed"] == 1 and owed(db) == ["ent:cid_a"]


# ── Item 6: rebuilding after a retirement with the attempt limit reached ──────

def test_a_clear_resets_the_consolidation_attempts(db, monkeypatch) -> None:
    hs = Delta()
    hs.consolidation_drains = False                             # completes, drains nothing
    hs.pending[CP] = 3
    hs.count_memories = lambda *, consolidation_state, tags, bank_id=None: (
        hs.pending.get(bank_id, 0) if consolidation_state == "pending" else 0)
    for _ in range(3):
        stage(db, hs, monkeypatch, [A, B, C], max_consolidation_attempts=2)
    exhausted = stage(db, hs, monkeypatch, [A, B, C], max_consolidation_attempts=2)
    assert exhausted["consolidation_retries_exhausted"] == 1
    hs.observe(CP, "Alice's order ships on 10 April (sig:b's wording)", "sig:a")
    tried = len(hs.consolidations)
    counts = stage(db, hs, monkeypatch, [A, C], max_consolidation_attempts=2)   # no new prose
    assert counts["invalidation_cleared"] == 1
    assert len(hs.consolidations) == tried + 1                  # rebuilt after the clear


# ── Item 11: Olo's consolidation requests are always scoped ───────────────────

def test_every_consolidation_olo_requests_is_scoped(db, monkeypatch) -> None:
    hs = Delta()
    three(db, hs, monkeypatch)
    stage(db, hs, monkeypatch, [A, B2, C])
    assert hs.scopes and all(s == [["olo:prose"]] for s in hs.scopes)


# ── Items 1 and 3 in the business bank, and the recall window ─────────────────

@pytest.mark.parametrize("change", ["retired", "replaced"])
def test_a_business_document_changed_withholds_then_clears_the_banks_learned_memory(
        world, tmp_path, change) -> None:
    hs = Delta()
    cfg = both_cfg(hs, tmp_path)   # written once: its file's time dates config:enforced
    owner_fact(world, "parking", "Parking is behind the shop.")
    run_business(world, SOURCE, cfg, clock(12), owner="biz")
    hs.observe(BIZ, "Parking is behind the shop, and we open at nine.", "fact:hours")

    def recalled() -> tuple[set, set]:
        got = recall_business(world, hs, BIZ, "parking?",
                              enforced_config=cfg.business.enforced_config).items
        return ({i.text for i in got if i.type == "observation"},
                {i.document_id for i in got if i.type != "observation"})
    learned, facts = recalled()
    assert learned and "fact:hours" in facts                    # current: recalled
    if change == "retired":
        owner_fact(world, "parking", "Parking is behind the shop.", retract=True,
                   stated_at="2026-12-10T10:00:00+00:00")
    else:
        owner_fact(world, "parking", "Parking is on Main Street.",
                   stated_at="2026-12-10T10:00:00+00:00")
    learned, facts = recalled()                                 # before any projection
    assert learned == set() and "fact:hours" in facts           # withheld; the fact unchanged
    run_business(world, SOURCE, cfg, clock(13), owner="biz")
    assert texts(hs, BIZ) == set() and (BIZ, "*") in hs.clears
    assert owed(world, BIZ) == []
    assert all("behind the shop" not in t for t in recalled()[0])


def test_other_counterparties_learned_memory_is_unaffected(tmp_path) -> None:
    """Item 3: Alice's documents change in olo.db; recall runs before any projection."""
    from tests.olo.test_x2_participants import ALICE, CAROL, contact, crm, mail, with_conn
    from olo.memory.recall import recall_counterparty
    from tests.olo.test_x2_replacement import ALICE_ID, AT, handle
    p, hs = renamed_pipeline(tmp_path)
    p.run(mail("m2", sent=True, day=2, to=(CAROL,)))
    carol = contact(p, CAROL)
    hs.observe(p.bank, "Alice orders", handle("m1"))
    hs.observe(p.bank, "Carol orders", handle("m2"))
    crm(p.db, "crm1", AT.replace(day=2), (ALICE_ID, "Alice Able", (ALICE,)))
    assert alice_recall(p, hs) == []
    got = with_conn(p, recall_counterparty, hs, p.bank, carol, "order?").items
    assert {i.text for i in got if i.type == "observation"} == {"Carol orders"}
    assert handle("m2") in {i.document_id for i in got}


# ── Item 7: the business refresh order ────────────────────────────────────────

def test_a_refresh_over_old_content_ends_before_the_post_clear_refresh(world, tmp_path) -> None:
    hs = Delta()
    cfg = both_cfg(hs, tmp_path)
    owner_fact(world, "parking", "Parking is behind the shop.")
    run_business(world, SOURCE, cfg, clock(12), owner="biz")
    hs.refresh_status = "processing"
    owner_fact(world, "parking", "Parking is behind the shop.", retract=True,
               stated_at="2026-12-10T10:00:00+00:00")
    run_business(world, SOURCE, cfg, clock(13), owner="biz")    # cleared; refresh requested
    first = list(hs.refreshes)
    assert len(first) == 2
    owner_fact(world, "hours", "We open at ten.", stated_at="2026-12-10T11:00:00+00:00")
    run_business(world, SOURCE, cfg, clock(14), owner="biz")    # cleared again: owes another
    run_business(world, SOURCE, cfg, clock(15), owner="biz")
    assert hs.refreshes == first                                # none beside the running one
    for op in [o for o in hs.ops if o.startswith("refresh-")]:
        hs.ops[op] = "completed"                                # the old one ends …
    for key, model in hs.models.items():
        if key[0] == BIZ:
            model.update(content="old", last_refreshed_at="2026-12-11T15:30:00Z")
    hs.refresh_status, hs.refreshed_at = "completed", "2026-12-11T16:30:00Z"
    run_business(world, SOURCE, cfg, clock(16), owner="biz")
    assert len(hs.refreshes) == 4                               # … then Olo's, over final content
    cleared = world.execute("SELECT MAX(discharged_at) FROM hindsight_invalidation_due WHERE"
                            " bank_id=?", (BIZ,)).fetchone()[0]
    requested = world.execute("SELECT requested_at FROM hindsight_refresh_due").fetchone()[0]
    assert requested > cleared
    run_business(world, SOURCE, cfg, clock(17), owner="biz")
    assert world.execute("SELECT COUNT(*) FROM hindsight_refresh_due").fetchone()[0] == 0


# ── Item 8: a budget stop cancels nothing ─────────────────────────────────────

def test_a_budget_stop_cancels_nothing_and_both_settle_without_a_restart(
        world, tmp_path) -> None:
    hs = Delta()
    cp_guard, biz_guard = Guard(), Guard()
    cfg = both_cfg(hs, tmp_path, cp_guard, biz_guard)
    owner_fact(world, "parking", "Parking is behind the shop.")
    run_business(world, SOURCE, cfg, clock(12), owner="biz")
    hs.observe(BIZ, "Parking is behind the shop.", "fact:parking", "fact:hours")
    hs.refresh_status = hs.consolidation_status = "processing"
    owner_fact(world, "parking", "Parking is behind the shop.", retract=True,
               stated_at="2026-12-10T10:00:00+00:00")
    run_business(world, SOURCE, cfg, clock(13), owner="biz")    # a refresh and a consolidation
    running = {o: s for o, s in hs.ops.items() if s == "processing"}
    assert any(o.startswith("refresh-") for o in running)
    assert any(o.startswith("consolidation-") for o in running)
    retains, refreshes = [c for c in hs.calls if c[0] == "retain"], len(hs.refreshes)
    owner_fact(world, "closed", "We are closed on holidays.")
    cp_guard.exceeded = biz_guard.exceeded = True
    stopped = run_business(world, SOURCE, cfg, clock(14), owner="biz")
    assert stopped["business_bank"]["budget_exceeded"] == 1
    assert hs.cancelled == [] and [c for c in hs.calls if c[0] == "retain"] == retains
    assert len(hs.refreshes) == refreshes
    for op in running:
        hs.ops[op] = "completed"                                 # they finish on their own
    for key, model in hs.models.items():
        if key[0] == BIZ:
            model.update(content="refreshed", last_refreshed_at="2026-12-11T14:30:00Z")
    settled = run_business(world, SOURCE, cfg, clock(15), owner="biz")
    assert settled["business_bank"]["consolidation_completed"] == 1
    assert settled["business_bank"]["mental_models_refresh"] == "done"
    # No supervisor and no restart here: nothing waited on restart evidence.


# ── Item 10: the upgrade clear, and protection before it ──────────────────────

def _as_before_this_rule(db_path) -> None:
    c = sqlite3.connect(db_path)
    c.executescript("DROP TABLE hindsight_invalidation_due;"
                    " ALTER TABLE hindsight_projection DROP COLUMN retained_scope;")
    c.commit()
    c.close()


def test_an_upgraded_database_withholds_then_clears_every_banks_learned_memory(
        tmp_path) -> None:
    p, hs = renamed_pipeline(tmp_path)
    from tests.olo.test_x2_replacement import handle
    hs.observe(p.bank, "Alice orders", handle("m1"))
    assert any(i.type == "observation" for i in alice_recall(p, hs))
    _as_before_this_rule(p.db)
    assert not any(i.type == "observation" for i in alice_recall(p, hs))    # before migration
    p.run()                                                     # migrates: one full clear owed
    assert (p.bank, "*") in hs.clears and texts(hs, p.bank) == set()
    conn = connect(p.db)
    try:
        assert owed(conn, p.bank) == [] and conn.execute(
            "SELECT reason FROM hindsight_invalidation_due").fetchone()[0].startswith("upgrade")
    finally:
        conn.close()
    hs.observe(p.bank, "Alice orders again", handle("m1"))       # rebuilt
    assert {i.text for i in alice_recall(p, hs) if i.type == "observation"} == {
        "Alice orders again"}


# ── Item 10: the supervisor refuses a configuration Olo cannot rely on ────────

@pytest.fixture
def svc(tmp_path):
    from olo.hindsight_service import migrate as migrate_service
    from olo.store import migrate as migrate_store
    c = connect(tmp_path / "olo.db")
    migrate_store(c)
    migrate_service(c)
    yield c
    c.close()


@pytest.mark.parametrize("setting", [
    "HINDSIGHT_API_WORKERS=2", "HINDSIGHT_API_OPERATION_RETENTION_DAYS=7",
    "HINDSIGHT_API_CONSOLIDATION_WALL_TIMEOUT=0", "HINDSIGHT_API_REFLECT_WALL_TIMEOUT=-1",
    "HINDSIGHT_API_REFLECT_WALL_TIMEOUT=never"])
def test_the_supervisor_refuses_to_start_a_misconfigured_server(svc, tmp_path, setting) -> None:
    from datetime import timedelta
    from olo.hindsight_service import HindsightMisconfigured, start, supervise_once
    from tests.olo.test_hindsight_service import T0, answers, spec
    spawned: list = []
    s = spec(tmp_path)
    (s.home / ".env").write_text(f"HINDSIGHT_API_LLM_PROVIDER=none\n{setting}\n",
                                 encoding="utf-8")
    with pytest.raises(HindsightMisconfigured, match=setting.split("=")[0]):
        start(svc, s, T0.isoformat(), spawn=lambda _s: spawned.append(1) or (0, 0.0))
    assert supervise_once(svc, s, T0 + timedelta(minutes=1), check=answers("down"),
                          spawn=lambda _s: spawned.append(1) or (0, 0.0)) == "misconfigured"
    assert spawned == []


def test_a_dotenv_above_the_home_is_the_one_hindsight_reads(svc, tmp_path) -> None:
    """Hindsight loads the nearest .env from its working directory upward, over its process
    environment: one in a parent directory counts."""
    from olo.hindsight_service import HindsightMisconfigured, configuration_violations, start
    from tests.olo.test_hindsight_service import T0, spec
    s = spec(tmp_path)
    (s.home.parent / ".env").write_text("HINDSIGHT_API_WORKERS=4\n", encoding="utf-8")
    with pytest.raises(HindsightMisconfigured, match="HINDSIGHT_API_WORKERS"):
        start(svc, s, T0.isoformat(), spawn=lambda _s: pytest.fail("spawned"))
    (s.home / ".env").write_text("HINDSIGHT_API_LLM_PROVIDER=none\n", encoding="utf-8")
    assert configuration_violations(s) == []                   # the nearer one governs


def test_the_supervisor_starts_a_server_configured_as_olo_relies_on(
        svc, tmp_path, children) -> None:
    from olo.hindsight_service import start
    from tests.olo.test_hindsight_service import T0, spawner, spec
    s = spec(tmp_path)
    (s.home / ".env").write_text(
        "HINDSIGHT_API_WORKERS=1\nexport HINDSIGHT_API_OPERATION_RETENTION_DAYS=0\n"
        "HINDSIGHT_API_CONSOLIDATION_WALL_TIMEOUT='7200'\nHINDSIGHT_API_REFLECT_WALL_TIMEOUT=300\n",
        encoding="utf-8")
    spawn, calls = spawner(children)
    start(svc, s, T0.isoformat(), spawn=spawn)
    assert len(calls) == 1

