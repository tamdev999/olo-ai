"""`hermes olo hindsight status|reconcile|outcome` and `hermes olo retry --projection` cover both
of a business's banks, each through its own binding (X1 remediation NB1), against the offline
Hindsight double.  No network."""
from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime

import pytest

from olo.hermes_plugin import cli_hindsight
from olo.memory.outcomes import record_outcome
from olo.projection import ProjectionConfig, run_business_projection, run_projection_stage
from tests.olo.memory.test_business_bank_stage import TwoBanks
from tests.olo.memory.world import ALICE, NOW, SOURCE, build, owner_fact
from tests.olo.test_s5_pipeline import Guard

pytestmark = pytest.mark.not_integration
CP, BIZ = "olo-cp", "olo-biz"


def clock():
    return datetime(2026, 12, 11, 12, tzinfo=UTC)


@pytest.fixture
def world(tmp_path, monkeypatch):
    conn = build(tmp_path)
    owner_fact(conn, "hours", "We open at nine.")
    record_outcome(conn, "o1", contact_id=ALICE, action_type="message.reply",
                   facets={"message_role": "answer"}, proposal="p", decision="approved",
                   result="verified", source_handle="sig:gmail_biz:m-a1",
                   decided_at="2026-12-07T10:00:00+00:00", recorded_at=NOW)
    conn.execute("INSERT INTO olo_bindings VALUES ('business_id', 'biz', ?)", (NOW,))
    conn.commit()
    hs = TwoBanks()
    # Both banks through the scheduled entry point, which records the configuration the
    # business bank renders (none here) for the manual commands.
    run_business_projection(conn, SOURCE, ProjectionConfig(
        client=hs, bank_id=CP, usage_guard=Guard(), await_commitment=False,
        business=ProjectionConfig(client=hs, bank_id=BIZ, usage_guard=Guard(),
                                  role="business", await_commitment=False)),
        clock, owner="test")
    monkeypatch.setattr(cli_hindsight, "_conn", lambda: conn)
    monkeypatch.setattr("olo.hindsight.client.HindsightConfig.for_business",
                        staticmethod(lambda *a, **k: None))
    monkeypatch.setattr("olo.hindsight.client.HindsightClient", lambda cfg: hs)
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: tmp_path)
    yield conn, hs
    conn.close()


def test_reconcile_covers_both_banks_and_finds_business_orphans(world, capsys) -> None:
    conn, hs = world
    orphan = "bizoutcome:" + "b" * 32
    hs.retained[BIZ].append({"document_id": orphan, "content": "x", "tags": ["olo:business"]})
    cli_hindsight._cmd_reconcile(argparse.Namespace(bank="all", enforced_config=None))
    out = capsys.readouterr().out
    summaries = json.loads(out[:out.rindex("}") + 1])
    assert set(summaries) == {"counterparty", "business"}
    assert summaries["business"]["orphaned"] == 1 and summaries["counterparty"]["orphaned"] == 0
    assert [tuple(r) for r in conn.execute(
        "SELECT bank_id, document_id FROM hindsight_pending_retirements")] == [(BIZ, orphan)]
    banks = {r[0] for r in conn.execute("SELECT bank_id FROM hindsight_reconciliations")}
    assert banks == {CP, BIZ}
    cli_hindsight._cmd_reconcile(argparse.Namespace(bank="business", enforced_config=None))
    assert set(json.loads(capsys.readouterr().out.split("\nThe next")[0])) == {"business"}


def test_reconcile_refuses_the_business_bank_without_its_recorded_configuration(world,
                                                                               capsys) -> None:
    """F7: with no configuration recorded by the scheduled projection, or another one named,
    the business bank is refused (nothing classified obsolete); the counterparty bank is still
    reconciled."""
    conn, _ = world
    conn.execute("DELETE FROM projection_settings")
    conn.commit()
    with pytest.raises(SystemExit):
        cli_hindsight._cmd_reconcile(argparse.Namespace(bank="all", enforced_config=None))
    out = json.loads(capsys.readouterr().out)
    assert out["business"]["status"] == "refused" and out["counterparty"]["status"] != "refused"
    assert conn.execute("SELECT COUNT(*) FROM hindsight_reconciliations WHERE bank_id=?",
                        (BIZ,)).fetchone()[0] == 0


def test_a_manual_command_reports_busy_while_a_projection_holds_the_lease(world) -> None:
    from olo.hindsight.lease import projection_lease
    conn, _ = world
    with projection_lease(conn, "runner"):
        with pytest.raises(SystemExit, match="projection busy"):
            cli_hindsight._cmd_retry(argparse.Namespace(projection=True, bank="all"))
        with pytest.raises(SystemExit, match="projection busy"):
            cli_hindsight._cmd_reconcile(argparse.Namespace(bank="all", enforced_config=None))


def test_retry_covers_both_banks(world, capsys) -> None:
    cli_hindsight._cmd_retry(argparse.Namespace(projection=True, bank="all"))
    assert capsys.readouterr().out.splitlines() == [
        "counterparty bank: re-queued 0 document(s) out of retain attempts",
        "business bank: re-queued 0 document(s) out of retain attempts"]


def test_status_reports_each_bank_and_the_business_banks_holds(world, capsys,
                                                                monkeypatch) -> None:
    conn, _ = world
    owner_fact(conn, "vip", "Alice Archer gets priority booking.")
    run_projection_stage(conn, SOURCE, ProjectionConfig(
        client=world[1], bank_id=BIZ, usage_guard=Guard(), role="business",
        await_commitment=False), clock)
    monkeypatch.setattr(cli_hindsight, "_spec", lambda c: type("S", (), {"bank_id": CP})())
    monkeypatch.setattr("olo.hindsight_service.probe",
                        lambda spec: type("P", (), {"status": "healthy"})())
    monkeypatch.setattr("olo.hindsight_service.service_status", lambda c: {"state": "running"})
    cli_hindsight._cmd_status(argparse.Namespace(bank="all"))
    out = json.loads(capsys.readouterr().out)
    assert set(out["banks"]) == {"counterparty", "business"}
    assert out["banks"]["business"]["bank_id"] == BIZ
    assert [h["document_id"] for h in out["banks"]["business"]["held"]] == ["fact:vip"]
    assert "held" not in out["banks"]["counterparty"]


def test_an_unbound_role_is_named(world) -> None:
    conn, _ = world
    conn.execute("DELETE FROM olo_bindings WHERE name='hindsight_business_bank_id'")
    with pytest.raises(SystemExit, match="no bank bound for business"):
        cli_hindsight._cmd_retry(argparse.Namespace(projection=True, bank="business"))


def test_the_operator_resolves_a_business_outcome_identifier(world, capsys) -> None:
    conn, _ = world
    ref = conn.execute("SELECT business_ref FROM outcome_records").fetchone()[0]
    cli_hindsight._cmd_outcome(argparse.Namespace(document_id=f"bizoutcome:{ref}"))
    assert json.loads(capsys.readouterr().out) == {
        "outcome_id": "o1", "counterparty": ALICE, "source": "sig:gmail_biz:m-a1",
        "decided_at": "2026-12-07T10:00:00+00:00"}
    with pytest.raises(SystemExit, match="no outcome record"):
        cli_hindsight._cmd_outcome(argparse.Namespace(document_id="0" * 32))


def test_status_works_before_any_bank_is_bound(world, capsys, monkeypatch) -> None:
    """Status is informational: a business with no bank bound yet still gets its supervisor
    state (regression found by tests/olo/test_trusted_runtime.py)."""
    conn, _ = world
    conn.execute("DELETE FROM olo_bindings WHERE name LIKE 'hindsight_%'")
    monkeypatch.setattr(cli_hindsight, "_spec", lambda c: type("S", (), {"bank_id": CP})())
    monkeypatch.setattr("olo.hindsight_service.probe",
                        lambda spec: type("P", (), {"status": "down"})())
    monkeypatch.setattr("olo.hindsight_service.service_status", lambda c: {"state": "stopped"})
    cli_hindsight._cmd_status(argparse.Namespace(bank="all"))
    out = json.loads(capsys.readouterr().out)
    assert (out["probe"], out["banks"]) == ("down", {})
