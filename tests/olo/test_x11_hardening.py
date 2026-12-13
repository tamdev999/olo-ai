"""X1.1 associated hardening: malformed usage statistics fail closed; an unhashable executor
operation is a protocol refusal; the scheduling rules see sub-minute ends and microsecond starts;
the consolidation check reads every page; the owner commands work on a fresh database and close
their connections; reconciliation reports a document whose retirement has not taken effect;
manual retry and setup writes are fenced by the projection lease.
"""
from __future__ import annotations

import argparse
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from olo.projection import ProjectionConfig, run_projection_stage
from tests.olo.memory.test_business_bank_stage import TwoBanks
from tests.olo.memory.world import ALICE, NOW, build, owner_fact
from tests.olo.test_s5_pipeline import Guard

pytestmark = pytest.mark.not_integration

CP = "olo-cp"


@pytest.fixture
def conn(tmp_path):
    c = build(tmp_path)
    yield c
    c.close()


# ── Hardening ────────────────────────────────────────────────────────────────

class TestUsageStatistics:
    @pytest.mark.parametrize("tokens", [
        {"input": None, "output": 3}, {"input": 3, "output": None}, {"input": "many", "output": 1},
        {"input": -1, "output": 1}, {"input": 1.5, "output": 1}, {"input": True, "output": 1},
        {"input": [1], "output": 1},
    ])
    def test_malformed_counts_are_unavailable_statistics(self, tokens) -> None:
        from olo.hindsight.budget import StatsUnavailableError, parse_stats
        with pytest.raises(StatsUnavailableError):
            parse_stats({"buckets": [{"tokens": tokens}]})

    def test_sparse_counts_are_still_read(self) -> None:
        from olo.hindsight.budget import parse_stats
        snap = parse_stats({"buckets": [{"tokens": {"input": 4, "output": 2, "thoughts": None}},
                                        {"tokens": {"output": "3"}}, {}]})
        assert (snap.input_tokens, snap.output_tokens) == (4, 5)

    def test_the_projection_submits_nothing_on_null_statistics(self, conn, monkeypatch) -> None:
        from olo.hindsight.budget import UsageGuard

        class Server:
            _cfg = object()

            def _bank_path(self, path, bank):
                return f"/v1/default/banks/{bank}{path}"

        def answer(cfg, method, path, params=None, **kw):
            if path == "/version":
                return {"features": {"llm_trace": True}}
            return {"buckets": [{"time": "2026-12-11T11:00:00Z",
                                 "tokens": {"input": None, "output": 1}}]}

        monkeypatch.setattr("olo.hindsight.client._request", answer)
        owner_fact(conn, "terms", "Alice pays on 30-day terms.", scope=ALICE)
        hs = TwoBanks()
        cfg = ProjectionConfig(client=hs, bank_id=CP, await_commitment=False,
                               usage_guard=UsageGuard(Server(), bank_id=CP, budget_usd=1.0))
        counts = run_projection_stage(conn, "gmail_biz", cfg,
                                      lambda: datetime(2026, 12, 11, 12, tzinfo=UTC))
        assert counts["stats_unavailable"] == 1
        assert hs.docs(CP) == {}


class TestExecutorCorrections:
    @pytest.mark.parametrize("op", ["[]", "{}", "1", "null"])
    def test_an_unhashable_or_unknown_operation_is_a_protocol_refusal(self, op) -> None:
        from olo.executor.protocol import ProtocolError, parse
        with pytest.raises(ProtocolError, match="op must be one of"):
            parse(f'{{"op": {op}}}'.encode())

    def test_an_end_past_the_working_hours_by_seconds_is_refused(self) -> None:
        from tests.olo.test_m4_scheduling_rules import SENT, _ny, _rules
        rules = _rules()
        assert rules.refuses(_ny(7, 16), _ny(7, 17), SENT) == ""
        late = _ny(7, 17) + timedelta(seconds=45)
        assert "working hours" in rules.refuses(_ny(7, 16), late, SENT)
        assert "working hours" in rules.refuses(_ny(7, 16), _ny(7, 17) + timedelta(
            microseconds=1), SENT)

    def test_a_start_off_the_grid_by_microseconds_is_refused(self) -> None:
        from tests.olo.test_m4_scheduling_rules import SENT, _ny, _rules
        start = _ny(7, 9) + timedelta(microseconds=500)
        assert "grid" in _rules().refuses(start, start + timedelta(hours=1), SENT)


class TestConsolidationDiscovery:
    def test_a_running_consolidation_on_a_later_page_is_found(self) -> None:
        from olo.projection import _server_consolidation

        class Paged:
            ops = [{"id": f"op{i}", "task_type": "retain"} for i in range(130)] + [
                {"id": "cons", "task_type": "consolidation"}]

            def list_operations(self, limit=100, status=None, bank_id=None, offset=0,
                                task_type=None):
                mine = self.ops if status == "processing" else []
                return {"operations": mine[offset:offset + limit], "total": len(mine)}

        assert _server_consolidation(Paged(), CP) == "cons"


class TestOwnerCommandsOnAFreshDatabase:
    def test_a_fresh_database_can_name_a_counterparty_and_every_connection_closes(
            self, tmp_path, monkeypatch, capsys) -> None:
        import olo.paths
        from olo.hermes_plugin import cli_owner
        from olo.store import connect, migrate
        db = tmp_path / "olo.db"
        c = connect(db)
        migrate(c)                              # `hermes olo setup`: no contact tables yet
        c.close()
        monkeypatch.setattr(olo.paths, "db_path", lambda: db)
        opened: list[sqlite3.Connection] = []
        real = cli_owner._conn
        monkeypatch.setattr(cli_owner, "_conn", lambda: opened.append(real()) or opened[-1])
        ns = argparse.Namespace
        cli_owner._cmd_owner_bind(ns(identity="owner@biz.example"))
        with pytest.raises(SystemExit, match="olo: refused"):
            cli_owner._cmd_fact_state(ns(id="t", statement="Net 30.", contact="cid_nobody0001",
                                         reference=None))
        cli_owner._cmd_fact_state(ns(id="h", statement="Open nine to five.", contact=None,
                                     reference=None))
        assert len(opened) == 3
        for conn in opened:
            with pytest.raises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")
        capsys.readouterr()


class TestReconciliationReport:
    def test_a_document_whose_retirement_failed_is_reported_not_confirmed(self, conn) -> None:
        from olo.hindsight.client import HindsightAPIError
        from olo.hindsight_reconcile import reconcile_bank
        hs = TwoBanks()
        cfg = ProjectionConfig(client=hs, bank_id=CP, usage_guard=Guard(), await_commitment=False)
        owner_fact(conn, "note", "Alice prefers email.", scope=ALICE)
        run_projection_stage(conn, "gmail_biz", cfg, lambda: datetime(2026, 12, 11, 12, tzinfo=UTC))
        owner_fact(conn, "note", "Alice prefers email.", scope=ALICE, retract=True,
                   stated_at="2026-12-11T09:00:00+00:00")
        hs.delete_document = lambda d, bank_id=None: (_ for _ in ()).throw(
            HindsightAPIError("unavailable", status_code=503))
        run_projection_stage(conn, "gmail_biz", cfg, lambda: datetime(2026, 12, 11, 13, tzinfo=UTC))
        assert "fact:note" in hs.docs(CP)                   # the delete failed
        rep = reconcile_bank(conn, hs, CP, NOW, trigger="operator")
        assert rep.obsolete == ["fact:note"] and rep.status == "contaminated"
        assert rep.summary()["obsolete"] == 1


class TestLeaseFencing:
    def _taken(self, conn):
        """A projection lease its holder no longer has: it expired (a successor may take it)."""
        from olo.hindsight.lease import lease_key, projection_lease
        lease = projection_lease(conn, "operator:test").__enter__()
        conn.execute("UPDATE source_leases SET expires_at='2000-01-01T00:00:00.000000Z'"
                     " WHERE source=?", (lease_key(conn),))
        conn.commit()
        return lease

    def test_a_retry_whose_lease_was_taken_writes_nothing(self, conn) -> None:
        from olo.requeue import requeue_projection
        from olo.store import LeaseLost
        lease = self._taken(conn)
        before = conn.execute("SELECT COUNT(*) FROM hindsight_requeues").fetchone()[0]
        with pytest.raises(LeaseLost):
            requeue_projection(conn, CP, NOW, lease=lease)
        assert not conn.in_transaction
        assert conn.execute("SELECT COUNT(*) FROM hindsight_requeues").fetchone()[0] == before

    def test_setup_whose_lease_was_taken_binds_nothing(self, tmp_path) -> None:
        from olo.activation import bind_business
        from olo.store import LeaseLost, connect, migrate
        conn = connect(tmp_path / "fresh.db")
        migrate(conn)
        lease = self._taken(conn)
        with pytest.raises(LeaseLost):
            bind_business(conn, "biz", NOW, lease=lease)
        assert conn.execute("SELECT COUNT(*) FROM olo_bindings WHERE name='business_id'"
                            ).fetchone()[0] == 0
        conn.close()
