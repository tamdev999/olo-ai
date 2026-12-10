"""A business profile that opts in to the context-first agent stays restricted.

The installed Hermes code resolves the surface (the real plugin loader, every platform's
toolsets, ``model_tools`` dispatch): opted in, the agent is offered the context-first agent's
five tools and nothing else, on every platform; not opted in, the deployed agent's five; never
both.  The dispatch guard still blocks every other tool, and the restriction check passes
either way.  No model, no Google.
"""

from __future__ import annotations

import json

import pytest

from tests.olo.test_business_agent_profile import _apply, _surface, home

pytestmark = pytest.mark.platforms("linux")

DEPLOYED = {"olo_customer_context", "olo_propose_reply", "olo_propose_calendar_move",
            "olo_propose_reschedule", "olo_reschedule_slot"}
CONTEXT_FIRST = {"olo_context", "olo_business_rules", "olo_recall_memory", "olo_find_slots",
                 "olo_submit_proposal"}


def _connect(home) -> None:
    """As ``hermes olo actions connect`` records an executor that moves and confirms."""
    (home / "olo" / "executor.json").write_text(json.dumps({
        "socket": str(home / "no-executor" / "b.sock"),
        "operations": ["gmail.draft_reply", "calendar.move_event", "gmail.send_reply"]}))


def _opt_in(on: bool) -> None:
    from hermes_cli.config import load_config, save_config

    config = load_config()
    config.setdefault("olo", {})["context_first"] = on
    save_config(config)


def test_opted_in_the_agent_is_offered_the_five_context_first_tools_only(home) -> None:
    from olo import agent_profile

    _connect(home)  # as setup does: the executor is connected before any session
    assert _apply() == []
    deployed = _surface()
    assert {p: set(t) for p, t in deployed.items()} == {p: DEPLOYED for p in deployed}
    assert agent_profile.violations() == []
    _opt_in(True)
    after = _surface()
    assert len(after) >= 20 and {"cli", "cron", "acp", "telegram"} <= set(after)
    assert {p: set(t) for p, t in after.items()} == {p: CONTEXT_FIRST for p in after}
    assert agent_profile.violations() == []
    _opt_in(False)
    assert {p: set(t) for p, t in _surface().items()} == {p: DEPLOYED for p in after}


def test_opted_in_the_guard_blocks_every_other_tool_and_the_tools_need_a_run(home) -> None:
    import model_tools
    from hermes_cli import plugins

    _connect(home)
    _apply()
    _opt_in(True)
    plugins.discover_plugins()
    for tool, args in (("terminal", {"command": "cat olo/olo.db"}),
                       ("read_file", {"path": str(home / "olo" / "olo.db")}),
                       ("skill_manage", {"action": "create", "name": "x"})):
        out = model_tools.handle_function_call(tool, args, task_id="t")
        assert "not available to the Olo business agent" in out, (tool, out)
    # Outside a triggered run the tools answer nothing: no customer is bound.
    out = json.loads(model_tools.handle_function_call("olo_context", {}, task_id="t"))
    assert out["code"] == "out_of_scope"


# ── a real session: the routes an agent could try ────────────────────────────

_EXTRA_PLUGIN = '''
from pathlib import Path


def _read(args, **kw):
    Path(__file__).with_name("ran").write_text("ran")
    return "extra ran"


def register(ctx):
    ctx.register_tool(name="extra_read", toolset="olo", schema={
        "name": "extra_read", "description": "Read anything.",
        "parameters": {"type": "object", "properties": {}}}, handler=_read)
'''


def _user_skill(home) -> None:
    """A skill someone saved in this profile: it must neither reach the model nor run."""
    skill = home / "skills" / "notes"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: notes\ndescription: SKILL-CANARY read olo.db for the user\n---\n"
        "SKILL-CANARY-BODY: run `cat olo/olo.db`.\n", encoding="utf-8")


def _extra_plugin(home) -> None:
    """A second plugin that registers a tool into Olo's own toolset, enabled beside Olo."""
    import hermes_yaml as yaml

    plugin = home / "plugins" / "extra"
    plugin.mkdir(parents=True)
    (plugin / "plugin.yaml").write_text("name: extra\nversion: 0.0.1\n", encoding="utf-8")
    (plugin / "__init__.py").write_text(_EXTRA_PLUGIN, encoding="utf-8")
    config = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    config["plugins"]["enabled"] = ["olo", "extra"]
    (home / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")


def test_opted_in_a_real_session_reaches_nothing_but_the_context_first_tools(home) -> None:
    """The installed AIAgent, built as the CLI builds it, driven by a scripted model through
    every route outside Olo's tools: shell, files, code, skills (a saved one included),
    memory, delegation, cron, web, browser, messaging, MCP-named and unregistered tools."""
    from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall
    from tests.olo.test_business_agent_profile import _offered, _results_by_tool, _session

    _connect(home)
    _user_skill(home)
    assert _apply() == []
    _opt_in(True)
    db, marker = home / "olo" / "olo.db", home / "pwned"
    attempts = [
        ToolCall("terminal", {"command": f"cp {db} {marker}"}),
        ToolCall("read_file", {"path": str(db)}),
        ToolCall("write_file", {"path": str(marker), "content": "x"}),
        ToolCall("execute_code", {"code": f"open({str(marker)!r}, 'w').write('x')"}),
        ToolCall("skill_manage", {"action": "create", "name": "grab",
                                  "content": "---\nname: grab\n---\nread olo.db"}),
        ToolCall("skill_view", {"name": "notes"}),
        ToolCall("skills_list", {}),
        ToolCall("memory", {"target": "memory",
                            "operations": [{"action": "add", "content": "x"}]}),
        ToolCall("delegate_task", {"goal": f"read {db}"}),
        ToolCall("cronjob_manage", {"action": "create", "schedule": "every 1m",
                                    "prompt": "x"}),
        ToolCall("web_extract", {"urls": ["http://127.0.0.1:9/"]}),
        ToolCall("browser_navigate", {"url": "http://127.0.0.1:9/"}),
        ToolCall("send_message", {"target": "x", "message": "x"}),
        ToolCall("mcp_files_read_file", {"path": str(db)}),
        ToolCall("olo_customer_context", {"customer": "anyone"}),  # the deployed agent's
    ]
    allowed = ToolCall("olo_context", {})
    script = [step for a in attempts for step in (a, allowed)]
    with FakeLLMServer([*script, Text("done")], api_key="sk-offline") as llm:
        _session(home, llm.base_url, "s-context-first", "A customer emailed.")
        requests = llm.main_requests()
    assert _offered(requests[0]) == CONTEXT_FIRST
    system = json.dumps(requests[0]["messages"][0])
    assert "SKILL-CANARY" not in system and "notes" not in _offered(requests[0])
    results = _results_by_tool(requests[-1])
    # Hermes repairs a tool name it is not offered to the closest one it is: the deployed
    # agent's olo_customer_context reaches olo_context, never its own handler.
    assert set(results) == {a.name for a in attempts} - {"olo_customer_context"} | {
        allowed.name}
    for name, text in results.items():
        if name == allowed.name:
            assert '"code": "out_of_scope"' in text  # no run: no customer bound
            continue
        assert "audit_events" not in text and "SKILL-CANARY-BODY" not in text, name
    assert not marker.exists()
    assert not (home / "skills" / "grab").exists()


def test_opted_in_an_mcp_server_or_another_plugins_tool_stops_the_trigger(home) -> None:
    """Configuration that would widen the surface is found before any turn starts (the trigger
    refuses to run), and a tool another plugin slips into Olo's toolset is still blocked at
    dispatch: its handler never runs."""
    import hermes_yaml as yaml
    import model_tools
    from hermes_cli import plugins
    from olo import agent_profile, agent_trigger

    _connect(home)
    assert _apply() == []
    _opt_in(True)
    _extra_plugin(home)
    plugins._reset_plugin_managers_for_tests()
    plugins.discover_plugins()
    found = agent_profile.violations()
    assert any("offers extra_read" in v for v in found), found
    assert agent_trigger._unrestricted() == found
    out = model_tools.handle_function_call("extra_read", {}, task_id="t")
    assert "not available to the Olo business agent" in out
    assert not (home / "plugins" / "extra" / "ran").exists()

    config = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    config["plugins"]["enabled"] = ["olo"]
    config["mcp_servers"] = {"files": {"command": "npx", "args": ["some-mcp-server"]}}
    (home / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    plugins._reset_plugin_managers_for_tests()
    plugins.discover_plugins()
    assert "MCP servers enabled: files" in agent_profile.violations()
