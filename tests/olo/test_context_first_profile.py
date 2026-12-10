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
