"""`hermes olo owner|fact|profile` (olo/hermes_plugin/cli_owner.py): the owner's entry route to
the business vault in X1, as thin wrappers over olo.memory.vault.

Behaviour of the commands themselves, then Fable's acceptance through the existing projection
stage and Hindsight double: the profile and an unscoped fact reach the business bank (a fact
naming the business is not held), a scoped fact is its counterparty's only, a correction is a
new version with the earlier kept, and a retraction leaves the bank and owes a model refresh.
No network, no model."""
from __future__ import annotations

import argparse
import json

import pytest

from olo.hermes_plugin import cli_owner
from olo.memory.timeline import timeline
from olo.memory.vault import current_profile, fact_history, owner_identity
from olo.projection import ProjectionConfig, run_projection_stage
from tests.olo.memory.test_business_bank_stage import TwoBanks, clock
from tests.olo.memory.test_vault import executor_config
from tests.olo.memory.world import ALICE, BOB, NOW, OWNER, SOURCE, build
from tests.olo.test_s5_pipeline import Guard

pytestmark = pytest.mark.not_integration

CP, BIZ = "olo-cp", "olo-biz"
SECOND = "second.owner@biz.example"


@pytest.fixture
def world(tmp_path, monkeypatch, capsys):
    """olo.db with no owner bound yet; each command opens (and closes) its own connection to it,
    and the clock moves a minute per write."""
    from olo.store import connect
    conn = build(tmp_path)
    conn.execute("DELETE FROM owner_identities")
    conn.commit()
    monkeypatch.setattr(cli_owner, "_conn", lambda: connect(tmp_path / "olo.db"))
    ticks = iter(f"2026-12-11T12:{m:02d}:00.000000Z" for m in range(60))
    monkeypatch.setattr(cli_owner, "_now", lambda: next(ticks))

    def boom(*a, **k):
        raise AssertionError("an owner command called Hindsight")
    monkeypatch.setattr("olo.hindsight.client.HindsightClient.__init__", boom)
    yield conn, capsys
    conn.close()


def run(capsys, func, **kw):
    """Run one command; return what it printed (JSON)."""
    capsys.readouterr()
    func(argparse.Namespace(**{"reference": None, "contact": None, **kw}))
    return json.loads(capsys.readouterr().out)


def bind(capsys, identity=OWNER):
    return run(capsys, cli_owner._cmd_owner_bind, identity=identity)


def state(capsys, fact_id, statement, **kw):
    return run(capsys, cli_owner._cmd_fact_state, id=fact_id, statement=statement, **kw)


def correct(capsys, fact_id, statement, **kw):
    return run(capsys, cli_owner._cmd_fact_correct, id=fact_id, statement=statement, **kw)


def retract(capsys, fact_id):
    return run(capsys, cli_owner._cmd_fact_retract, id=fact_id)


def profile(capsys, name="Northwind Repairs", zone="America/Chicago"):
    return run(capsys, cli_owner._cmd_profile_set, name=name, time_zone=zone)


# ── the commands ──────────────────────────────────────────────────────────────

def test_the_commands_are_reachable_from_hermes_olo() -> None:
    parser = argparse.ArgumentParser()
    cli_owner.register(parser.add_subparsers(dest="olo_cmd"))
    args = parser.parse_args(["fact", "state", "--id", "hours", "--statement", "Open at 9.",
                              "--contact", ALICE])
    assert args.func is cli_owner._cmd_fact_state and args.contact == ALICE
    assert parser.parse_args(["owner", "bind", "--identity", OWNER]).func is \
        cli_owner._cmd_owner_bind
    assert parser.parse_args(["profile", "set", "--name", "N", "--time-zone", "UTC"]).func is \
        cli_owner._cmd_profile_set
    for words in (["owner", "retire"], ["owner", "show"], ["fact", "list"], ["profile", "show"],
                  ["fact", "history", "--id", "x"], ["fact", "retract", "--id", "x"],
                  ["fact", "correct", "--id", "x", "--statement", "y"]):
        assert callable(parser.parse_args(words).func)


def test_every_write_is_refused_with_no_owner_bound_and_after_retirement(world) -> None:
    conn, capsys = world
    writes = (lambda: state(capsys, "hours", "We open at nine."),
              lambda: profile(capsys),
              lambda: run(capsys, cli_owner._cmd_owner_retire))
    for write in writes:
        with pytest.raises(SystemExit, match="no owner identity is bound"):
            write()
    assert run(capsys, cli_owner._cmd_owner_show) == {"owner": None}
    bind(capsys)
    state(capsys, "hours", "We open at nine.")
    run(capsys, cli_owner._cmd_owner_retire)
    assert owner_identity(conn) is None
    for write in (lambda: correct(capsys, "hours", "We open at ten."),
                  lambda: retract(capsys, "hours"), lambda: profile(capsys)):
        with pytest.raises(SystemExit, match="no owner identity is bound"):
            write()
    assert len(fact_history(conn, "hours")) == 1 and current_profile(conn) is None


def test_binding_records_the_command_line_and_one_owner_at_a_time(world) -> None:
    conn, capsys = world
    assert bind(capsys) == {"owner": OWNER}
    assert bind(capsys) == {"owner": OWNER}                       # the same binding again
    with pytest.raises(SystemExit, match="refused: an owner identity is already bound"):
        bind(capsys, SECOND)
    assert [tuple(r) for r in conn.execute("SELECT identity, verified_via FROM owner_identities")
            ] == [(OWNER, "operator command line")]


def test_only_the_active_owner_authors_and_approves(world) -> None:
    """Every version records the owner bound when it was written, as author and approver;
    nothing is taken from an argument."""
    conn, capsys = world
    bind(capsys)
    first = state(capsys, "hours", "We open at nine.")
    run(capsys, cli_owner._cmd_owner_retire)
    bind(capsys, SECOND)
    second = correct(capsys, "hours", "We open at ten.")
    assert (first["author"], first["approver"]) == (OWNER, OWNER)
    assert (second["author"], second["approver"]) == (SECOND, SECOND)
    assert [(v.approver, v.approval) for v in fact_history(conn, "hours")] == [
        (OWNER, "operator command line"), (SECOND, "operator command line")]
    assert first["stated_at"] == first["recorded_at"] == "2026-12-11T12:01:00.000000Z"


def test_state_correct_retract_list_and_history(world) -> None:
    _, capsys = world
    bind(capsys)
    v1 = state(capsys, "hours", "  We open at nine.  ")
    assert v1["statement"] == "  We open at nine.  " and v1["source_handle"].startswith(
        "owner:command line ")
    with pytest.raises(SystemExit, match="already stated"):
        state(capsys, "hours", "We open at ten.")
    v2 = correct(capsys, "hours", "We open at ten.")
    v3 = retract(capsys, "hours")
    assert [v1["version"], v2["version"], v3["version"]] == [1, 2, 3]
    assert (v3["status"], v3["statement"]) == ("retracted", "We open at ten.")
    history = run(capsys, cli_owner._cmd_fact_history, id="hours")
    assert [(h["version"], h["status"], h["statement"]) for h in history] == [
        (1, "stated", "  We open at nine.  "), (2, "stated", "We open at ten."),
        (3, "retracted", "We open at ten.")]
    assert [f["version"] for f in run(capsys, cli_owner._cmd_fact_list)] == [3]
    for missing in (lambda: correct(capsys, "nope", "x"), lambda: retract(capsys, "nope")):
        with pytest.raises(SystemExit, match="no fact 'nope' is stated"):
            missing()


def test_a_scoped_fact_keeps_its_scope_through_correction_and_retraction(world) -> None:
    _, capsys = world
    bind(capsys)
    assert state(capsys, "alice-terms", "Pays on 60-day terms.",
                 contact=ALICE)["scope_contact_id"] == ALICE
    assert correct(capsys, "alice-terms", "Pays on 30-day terms.")["scope_contact_id"] == ALICE
    assert retract(capsys, "alice-terms")["scope_contact_id"] == ALICE


def test_the_vaults_refusals_are_reported_as_they_are(world) -> None:
    conn, capsys = world
    bind(capsys)
    for call, message in (
            (lambda: state(capsys, "no spaces!", "x"), "refused: a fact id is"),
            (lambda: state(capsys, "x", "x", contact="cid_nobody"),
             "refused: a fact's scope is a counterparty in the rolodex"),
            (lambda: profile(capsys, zone="Mars/Olympus"),
             "refused: 'Mars/Olympus' is not an IANA time zone"),
            (lambda: bind(capsys, "not-an-email"), None)):
        with pytest.raises(SystemExit, match=message or "refused"):
            call()
    assert conn.execute("SELECT COUNT(*) FROM owner_fact_versions").fetchone()[0] == 0


def test_the_profile_is_set_versioned_and_shown(world) -> None:
    _, capsys = world
    bind(capsys)
    assert run(capsys, cli_owner._cmd_profile_show) is None
    profile(capsys)
    shown = profile(capsys, zone="America/New_York")
    assert (shown["version"], shown["name"], shown["time_zone"], shown["approver"]) == (
        2, "Northwind Repairs", "America/New_York", OWNER)
    assert run(capsys, cli_owner._cmd_profile_show) == shown


# ── acceptance through the projection ────────────────────────────────────────

def _business(hs, tmp_path) -> ProjectionConfig:
    return ProjectionConfig(client=hs, bank_id=BIZ, usage_guard=Guard(), role="business",
                            enforced_config=executor_config(tmp_path), await_commitment=False)


def _counterparty(hs) -> ProjectionConfig:
    return ProjectionConfig(client=hs, bank_id=CP, usage_guard=Guard(), await_commitment=False)


def _held(conn) -> list[str]:
    return [r[0] for r in conn.execute("SELECT document_id FROM business_bank_holds")]


def test_profile_and_a_fact_naming_the_business_reach_the_business_bank(world, tmp_path) -> None:
    """Bind, set the profile and state an unscoped fact: one projection run carries both to the
    business bank.  The business's name is also an organisation in the rolodex (its staff are
    contacts), so a fact naming it is held until the profile states it as the business's."""
    conn, capsys = world
    conn.execute("INSERT INTO organizations (id, name, source, created_at, updated_at)"
                 " VALUES ('org_nw', 'Northwind Repairs', 'test', ?, ?)", (NOW, NOW))
    conn.execute("INSERT INTO contacts (id, organization_id, display_name, source, created_at,"
                 " updated_at) VALUES ('cid_staff1', 'org_nw', 'Sam Staff', 'test', ?, ?)",
                 (NOW, NOW))
    conn.commit()
    bind(capsys)
    state(capsys, "hours", "Northwind Repairs opens at nine on weekdays.")
    hs = TwoBanks()
    run_projection_stage(conn, SOURCE, _business(hs, tmp_path), clock)
    assert _held(conn) == ["fact:hours"] and "fact:hours" not in hs.docs(BIZ)
    profile(capsys)
    run_projection_stage(conn, SOURCE, _business(hs, tmp_path), clock)
    held = hs.docs(BIZ)
    assert _held(conn) == [] and {"profile:business", "fact:hours"} <= set(held)
    assert "Northwind Repairs opens at nine on weekdays." in held["fact:hours"]["content"]
    assert "America/Chicago" in held["profile:business"]["content"]


def test_a_scoped_fact_is_its_counterpartys_only(world, tmp_path) -> None:
    conn, capsys = world
    bind(capsys)
    state(capsys, "alice-terms", "Pays on 60-day terms.", contact=ALICE)
    hs = TwoBanks()
    run_projection_stage(conn, SOURCE, _business(hs, tmp_path), clock)
    run_projection_stage(conn, SOURCE, _counterparty(hs), clock)
    assert "fact:alice-terms" not in hs.docs(BIZ)
    assert hs.docs(CP)["fact:alice-terms"]["tags"] == [f"ent:{ALICE}", "kind:owner_fact"]
    assert "fact:alice-terms:v1" in [e.handle for e in timeline(conn, ALICE)]
    assert not any(e.handle.startswith("fact:") for e in timeline(conn, BOB))


def test_a_correction_and_a_retraction_reach_the_bank(world, tmp_path) -> None:
    """A correction is one new version, the earlier kept in history, and replaces the bank's
    document; a retraction leaves the bank on the next run and owes a model refresh."""
    conn, capsys = world
    bind(capsys)
    state(capsys, "hours", "We open at nine.")
    hs = TwoBanks()
    cfg = _business(hs, tmp_path)
    run_projection_stage(conn, SOURCE, cfg, clock)
    correct(capsys, "hours", "We open at ten.")
    assert [v.statement for v in fact_history(conn, "hours")] == ["We open at nine.",
                                                                  "We open at ten."]
    run_projection_stage(conn, SOURCE, cfg, clock)
    assert "We open at ten." in hs.docs(BIZ)["fact:hours"]["content"]
    retract(capsys, "hours")
    counts = run_projection_stage(conn, SOURCE, cfg, clock)
    assert (BIZ, "fact:hours") in hs.deleted and "fact:hours" not in hs.docs(BIZ)
    assert counts["mental_models_refresh"] == "owed"
    assert conn.execute("SELECT reason FROM hindsight_refresh_due WHERE bank_id=?",
                        (BIZ,)).fetchone()[0] == "retired fact:hours"
