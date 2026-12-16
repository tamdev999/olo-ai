"""X1 final technical corrections (Neon's re-audit of 5866204a20): R1–R4, each reproduction
turned into the behaviour now guaranteed, at stage level.

R1 is the fencing of a projection holder whose lease expired mid-stage and was taken: it stops
with ``LeaseLost``, writes nothing to olo.db and records no failure (ADV 1a–1c).  R2 is a lost
mental-model reply whose server operation a budget stop cancelled before it was adopted.  R3 is
the business profile's signal reference in the canonical-signal migration.  R4 is the manual
reconciliation, fenced like the scheduled stage.  Synthetic data and in-process doubles only."""
from __future__ import annotations

import argparse
import inspect
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from olo.hindsight.client import HindsightError
from olo.store import LeaseLost, acquire_run, connect, finish_run
from tests.olo.memory.test_business_bank_stage import TwoBanks
from tests.olo.memory.world import ALICE, NOW, OWNER, SOURCE, build, owner_fact
from tests.olo.test_s5_pipeline import Guard
from tests.olo.test_x1_remediation import (
    BIZ,
    at,
    both_cfg,
    business_cfg,
    clock,
    run_business,
)

pytestmark = pytest.mark.not_integration

LEASE = "projection:biz"


@pytest.fixture
def conn(tmp_path):
    c = build(tmp_path)
    c.execute("INSERT INTO olo_bindings VALUES ('business_id', 'biz', ?)", (NOW,))
    c.commit()
    yield c
    c.close()


class Clock:
    """A holder's clock, moved forward while it is paused."""

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class PausingGuard(Guard):
    """The usage guard of holder A: the first time A consults it from inside *phase*, A is
    paused there (as a host suspend would) and *pause* runs — the successor's turn."""

    def __init__(self, phase: str, pause: Callable[[], None]) -> None:
        super().__init__()
        self.phase, self.pause, self.paused = phase, pause, False

    def hourly_usage(self):
        if not self.paused and any(f.function == self.phase for f in inspect.stack()):
            self.paused = True
            self.pause()
        return super().hourly_usage()


def _successor_takes_the_lease(tmp_path, a_clock: Clock, at_: datetime) -> str:
    """A's lease (900 s) has expired: A's clock moves past it, and a successor on its own
    connection takes the lease (A's run is abandoned).  Returns the successor's run id."""
    a_clock.now = at_ + timedelta(minutes=20)
    other = connect(tmp_path / "olo.db")
    try:
        return acquire_run(LEASE, "successor", other, clock=lambda: at_ + timedelta(minutes=16))
    finally:
        other.close()


def _new_message(conn, external_id: str, body: str) -> None:
    """One more verified message from Alice, ingested at the source's committed cursor."""
    import hashlib

    from olo.signals import ContentBlob, NormalizedSignal
    from olo.store import ensure_signal_resolution, get_checkpoint, ingest_batch
    raw = body.encode()
    sha = hashlib.sha256(raw).hexdigest()
    sig = NormalizedSignal(
        source=SOURCE, external_id=external_id, kind="email.content",
        occurred_at=at(10, 10), subject="sub",
        payload={"direction": "received", "content_refs": [
            {"sha256": sha, "media_type": "text/plain", "size": len(raw), "role": "body"}]},
        blobs=(ContentBlob(sha, "text/plain", raw),))
    cursor = get_checkpoint(SOURCE, conn)
    run = acquire_run(SOURCE, "test", conn)
    ingest_batch(SOURCE, run, (sig,), cursor, cursor, conn)
    finish_run(SOURCE, run, "succeeded", conn)
    conn.execute("BEGIN IMMEDIATE")
    ensure_signal_resolution(conn, [sig], SOURCE, NOW)
    conn.execute("UPDATE signal_resolution SET identity_status='resolved', contact_id=?"
                 " WHERE signal_id=? AND source=?", (ALICE, external_id, SOURCE))
    conn.execute("COMMIT")


def _runs(conn, owner: str) -> list[str]:
    return [r[0] for r in conn.execute("SELECT status FROM ingest_runs WHERE source=?"
                                       " AND owner=?", (LEASE, owner))]


def test_r1_a_superseded_holder_never_overwrites_its_successors_outbox(conn, tmp_path) -> None:
    """ADV 1a: holder A pauses inside its submissions, before recording them; the successor
    takes the expired lease and confirms every document.  When A resumes it stops with
    LeaseLost: the successor's confirmed outbox rows, attempts and operations are untouched,
    nothing is retained twice, and A's run never reports success."""
    owner_fact(conn, "hours", "We open at nine.")
    hs = TwoBanks()
    a_clock = Clock(at(12))
    successor: dict = {}

    def pause() -> None:
        a_clock.now = at(12) + timedelta(minutes=20)
        other = connect(tmp_path / "olo.db")
        try:
            successor["counts"] = run_business(
                other, SOURCE, business_cfg(hs, tmp_path),
                lambda: at(12) + timedelta(minutes=16), owner="successor")
        finally:
            other.close()

    cfg = business_cfg(hs, tmp_path, guard=PausingGuard("_submit", pause))
    with pytest.raises(LeaseLost):
        run_business(conn, SOURCE, cfg, a_clock, owner="A")
    n = successor["counts"]["submitted"]
    assert successor["counts"].get("busy") is None and n >= 2
    outbox = conn.execute("SELECT signal_id, status, confirmed_at FROM hindsight_projection"
                          " WHERE bank_id=?", (BIZ,)).fetchall()
    assert len(outbox) == n and all(s == "confirmed" and c for _, s, c in outbox)
    assert ("fact:hours", "confirmed") in {(d, s) for d, s, _ in outbox}
    assert conn.execute("SELECT COUNT(*) FROM hindsight_operations WHERE bank_id=?"
                        " AND (status <> 'completed' OR detail LIKE 'submit failed%')",
                        (BIZ,)).fetchone()[0] == 0
    retained = [i["document_id"] for i in hs.retained[BIZ]]
    assert len(retained) == len(set(retained)) == n
    assert "succeeded" not in _runs(conn, "A") and _runs(conn, "successor") == ["succeeded"]


def test_r1_a_superseded_holder_leaves_no_intent_that_blocks_the_owed_refresh(conn,
                                                                            tmp_path) -> None:
    """ADV 1b: a deletion makes a refresh owed; holder A's lease is taken just before it
    requests the refresh.  A stops with LeaseLost and writes no ``intent:`` operation, so the
    next holder refreshes what is owed at once instead of waiting out the request timeout."""
    owner_fact(conn, "hours", "We open at nine.")
    hs = TwoBanks()
    # Written once: the file's time dates config:enforced, and a rewrite in a later second would
    # change its rendering, owing a replacement whose clear the refresh then waits for (§5) -- a
    # second obligation this scenario does not set up.
    base = business_cfg(hs, tmp_path)
    run_business(conn, SOURCE, base, clock(12), owner="first")
    owner_fact(conn, "hours", "We open at nine.", retract=True,
               stated_at="2026-12-11T12:10:00+00:00")
    a_clock = Clock(at(13))
    taken: list[str] = []
    cfg = replace(base, usage_guard=PausingGuard(
        "_refresh_owed", lambda: taken.append(_successor_takes_the_lease(tmp_path, a_clock,
                                                                          at(13)))))
    with pytest.raises(LeaseLost):
        run_business(conn, SOURCE, cfg, a_clock, owner="A")
    assert hs.refreshes == []
    assert conn.execute("SELECT COUNT(*) FROM hindsight_operations WHERE operation_id"
                        " LIKE 'intent:%'").fetchone()[0] == 0
    other = connect(tmp_path / "olo.db")
    finish_run(LEASE, taken[0], "succeeded", other, clock=lambda: at(13) + timedelta(minutes=17))
    other.close()
    later = run_business(conn, SOURCE, base, lambda: at(13) + timedelta(minutes=25),
                         owner="next")
    assert later["mental_models_refresh"] != "waiting"
    assert len(hs.refreshes) == 2


def test_r1_a_superseded_holder_records_no_consolidation_failure(conn, tmp_path) -> None:
    """ADV 1c: holder A's lease is taken just before it triggers consolidation.  A stops with
    LeaseLost; no failed consolidation is recorded, so no retry attempt is burned."""
    owner_fact(conn, "hours", "We open at nine.")
    hs = TwoBanks()
    a_clock = Clock(at(12))
    cfg = business_cfg(hs, tmp_path, guard=PausingGuard(
        "_consolidate", lambda: _successor_takes_the_lease(tmp_path, a_clock, at(12))))
    with pytest.raises(LeaseLost):
        run_business(conn, SOURCE, cfg, a_clock, owner="A")
    assert cfg.usage_guard.paused and hs.consolidations == []
    assert conn.execute("SELECT COUNT(*) FROM hindsight_operations WHERE kind='consolidation'"
                        ).fetchone()[0] == 0


def test_r2_a_lost_refresh_reply_is_adopted_and_a_budget_stop_cancels_nothing(conn,
                                                                              tmp_path) -> None:
    """ADV 2, under X2 Stage 1 (ruling A1): a refresh request's reply is lost, and the
    counterparty bank then stops on budget.  The stop cancels nothing and submits nothing; the
    intents are adopted from Hindsight's listing, nothing is requested beside them, and the
    owed refresh settles once they complete — no restart needed."""
    owner_fact(conn, "hours", "We open at nine.")
    hs = TwoBanks()
    cp_guard, biz_guard = Guard(), Guard()
    cfg = both_cfg(hs, tmp_path, cp_guard, biz_guard)
    run_business(conn, SOURCE, cfg, clock(12), owner="r")
    owner_fact(conn, "hours", "We open at nine.", retract=True,
               stated_at="2026-12-11T12:10:00+00:00")
    real = hs.refresh_mental_model
    hs.refresh_status = "processing"

    def lost(model_id, bank_id=None):
        real(model_id, bank_id=bank_id)
        raise HindsightError("connection reset")            # sent; reply lost
    hs.refresh_mental_model = lost
    run_business(conn, SOURCE, cfg, clock(13), owner="r")
    hs.refresh_mental_model = real
    assert conn.execute("SELECT COUNT(*) FROM hindsight_operations WHERE operation_id"
                        " LIKE 'intent:%' AND status='submitted'").fetchone()[0] == 2
    hs.listed = [{"id": f"refresh-{m}-{n}", "task_type": "refresh_mental_model",
                  "status": "processing", "mental_model_id": m,
                  "created_at": "2026-12-11T13:00:01Z"}
                 for n, (_, m) in enumerate(hs.refreshes, 1)]
    # As Hindsight 1.2.1: each bank lists its own operations, newest first.
    hs.list_operations = lambda limit=10, status=None, bank_id=None, offset=0, task_type=None: {
        "operations": [o for o in hs.listed if bank_id == BIZ and status in (None, o["status"])
                       and task_type in (None, o["task_type"])][offset:offset + limit],
        "total": len(hs.listed) if bank_id == BIZ else 0}
    _new_message(conn, "m-new", "A new message.")
    cp_guard.exceeded = True
    stopped = run_business(conn, SOURCE, cfg, lambda: at(13) + timedelta(minutes=5), owner="r")
    assert stopped["budget_exceeded"] == 1 and "swept_cancelled" not in stopped
    assert hs.cancelled == [] and stopped["submitted"] == 0
    assert conn.execute("SELECT COUNT(*) FROM hindsight_operations WHERE operation_id"
                        " LIKE 'intent:%'").fetchone()[0] == 0      # adopted
    assert {r[0] for r in conn.execute("SELECT status FROM hindsight_operations WHERE"
                                       " kind='mental_model' AND operation_id LIKE 'refresh-%'"
                                       )} == {"submitted"}
    cp_guard.budget_usd = biz_guard.budget_usd = 1_000_000.0       # the budget allows again
    run_business(conn, SOURCE, cfg, lambda: at(13) + timedelta(minutes=10), owner="r")
    assert len(hs.refreshes) == 2                                   # none beside them
    for op in hs.listed:
        op["status"] = "completed"
        hs.ops[op["id"]] = "completed"
    for key, model in hs.models.items():
        if key[0] == BIZ:
            model.update(content="refreshed", last_refreshed_at="2026-12-11T13:15:00Z")
    run_business(conn, SOURCE, cfg, lambda: at(13) + timedelta(minutes=20), owner="r")
    assert len(hs.refreshes) == 2
    assert conn.execute("SELECT COUNT(*) FROM hindsight_refresh_due").fetchone()[0] == 0


def test_r3_the_business_profiles_signal_reference_is_migrated(conn) -> None:
    """ADV 3: a business profile stated from a signal before canonical identity cites it by
    external id alone; the migration rewrites it, and an unresolvable one is marked and
    reported like every other reference."""
    from olo.memory.signal_migration import migrate_signal_references, unresolved_references
    from olo.memory.vault import state_profile
    for n, name in enumerate(("Acme Plumbing", "Acme Plumbing and Heating")):
        state_profile(conn, name=name, time_zone="America/New_York", author=OWNER,
                      approver=OWNER, approval="owner:entry-1",
                      source_handle="sig:gmail_biz:m-a2",
                      stated_at=f"2026-12-1{n}T09:00:00+00:00", recorded_at=NOW)
    conn.execute("UPDATE business_profile_versions SET source_handle='sig:m-a2' WHERE version=1")
    conn.execute("UPDATE business_profile_versions SET source_handle='sig:nope' WHERE version=2")
    conn.commit()
    report = migrate_signal_references(conn)
    conn.commit()
    got = dict(conn.execute("SELECT version, source_handle FROM business_profile_versions"))
    assert got == {1: "sig:gmail_biz:m-a2", 2: "legacy:sig:nope"}
    assert report["columns"]["business_profile_versions.source_handle"] == {
        "rewritten": 1, "unresolved": 1}
    assert unresolved_references(conn) == {"business_profile_versions.source_handle": 1}
    assert migrate_signal_references(conn)["rewritten"] == 0


def test_r4_manual_reconciliation_is_fenced(conn, tmp_path, monkeypatch) -> None:
    """The operator's reconcile: every Hindsight call renews the lease, so when the lease is
    taken while it lists a bank, it stops before reading on and records no reconciliation."""
    from olo.hermes_plugin import cli_hindsight
    owner_fact(conn, "hours", "We open at nine.")
    hs = TwoBanks()
    run_business(conn, SOURCE, both_cfg(hs, tmp_path), clock(12), owner="r")
    before = conn.execute("SELECT COUNT(*) FROM hindsight_reconciliations").fetchone()[0]
    operator = Clock(at(13))
    monkeypatch.setattr(cli_hindsight, "_conn", lambda: conn)
    monkeypatch.setattr(cli_hindsight, "_now_dt", operator)
    monkeypatch.setattr("olo.hindsight.client.HindsightConfig.for_business",
                        staticmethod(lambda *a, **k: None))
    monkeypatch.setattr("olo.hindsight.client.HindsightClient", lambda cfg: hs)
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: tmp_path)
    real, pages = hs.list_documents, []

    def list_documents(**kw):
        pages.append(kw)
        if len(pages) == 1:
            _successor_takes_the_lease(tmp_path, operator, at(13))
        return real(**kw)
    hs.list_documents = list_documents
    with pytest.raises(SystemExit, match="projection lease was taken"):
        cli_hindsight._cmd_reconcile(argparse.Namespace(bank="all", enforced_config=None))
    assert conn.execute("SELECT COUNT(*) FROM hindsight_reconciliations").fetchone()[0] == before
    assert len(pages) == 1
