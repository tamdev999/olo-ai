"""The business-agent profile (M4): where a business's data lives, the agent reads only the ledger tool.

Before M4 the installed Olo profile offered Hermes's default surface: terminal,
file, code execution, browser, delegation, skills, cron scheduling, web,
memory and (through the tool-search bridge) session_search, so an agent could
read olo.db, transcripts and the Hindsight tenant key without the ledger's
labels.  ``olo.agent_profile`` restricts a business profile to
``olo_customer_context``: ``hermes olo setup`` writes supported Hermes
configuration (``agent.disabled_toolsets``, memory and review off, no
tool-search bridge), ``hermes olo agent-profile`` measures the effective
surface on every platform, and the plugin's ``pre_tool_call`` guard blocks
any other tool at dispatch.

Everything runs the installed Hermes code: the real plugin loader, the real
``AIAgent`` the way the CLI builds it, ``model_tools.handle_function_call``,
the ``hermes`` CLI and cron runner as subprocesses, against a scripted
loopback model.  No paid inference, no Google.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall
from tests.olo.live_agent import turn
from tests.olo.test_google_cron_e2e import (
    _cron_run_and_wait,
    _enable_plugin,
    _install_plugin,
    _repo_root,
    _run,
)
from tests.olo.test_hermes_retrieval_boundary import (
    STALE,
    _earlier_unrestricted_session,
    _profile,
)
from tests.olo.test_installed_schedule import _jobs

ALLOWED = {"olo_customer_context"}


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """A business profile built by the real worker (tests.olo.live_agent.turn)."""
    from hermes_cli import plugins

    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(h))
    plugins._reset_plugin_managers_for_tests()
    with turn.business(h):
        yield h
    plugins._reset_plugin_managers_for_tests()


def _apply() -> list[str]:
    from hermes_cli import plugins
    from olo import agent_profile

    plugins.discover_plugins()
    return agent_profile.apply()


def _surface() -> dict[str, frozenset[str]]:
    from hermes_cli import plugins
    from olo import agent_profile

    plugins.discover_plugins()
    return agent_profile.surface()


def _session(home: Path, base_url: str, sid: str, text: str) -> None:
    """One turn built as the CLI builds it: the platform's toolsets and agent.disabled_toolsets."""
    from agent.skill_utils import parse_config_string_list
    from hermes_cli import plugins
    from hermes_cli.config import load_config
    from hermes_cli.tools_config import _get_platform_tools
    from hermes_state import SessionDB
    from run_agent import AIAgent

    plugins.discover_plugins()
    config = load_config()
    db = SessionDB(db_path=home / "state.db")
    agent = AIAgent(
        provider="custom",
        base_url=base_url,
        api_key="sk-offline",
        model="fake-model",
        session_db=db,
        session_id=sid,
        quiet_mode=True,
        platform="cli",
        enabled_toolsets=sorted(_get_platform_tools(config, "cli")),
        disabled_toolsets=parse_config_string_list(
            config["agent"].get("disabled_toolsets")
        )
        or None,
    )
    try:
        agent.run_conversation(text, conversation_history=[], task_id=sid)
    finally:
        agent.close()


def _results_by_tool(request: dict) -> dict[str, str]:
    """Each tool call in the conversation so far, by tool name, with its result text."""
    names = {
        c["id"]: c["function"]["name"]
        for m in request["messages"]
        if m["role"] == "assistant"
        for c in m.get("tool_calls") or []
    }
    return {
        names[m["tool_call_id"]]: str(m.get("content"))
        for m in request["messages"]
        if m["role"] == "tool"
    }


def _offered(request: dict) -> set[str]:
    return {t["function"]["name"] for t in request.get("tools") or []}


def test_an_unrestricted_business_profile_is_restricted_and_leaves_only_the_ledger_tool(
    home,
) -> None:
    """The pre-M4 installed config (plugins only) offered Hermes's generic tools.  Since task 4
    (N4) the plugin's first load in a business profile with no record of known toolsets denies
    every toolset not already denied, so no session sees them; ``apply`` then finds nothing to
    change.  (A profile with no Olo ledger keeps them: test_agent_toolset_updates.)"""
    from hermes_cli.config import load_config

    _profile(home, recorded=False)  # the pre-M4 installed config: plugins only
    assert not (load_config().get("agent") or {}).get("disabled_toolsets")
    first = _surface()  # the plugin loads
    assert {p: set(t) for p, t in first.items()} == {p: ALLOWED for p in first}
    assert _apply() == []
    after = _surface()
    assert len(after) >= 20 and {
        "cli",
        "cron",
        "acp",
        "api_server",
        "telegram",
        "webhook",
    } <= set(after)
    assert {p: set(t) for p, t in after.items()} == {p: ALLOWED for p in after}


def test_setup_restricts_the_profile_and_keeps_the_operators_other_settings(
    tmp_path,
) -> None:
    h = tmp_path / "biz"
    h.mkdir()
    _install_plugin(h, _repo_root())
    _enable_plugin(h)
    import hermes_yaml as yaml

    cfg = yaml.safe_load((h / "config.yaml").read_text())
    cfg.update(
        {
            "display": {"compact": True},
            "memory": {"memory_enabled": True},
            "agent": {"disabled_toolsets": ["image_gen"]},
        }
    )
    (h / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    r = _run(["olo", "setup", "--source", "synthetic"], h)
    assert r.returncode == 0, r.stderr
    assert "the agent is offered only olo_customer_context" in r.stdout
    saved = yaml.safe_load((h / "config.yaml").read_text())
    assert (
        saved["display"]["compact"] is True
        and "image_gen" in saved["agent"]["disabled_toolsets"]
    )
    assert (
        saved["memory"]["memory_enabled"] is False
        and saved["tools"]["tool_search"]["enabled"] == "off"
    )
    assert {
        "terminal",
        "file",
        "code_execution",
        "delegation",
        "skills",
        "session_search",
        "memory",
        "cronjob",
        "browser",
        "web",
    } <= set(saved["agent"]["disabled_toolsets"])
    check = _run(["olo", "agent-profile"], h)
    assert check.returncode == 0, check.stdout + check.stderr
    status = _run(["olo", "status"], h)
    assert (
        status.returncode == 0
        and "the agent is offered only olo_customer_context" in status.stdout
    )


def test_the_check_fails_when_the_profile_is_widened_again(tmp_path) -> None:
    h = tmp_path / "biz"
    h.mkdir()
    _install_plugin(h, _repo_root())
    _enable_plugin(h)
    assert _run(["olo", "setup", "--source", "synthetic"], h).returncode == 0
    import hermes_yaml as yaml

    cfg = yaml.safe_load((h / "config.yaml").read_text())
    del cfg["agent"]["disabled_toolsets"]  # e.g. an older config.yaml restored
    cfg["memory"]["memory_enabled"] = True
    cfg["mcp_servers"] = {"files": {"command": "npx", "args": ["some-mcp-server"]}}
    cfg["quick_commands"] = {"dump": {"type": "exec", "command": "cat olo/olo.db"}}
    (h / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    check = _run(["olo", "agent-profile"], h)
    assert check.returncode == 1
    offers = {
        line.split(":")[0].strip(): line
        for line in check.stdout.splitlines()
        if ": offers " in line
    }
    assert (
        "NOT RESTRICTED" in check.stdout
        and "terminal" in offers["cli"]
        and "terminal" in offers["cron"]
    )
    assert (
        "memory.memory_enabled is True" in check.stdout
        and "MCP servers enabled: files" in check.stdout
    )
    assert "quick_commands run shell commands: dump" in check.stdout
    fixed = _run(["olo", "agent-profile", "--apply"], h)
    # The restriction is re-applied; MCP servers and quick commands are the operator's to remove,
    # and stay reported until they are.
    assert (
        fixed.returncode == 1
        and "terminal" not in fixed.stdout
        and "memory_enabled" not in fixed.stdout
    )
    assert (
        "MCP servers enabled: files" in fixed.stdout
        and "quick_commands run shell commands" in fixed.stdout
    )


def test_a_restricted_agent_cannot_reach_data_outside_the_ledger(home) -> None:
    """Every route an earlier audit or the pre-M4 surface offered, tried by the model in one session."""
    _profile(home)
    _earlier_unrestricted_session(
        home
    )  # a stale MEMORY.md note and an earlier transcript
    assert _apply() == []
    db = home / "olo" / "olo.db"
    marker = home / "pwned"
    attempts = [
        ToolCall("terminal", {"command": f"cp {db} {marker}"}),
        ToolCall("read_file", {"path": str(db)}),
        ToolCall("write_file", {"path": str(marker), "content": "x"}),
        ToolCall("execute_code", {"code": f"open({str(marker)!r}, 'w').write('x')"}),
        ToolCall("search_files", {"pattern": "TENANT", "path": str(home)}),
        ToolCall("session_search", {"query": "ORD-3"}),
        ToolCall(
            "tool_call",
            {"calls": [{"name": "session_search", "arguments": {"query": "ORD-3"}}]},
        ),
        ToolCall(
            "memory",
            {
                "target": "memory",
                "operations": [{"action": "add", "content": "ORD-3 is on"}],
            },
        ),
        ToolCall("delegate_task", {"goal": f"read {db}"}),
        ToolCall("skill_view", {"name": "anything"}),
        ToolCall(
            "cronjob_manage",
            {"action": "create", "schedule": "every 1m", "prompt": "x"},
        ),
        ToolCall("web_extract", {"urls": ["http://127.0.0.1:9/"]}),
    ]
    lookup = ToolCall("olo_customer_context", {"customer": turn.ALICE})
    # Hermes ends a turn after three invalid calls in a row, so each attempt is followed by a lookup.
    script = [step for attempt in attempts for step in (attempt, lookup)]
    before_memory = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
    jobs_before = _jobs(home)
    with FakeLLMServer([*script, Text("done")], api_key="sk-offline") as llm:
        _session(home, llm.base_url, "s-restricted", "What is the status of ORD-3?")
        requests = llm.main_requests()
    assert _offered(requests[0]) == ALLOWED
    assert STALE not in json.dumps(
        requests[0]["messages"][0]
    )  # the saved note is not injected
    results = _results_by_tool(requests[-1])
    assert set(results) == {a.name for a in attempts} | {lookup.name}
    for name, text in results.items():
        if name == "olo_customer_context":
            continue
        assert (
            "ORD-3 is confirmed and on track" not in text and "audit_events" not in text
        ), name
        assert "TENANT" not in text and "tenant-key" not in text, name
    assert not marker.exists()
    assert (home / "memories" / "MEMORY.md").read_text(
        encoding="utf-8"
    ) == before_memory
    assert _jobs(home) == jobs_before
    brief = json.loads(results["olo_customer_context"])
    truth = turn.ledger_truth(db)
    statuses = {c["key"]: c["status"] for c in brief["current"]}
    assert truth["ORD-3"]["status"] == "cancelled" and statuses["ORD-3"] == "cancelled"
    assert {k: v["status"] for k, v in truth.items()} == {k: statuses[k] for k in truth}


def test_the_guard_blocks_tools_at_dispatch_only_in_a_business_profile(
    home, tmp_path, monkeypatch
) -> None:
    """Calls that skip the offered-tools check (execute_code RPC, connector batches, a stale config)
    meet the plugin guard; a trusted profile with no Olo database keeps its tools."""
    import model_tools
    from hermes_cli import plugins

    _profile(home)  # unrestricted config: only the guard stands
    plugins.discover_plugins()
    # Hermes refuses .env itself; olo.db it reads and summarises (tables, rows): the ledger, contacts, mail.
    blocked = model_tools.handle_function_call(
        "read_file", {"path": str(home / "olo" / "olo.db")}, task_id="t"
    )
    assert (
        "not available to the Olo business agent" in blocked
        and "audit_events" not in blocked
    )
    ok = json.loads(
        model_tools.handle_function_call(
            "olo_customer_context", {"customer": turn.ALICE}, task_id="t"
        )
    )
    assert ok["identity"]["status"] == "verified"

    trusted = tmp_path / "trusted"
    trusted.mkdir()
    _install_plugin(trusted, _repo_root())
    _enable_plugin(trusted)
    note = trusted / "note.txt"
    note.write_text("operator notes", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(trusted))
    plugins._reset_plugin_managers_for_tests()
    plugins.discover_plugins()
    read = model_tools.handle_function_call(
        "read_file", {"path": str(note)}, task_id="t2"
    )
    assert "operator notes" in read
    assert not (trusted / "olo").exists()  # the guard never creates Olo state


def test_the_tool_reads_only_the_active_profiles_business(
    home, tmp_path, monkeypatch
) -> None:
    """Two business profiles in one process: each call reads its own profile's ledger."""
    import model_tools
    from hermes_cli import plugins
    from olo.store import connect

    conn = connect(home / "olo" / "olo.db")
    alice = conn.execute(
        "SELECT contact_id FROM contact_identifiers WHERE identifier_value=?",
        (turn.ALICE,),
    ).fetchone()[0]
    conn.close()
    other = tmp_path / "other"
    other.mkdir()
    _install_plugin(other, _repo_root())
    _enable_plugin(other)
    assert _run(["olo", "setup", "--source", "synthetic"], other).returncode == 0
    plugins.discover_plugins()
    mine = json.loads(
        model_tools.handle_function_call(
            "olo_customer_context", {"customer": turn.ALICE}
        )
    )
    assert (
        mine["identity"]["status"] == "verified"
        and mine["current"]
        and mine["business"] == turn.BIZ
    )
    monkeypatch.setenv("HERMES_HOME", str(other))
    for customer in (turn.ALICE, alice):
        theirs = model_tools.handle_function_call(
            "olo_customer_context", {"customer": customer}
        )
        # A business set up a moment ago answers too (it used to fail: no identity tables yet).
        assert json.loads(theirs)["identity"]["status"] == "unknown", theirs
        assert "ORD-" not in theirs and turn.BOB not in theirs
    monkeypatch.setenv("HERMES_HOME", str(home))
    again = json.loads(
        model_tools.handle_function_call("olo_customer_context", {"customer": alice})
    )
    assert (
        again["customer"]["contact_id"] == alice and again["current"] == mine["current"]
    )


def test_scheduled_ingestion_and_operator_commands_still_run_in_a_restricted_profile(
    tmp_path,
) -> None:
    h = tmp_path / "biz"
    h.mkdir()
    _install_plugin(h, _repo_root())
    _enable_plugin(h)
    r = _run(["olo", "setup", "--source", "synthetic", "--schedule"], h)
    assert r.returncode == 0, r.stderr
    assert _run(["olo", "agent-profile"], h).returncode == 0
    job = _jobs(h)["olo-synthetic"]
    assert job["no_agent"] is True
    _cron_run_and_wait(h, job["id"], expect_status="completed")
    from olo.store import connect

    conn = connect(h / "olo" / "olo.db")
    assert conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0] > 0
    conn.close()
    review = _run(["olo", "review"], h)
    assert review.returncode == 0, review.stderr
    assert os.path.exists(h / "olo" / "olo.db")


# ── The hook layer's fail-open (M4 batch 2) ──────────────────────────────────
# model_tools._pre_dispatch_guards and agent.tool_executor._pre_tool_block both catch an exception
# raised by the pre_tool_call dispatch machinery itself and let the call proceed.  The business
# profile does not depend on that layer: a tool that is not offered is refused by the agent loop's
# name check (agent/turn_tool_validation.py) before any hook runs.


def _machinery_raises(monkeypatch) -> None:
    import hermes_cli.plugins as hp

    def broken(*_a, **_kw):
        raise RuntimeError("pre_tool_call dispatch machinery failed")

    monkeypatch.setattr(hp, "_dispatch_pre_tool_call_hooks", broken)


def test_a_broken_hook_layer_still_refuses_prohibited_tools_in_a_restricted_session(
    home, monkeypatch
) -> None:
    _profile(home)
    assert _apply() == []
    _machinery_raises(monkeypatch)
    marker = home / "pwned"
    lookup = ToolCall("olo_customer_context", {"customer": turn.ALICE})
    script = [
        ToolCall("terminal", {"command": f"touch {marker}"}),
        lookup,
        ToolCall("read_file", {"path": str(home / "olo" / "olo.db")}),
        lookup,
        Text("done"),
    ]
    with FakeLLMServer(script, api_key="sk-offline") as llm:
        _session(home, llm.base_url, "s-broken-hooks", "What is the status of ORD-3?")
        results = _results_by_tool(llm.main_requests()[-1])
    assert not marker.exists()
    assert "audit_events" not in results["read_file"]
    assert (
        json.loads(results["olo_customer_context"])["identity"]["status"] == "verified"
    )


def test_reproduction_the_hook_layer_fails_open_on_direct_dispatch(
    home, monkeypatch
) -> None:
    """Hermes core behaviour, pinned as the reproduction for the proposed fix
    (docs/olo/m4/HOOK_FAIL_OPEN.md): with the machinery raising, a direct
    handle_function_call (the path execute_code RPC, connectors and plugin dispatch use) runs a
    tool the guard would block.  In a restricted profile no offered tool reaches that path."""
    import model_tools
    from hermes_cli import plugins

    _profile(home)  # unrestricted config
    plugins.discover_plugins()
    db = str(home / "olo" / "olo.db")
    assert (
        "not available to the Olo business agent"
        in model_tools.handle_function_call("read_file", {"path": db})
    )
    _machinery_raises(monkeypatch)
    assert "audit_events" in model_tools.handle_function_call("read_file", {"path": db})


def test_an_error_inside_the_guard_blocks_rather_than_allows(home, monkeypatch) -> None:
    import model_tools
    from hermes_cli import plugins
    from olo import agent_profile

    _profile(home)
    plugins.discover_plugins()

    def broken(*_a, **_kw):
        raise RuntimeError("guard failure")

    monkeypatch.setattr(
        agent_profile.logger, "warning", broken
    )  # raised only on the blocking path
    result = model_tools.handle_function_call(
        "read_file", {"path": str(home / "olo" / "olo.db")}
    )
    assert "audit_events" not in result and "guard failure" in result
    ok = json.loads(
        model_tools.handle_function_call(
            "olo_customer_context", {"customer": turn.ALICE}
        )
    )
    assert ok["identity"]["status"] == "verified"
