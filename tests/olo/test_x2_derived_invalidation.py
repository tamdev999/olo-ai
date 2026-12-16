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



# ── Derived-memory recovery corrections (Fable's disposition on 4952155f02) ───

def _supersede(p, msg_id: str) -> None:
    """olo.db records the message's signal as superseded: another document is authoritative."""
    conn = connect(p.db)
    try:
        conn.execute("UPDATE signal_resolution SET commitment_outcome='superseded'"
                     " WHERE signal_id=?", (f"c:{msg_id}",))
        conn.commit()
    finally:
        conn.close()


def _learned(p, scope: str) -> bool:
    from olo.hindsight_derived import learned_current
    from olo.memory.recall import _Registry
    from tests.olo.test_x2_participants import with_conn
    return with_conn(p, lambda c: learned_current(c, p.bank, scope, _Registry(c, p.bank).current))


def _deleted(hs, bank: str, doc: str) -> bool:
    return ("delete", bank, doc) in hs.calls


def _owed_in(p) -> list[str]:
    from tests.olo.test_x2_participants import with_conn
    return with_conn(p, owed, p.bank)


class TestSupersededSignalDocuments:
    """Correction 1: a signal document whose signal is recorded as superseded is retired; its
    scope is cleared and its learned memory restored."""

    def test_a_superseded_signal_document_is_retired_and_its_scope_restored(
            self, tmp_path) -> None:
        from tests.olo.test_x2_participants import ALICE, mail
        from tests.olo.test_x2_replacement import ALICE_ID, handle
        p, hs = renamed_pipeline(tmp_path)
        p.run(mail("m2", sent=True, day=2, to=(ALICE,), body="Your order ORD-2 is confirmed."))
        hs.observe(p.bank, "Alice orders twice", handle("m1"), handle("m2"))
        _supersede(p, "m1")
        assert not _learned(p, f"ent:{ALICE_ID}")          # withheld: m1 is no longer current
        p.run()
        assert _deleted(hs, p.bank, handle("m1")) and not _deleted(hs, p.bank, handle("m2"))
        assert _owed_in(p) == [] and hs.observations.get(p.bank, []) == []
        assert _learned(p, f"ent:{ALICE_ID}")               # restored
        hs.observe(p.bank, "Alice orders", handle("m2"))
        assert [i.text for i in alice_recall(p, hs) if i.type == "observation"] == ["Alice orders"]

    def test_superseded_participant_copies_are_retired(self, tmp_path) -> None:
        from tests.olo.test_x2_participants import ALICE, CAROL, CAROL_ID, copy, crm, mail
        from tests.olo.test_x2_replacement import ALICE_ID, AT
        p, hs = renamed_pipeline(tmp_path)
        crm(p.db, "crm1", AT, (ALICE_ID, "Alyce Abel", (ALICE,)),
            (CAROL_ID, "Carol Cole", (CAROL,)))
        p.run(mail("m3", sent=True, day=3, to=(ALICE, CAROL)))
        copies = [copy(ALICE_ID, "m3"), copy(CAROL_ID, "m3")]
        assert all(d in hs.docs(p.bank) for d in copies)
        hs.observe(p.bank, "Carol was copied on Alice's order", copies[1])
        _supersede(p, "m3")
        assert not _learned(p, f"ent:{CAROL_ID}")
        p.run()
        assert all(_deleted(hs, p.bank, d) for d in copies)
        assert _owed_in(p) == [] and _learned(p, f"ent:{CAROL_ID}")
        assert _learned(p, f"ent:{ALICE_ID}")

    def test_a_superseded_row_from_before_the_upgrade_withholds_and_clears_the_whole_bank(
            self, tmp_path) -> None:
        """A row with no recorded scope counts as the whole bank: while it is not current it
        withholds every counterparty's learned memory; retired, the whole bank is cleared."""
        from tests.olo.test_x2_participants import ALICE, CAROL, CAROL_ID, crm, mail, with_conn
        from tests.olo.test_x2_replacement import ALICE_ID, AT, handle
        p, hs = renamed_pipeline(tmp_path)
        crm(p.db, "crm1", AT, (ALICE_ID, "Alyce Abel", (ALICE,)),
            (CAROL_ID, "Carol Cole", (CAROL,)))
        p.run(mail("m4", sent=True, day=4, to=(CAROL,)))
        hs.observe(p.bank, "Carol orders", handle("m4"))

        def pre_upgrade(c) -> None:
            c.execute("UPDATE hindsight_projection SET retained_scope=NULL WHERE signal_id=?",
                      (handle("m1"),))
            c.commit()
        with_conn(p, pre_upgrade)
        assert _learned(p, f"ent:{CAROL_ID}")               # current: still recalled
        _supersede(p, "m1")
        assert not _learned(p, f"ent:{CAROL_ID}")           # one such row withholds every one
        p.run()
        assert _deleted(hs, p.bank, handle("m1")) and (p.bank, "*") in hs.clears
        assert _owed_in(p) == [] and _learned(p, f"ent:{CAROL_ID}")
        assert _learned(p, f"ent:{ALICE_ID}")


def test_a_document_with_unreadable_content_is_kept_withheld_and_named_by_health(
        tmp_path) -> None:
    """Correction 1, the other side: a document merely not projected at present (its content
    unreadable for now) is not retired; its scope stays withheld and health names it."""
    import re
    from datetime import UTC, datetime
    from olo.health import assess
    from tests.olo.test_x2_participants import with_conn
    from tests.olo.test_x2_replacement import ALICE_ID, handle
    p, hs = renamed_pipeline(tmp_path)
    hs.observe(p.bank, "Alice orders", handle("m1"))

    def lose_content(c) -> None:
        payload = c.execute("SELECT payload FROM signals WHERE external_id='c:m1'").fetchone()[0]
        for sha in set(re.findall(r"[0-9a-f]{64}", payload)):
            c.execute("DELETE FROM content_blobs WHERE sha256=?", (sha,))
        c.commit()
    with_conn(p, lose_content)
    r = p.run()
    assert not _deleted(hs, p.bank, handle("m1"))
    assert r.projection.get("learned_withheld_documents") == [handle("m1")]
    assert not _learned(p, f"ent:{ALICE_ID}")
    named = [c.message for c in with_conn(p, assess, datetime.now(UTC))]
    assert any(handle("m1") in m and "learned_withheld_documents" in m for m in named)


class TestUncitedObservations:
    """Correction 2: observations left in a counterparty's scope that cite nothing escalate the
    debt to the whole bank, recorded before the bank-wide clear."""

    def _uncited(self, hs) -> None:
        hs.observations.setdefault(CP, []).append(
            {"id": "o-uncited", "text": "Alice pays late", "sources": [],
             "tags": ["ent:cid_a", "olo:prose"]})

    def test_uncited_observations_escalate_to_a_whole_bank_debt_then_clear(
            self, db, monkeypatch) -> None:
        from olo.hindsight_derived import learned_current
        hs = Delta()
        three(db, hs, monkeypatch)
        self._uncited(hs)
        counts = stage(db, hs, monkeypatch, [A, B2, C])
        assert counts["invalidation_escalated"] == ["ent:cid_a"]
        assert owed(db) == ["*", "ent:cid_a"] and (CP, "*") not in hs.clears   # not yet sent
        current = {i["document_id"]: _fingerprint(i) for i in (A, B2, C)}.get
        assert not learned_current(db, CP, "ent:cid_c", current)      # the whole bank withheld
        counts = stage(db, hs, monkeypatch, [A, B2, C])
        assert (CP, "*") in hs.clears and counts["invalidation_cleared"] >= 1
        assert owed(db) == [] and hs.observations.get(CP, []) == []
        assert learned_current(db, CP, "ent:cid_c", current)

    def test_a_failed_read_or_citations_left_do_not_escalate(self, db, monkeypatch) -> None:
        hs = Delta()
        three(db, hs, monkeypatch)
        self._uncited(hs)
        real = hs.list_memories
        hs.list_memories = lambda **kw: (_ for _ in ()).throw(
            HindsightAPIError("unavailable", status_code=503))
        counts = stage(db, hs, monkeypatch, [A, B2, C])
        assert counts["invalidation_failed"] == 1 and "invalidation_escalated" not in counts
        assert owed(db) == ["ent:cid_a"]
        hs.list_memories = real
        hs.clear_memory_observations = lambda memory_id, bank_id=None: {"deleted_count": 0}
        hs.observations[CP] = [o for o in hs.observations[CP] if o["id"] != "o-uncited"]
        counts = stage(db, hs, monkeypatch, [A, B2, C])               # cited ones remain
        assert counts["invalidation_failed"] == 1 and "invalidation_escalated" not in counts
        assert owed(db) == ["ent:cid_a"]


def test_an_untracked_business_document_whose_deletion_fails_holds_everything_back(
        world, tmp_path) -> None:
    """Correction 3: reconciliation queues a document the business bank holds and Olo does not
    track.  While its deletion fails: no clear, no discharge, no consolidation and no learned
    recall; once it succeeds, all of them."""
    hs = Delta()
    cfg = both_cfg(hs, tmp_path)   # written once: its file's time dates config:enforced
    run_business(world, SOURCE, cfg, clock(12), owner="biz")
    hs.retain([{"document_id": "fact:ghost", "content": "Ghosts get a discount.",
                "tags": ["olo:business"], "context": ""}],
              operation_id="srv-ghost", async_=True, bank_id=BIZ)
    hs.observe(BIZ, "Ghosts get a discount, and we open at nine.", "fact:ghost", "fact:hours")
    world.execute("INSERT INTO hindsight_pending_retirements (bank_id, document_id, reason,"
                  " noted_at) VALUES (?, 'fact:ghost', 'unwanted by olo.db, untracked"
                  " (reconciliation)', '2026-12-11T12:30:00+00:00')", (BIZ,))
    world.commit()

    def learned() -> list[str]:
        return [i.text for i in recall_business(world, hs, BIZ, "ghosts?",
                                                enforced_config=cfg.business.enforced_config)
                .items if i.type == "observation"]
    assert learned() == []                                    # withheld once it is queued
    consolidations = len(hs.consolidations)
    hs.delete_error = HindsightAPIError("unavailable", status_code=503)
    for hour in (13, 14):
        counts = run_business(world, SOURCE, cfg, clock(hour), owner="biz")["business_bank"]
        assert counts["retire_failed"] == 1 and counts.get("invalidation_waiting")
        assert owed(world, BIZ) == ["*"] and not [c for c in hs.clears if c[0] == BIZ]
        assert len(hs.consolidations) == consolidations and learned() == []
    hs.delete_error = None
    counts = run_business(world, SOURCE, cfg, clock(15), owner="biz")["business_bank"]
    assert counts["retired"] == 1 and (BIZ, "*") in hs.clears and owed(world, BIZ) == []
    hs.observe(BIZ, "We open at nine.", "fact:hours")
    assert learned() == ["We open at nine."]


# ── Targeted final remediation (Technical Neon's verification of 00fc19f6c4) ──

class TestUnexpectedAbsenceAtReplacement:
    """M2: a confirmed, tracked document deleted from the server out of band, whose rendering
    then changes before reconciliation runs.  The replacement finds it absent; what was learned
    from it is invalidated as reconciliation would (§5, D4), and the business bank owes its
    refresh."""

    def test_a_counterparty_document_found_absent_at_replacement_owes_its_scope(
            self, db, monkeypatch) -> None:
        hs = Delta()
        three(db, hs, monkeypatch)
        stage(db, hs, monkeypatch, [A, B, C])        # reconciled now: not due again for a day
        assert db.execute("SELECT COUNT(*) FROM hindsight_reconciliations").fetchone()[0] == 1
        hs.keep_partial = True                       # the server keeps what still cites A
        hs.observe(CP, "Alice's order is paid by card (sig:b's wording)", "sig:a", "sig:b")
        hs.delete_document("sig:b", bank_id=CP)      # out of band: Olo is not told
        calls = len(hs.calls)
        counts = stage(db, hs, monkeypatch, [A, B2, C])
        assert "reconcile_missing" not in counts                         # not reconciliation's
        assert ("delete", CP, "sig:b") not in hs.calls[calls:]          # nothing to delete
        assert counts.get("invalidation_cleared") == 1 and owed(db) == []
        assert all("paid by card" not in t for t in texts(hs))

    def test_a_new_document_found_absent_still_owes_nothing(self, db, monkeypatch) -> None:
        hs = Delta()
        stage(db, hs, monkeypatch, [A])
        stage(db, hs, monkeypatch, [A, B])
        assert db.execute("SELECT COUNT(*) FROM hindsight_invalidation_due").fetchone()[0] == 0

    def test_a_business_document_found_absent_at_replacement_owes_a_refresh(
            self, world, tmp_path) -> None:
        hs = Delta()
        cfg = both_cfg(hs, tmp_path)   # written once: its file's time dates config:enforced
        run_business(world, SOURCE, cfg, clock(12), owner="biz")
        run_business(world, SOURCE, cfg, clock(12), owner="biz")  # reconciled: due in a day
        refreshes = len(hs.refreshes)
        hs.delete_document("fact:hours", bank_id=BIZ)           # out of band
        owner_fact(world, "hours", "We open at ten.", stated_at="2026-12-10T10:00:00+00:00")
        counts = run_business(world, SOURCE, cfg, clock(13), owner="biz")["business_bank"]
        assert "reconcile_missing" not in counts
        reason = world.execute("SELECT reason FROM hindsight_invalidation_due WHERE bank_id=?"
                               " AND scope='*'", (BIZ,)).fetchone()
        assert reason is not None and "fact:hours" in reason[0]
        run_business(world, SOURCE, cfg, clock(14), owner="biz")
        assert len(hs.refreshes) > refreshes                    # the owed refresh requested


class TestSeveralSourcesShareTheCounterpartyBank:
    """B1: Gmail and Calendar each run the projection stage for the one counterparty bank.  What
    the bank should hold is every source's; a Calendar run neither reports healthy Gmail
    documents as withheld nor clears a scope while a Gmail replacement is still owed."""

    def _calendar_run(self, p, hs, record_health: bool = False) -> dict:
        from datetime import UTC, datetime
        from olo.health import record_run
        from olo.projection import ProjectionConfig, ProjectionLimits, run_projection_stage
        conn = connect(p.db)
        try:
            counts = run_projection_stage(
                conn, "gcal_biz", ProjectionConfig(client=hs, bank_id=p.bank,
                                                   usage_guard=Guard(),
                                                   limits=ProjectionLimits()),
                lambda: datetime.now(UTC))
            if record_health:
                record_run(conn, "gcal_biz", datetime.now(UTC).isoformat(), run_status="ok",
                           error=None, fetched=0, inserted=0, identity=(0, 0, 0),
                           commitment_enabled=False, commitment={}, projection_enabled=True,
                           projection=counts)
                conn.commit()
            return counts
        finally:
            conn.close()

    def _two_emails(self, tmp_path):
        from tests.olo.test_x2_participants import ALICE, mail
        p, hs = renamed_pipeline(tmp_path)
        p.run(mail("m2", sent=True, day=2, to=(ALICE,), body="Your order ORD-2 is confirmed."))
        return p, hs

    def test_a_healthy_calendar_run_reports_no_gmail_document_withheld(self, tmp_path) -> None:
        from datetime import UTC, datetime
        from olo.health import assess
        from tests.olo.test_x2_participants import with_conn
        from tests.olo.test_x2_replacement import ALICE_ID
        p, hs = self._two_emails(tmp_path)
        counts = self._calendar_run(p, hs, record_health=True)
        assert "learned_withheld_documents" not in counts
        named = [c.message for c in with_conn(p, assess, datetime.now(UTC))]
        assert not any("learned_withheld_documents" in m for m in named), named
        assert _learned(p, f"ent:{ALICE_ID}")

    def test_a_calendar_run_does_not_clear_while_a_gmail_replacement_is_owed(
            self, tmp_path) -> None:
        """Multi-source partial replacement: a name correction re-renders both of Alice's
        emails; Gmail's run may replace only one (its cap), and the clear waits for the other —
        in Gmail's run and in Calendar's."""
        from olo.projection import ProjectionLimits
        from tests.olo.test_x2_participants import crm
        from tests.olo.test_x2_replacement import ALICE, ALICE_ID, AT, handle
        p, hs = self._two_emails(tmp_path)
        hs.observe(p.bank, "Alyce orders twice", handle("m1"), handle("m2"))
        crm(p.db, "crm1", AT.replace(day=3), (ALICE_ID, "Alice Able", (ALICE,)))
        p.limits = ProjectionLimits(max_docs_per_run=1)
        gmail = p.run().projection
        assert gmail.get("replaced") == 1 and gmail.get("invalidation_waiting") == 1
        scope = f"ent:{ALICE_ID}"
        calendar = self._calendar_run(p, hs)
        assert calendar.get("invalidation_waiting") == 1 and "invalidation_cleared" not in calendar
        assert _owed_in(p) == [scope] and not [c for c in hs.clears if c[0] == p.bank]
        assert not _learned(p, scope)
        p.limits = ProjectionLimits()
        p.run()                                                   # Gmail replaces the other
        assert _owed_in(p) == [] and hs.observations.get(p.bank, []) == []
        assert _learned(p, scope)

    def test_a_calendar_run_does_not_discharge_the_upgrade_while_gmail_rows_wait(
            self, tmp_path) -> None:
        """Upgrade: every earlier confirmation is replaced once and the bank owes one full
        clear; a Calendar run before Gmail has replaced its rows must not discharge it."""
        from olo.hindsight_derived import WHOLE_BANK, owe_invalidation
        from olo.store import migrate
        from tests.olo.test_x2_participants import with_conn
        from tests.olo.test_x2_replacement import _as_before_the_contract
        p, hs = self._two_emails(tmp_path)
        _as_before_the_contract(p.db)            # confirmations from before the contract

        def upgraded(c) -> None:                  # the upgrade, as the next run migrates
            migrate(c)
            owe_invalidation(c, p.bank, WHOLE_BANK, "2026-12-16T00:00:00Z", "upgrade")
            c.commit()
        with_conn(p, upgraded)
        calendar = self._calendar_run(p, hs)
        assert calendar.get("invalidation_waiting") == 1 and _owed_in(p) == ["*"]
        assert not [c for c in hs.clears if c[0] == p.bank]
        p.run()                                                   # Gmail replaces both
        assert _owed_in(p) == [] and (p.bank, "*") in hs.clears


class TestRecallFollowsCommitmentEligibility:
    """M1: recall's notion of a signal document's current rendering follows the projection's
    commitment-eligibility setting, both ways; olo.db's exact reads are unaffected."""

    def _pending(self, tmp_path):
        from tests.olo.test_x2_participants import with_conn
        from tests.olo.test_x2_replacement import handle
        p, hs = renamed_pipeline(tmp_path)
        hs.observe(p.bank, "Alice orders", handle("m1"))

        def unsettle(c) -> None:
            c.execute("UPDATE signal_resolution SET commitment_status='pending'"
                      " WHERE signal_id='c:m1'")
            c.commit()
        with_conn(p, unsettle)
        return p, hs

    @pytest.mark.parametrize("await_commitment", [True, False])
    def test_recall_matches_the_projection_setting(self, tmp_path, await_commitment) -> None:
        from olo.memory.recall import recall_counterparty
        from tests.olo.test_x2_participants import with_conn
        from tests.olo.test_x2_replacement import ALICE_ID, handle
        p, hs = self._pending(tmp_path)
        got = with_conn(p, lambda c: recall_counterparty(
            c, hs, p.bank, ALICE_ID, "order?", await_commitment=await_commitment)).items
        if await_commitment:      # the projection waits for the commitment: not current
            assert got == []
        else:                     # projected as it is: current, learned memory included
            assert handle("m1") in {i.document_id for i in got}
            assert "Alice orders" in {i.text for i in got if i.type == "observation"}
        # The exact path still holds the signal itself.
        assert with_conn(p, lambda c: c.execute(
            "SELECT COUNT(*) FROM signals WHERE external_id='c:m1'").fetchone()[0]) == 1

    def test_recall_by_default_follows_the_projection_default(self, tmp_path) -> None:
        """ProjectionConfig waits for commitments by default; so does recall."""
        from olo.memory.recall import recall_counterparty
        from tests.olo.test_x2_participants import with_conn
        from tests.olo.test_x2_replacement import ALICE_ID
        p, hs = self._pending(tmp_path)
        assert with_conn(p, lambda c: recall_counterparty(c, hs, p.bank, ALICE_ID,
                                                          "order?")).items == []
