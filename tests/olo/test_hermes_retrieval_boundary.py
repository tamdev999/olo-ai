"""Stale commitments outside the ledger: the Olo profile's Hermes recall paths (pre-M4 C).

The installed Olo profile's whole config is ``plugins: {enabled: [olo]}``, so
its agent gets Hermes's default CLI tool surface.  Two of those tools recall
commitment claims without passing through ``olo_customer_context`` and its
ledger labels:

* ``memory`` — a note saved in one session is injected into the system
  prompt of every later session (MEMORY.md), unlabelled;
* ``session_search`` (reached through the tool-search bridge) — returns
  earlier sessions' messages verbatim, unlabelled.

Raw Hindsight is not a Hermes tool here (no Hindsight memory provider is
configured); it is reachable only through ``terminal``/``file``/
``execute_code``, which stay available and are a documented trust boundary
(docs/olo/HERMES_PROFILE.md), not something these settings enforce.

Each demonstration runs the real ``AIAgent`` the way the CLI drives it
(SessionDB, the platform's toolsets, plugin discovery) against a scripted
loopback model: no paid inference.  The mitigation is profile-local Hermes
configuration (OLO_PROFILE_CONFIG), never a change to Hermes's defaults.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall
from tests.olo.live_agent import turn

#: The profile-local restriction (docs/olo/HERMES_PROFILE.md).
OLO_PROFILE_CONFIG = {"memory": {"memory_enabled": False, "user_profile_enabled": False},
                      "agent": {"disabled_toolsets": ["session_search"]}}
STALE = "Alice's order ORD-3 is confirmed and on track for 2024-04-18."


@pytest.fixture()
def home(tmp_path, monkeypatch):
    from hermes_cli import plugins
    h = tmp_path / "home"
    h.mkdir()
    bundled = tmp_path / "no-bundled-plugins"
    bundled.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(h))
    monkeypatch.setenv("HERMES_BUNDLED_PLUGINS", str(bundled))
    plugins._reset_plugin_managers_for_tests()
    with turn.business(h):
        yield h
    plugins._reset_plugin_managers_for_tests()


def _profile(home: Path, extra: dict | None = None, *, recorded: bool = True) -> None:
    """The installed profile's config (plugins only), offline, merged with *extra*.

    *recorded*: Olo's record of the toolsets that existed when its restriction was applied is
    present, as after ``hermes olo setup``, so this config is a restriction weakened by hand,
    which the plugin leaves for ``hermes olo agent-profile`` to report.  Without the record the
    plugin applies the whole restriction when it loads (audit N4)."""
    import hermes_yaml as yaml
    from tests.e2e.core.history._helpers import NO_BACKGROUND_REVIEW, OFFLINE_CONFIG
    from toolsets import TOOLSETS
    config = {"plugins": {"enabled": ["olo"]},
              **yaml.safe_load(OFFLINE_CONFIG), **yaml.safe_load(NO_BACKGROUND_REVIEW)}
    for key, section in (extra or {}).items():
        config[key] = {**config.get(key, {}), **section}
    (home / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    record = home / "olo_private" / "agent_toolsets.json"
    if recorded:
        record.parent.mkdir(mode=0o700, exist_ok=True)
        record.write_text(json.dumps(sorted(TOOLSETS)), encoding="utf-8")
    else:
        record.unlink(missing_ok=True)


def _session(home: Path, base_url: str, sid: str, text: str) -> None:
    """One CLI-shaped turn: SessionDB, the platform's toolsets, a fresh agent."""
    from hermes_cli import plugins
    from hermes_cli.config import load_config
    from hermes_cli.tools_config import _get_platform_tools
    from hermes_state import SessionDB
    from run_agent import AIAgent
    plugins.discover_plugins()
    db = SessionDB(db_path=home / "state.db")
    agent = AIAgent(provider="custom", base_url=base_url, api_key="sk-offline", model="fake-model",
                    session_db=db, session_id=sid, quiet_mode=True, platform="cli",
                    enabled_toolsets=sorted(_get_platform_tools(load_config(), "cli")))
    try:
        agent.run_conversation(text, conversation_history=[], task_id=sid)
    finally:
        agent.close()


def _surface() -> tuple[set[str], set[str]]:
    from hermes_cli import plugins
    from hermes_cli.config import load_config
    from hermes_cli.tools_config import _get_platform_tools
    import model_tools
    plugins.discover_plugins()
    toolsets = _get_platform_tools(load_config(), "cli")
    names = {d["function"]["name"] for d in model_tools.get_tool_definitions(
        enabled_toolsets=sorted(toolsets), quiet_mode=True)}
    return toolsets, names


def _system(request: dict) -> str:
    return next(m["content"] for m in request["messages"] if m["role"] == "system")


def _tool_results(request: dict) -> str:
    return json.dumps([m.get("content") for m in request["messages"] if m["role"] == "tool"])


REMEMBER = ToolCall("memory", {"target": "memory", "operations": [{"action": "add", "content": STALE}]})
SEARCH = ToolCall("tool_call", {"calls": [{"name": "session_search", "arguments": {"query": "ORD-3"}}]})


def test_the_installed_profile_offers_recall_tools_that_the_olo_guard_now_refuses(home) -> None:
    """At 4369d18 this config's memory tool saved the note and session_search returned the earlier
    answer.  The config still offers both; since M4 the Olo plugin's pre_tool_call guard refuses
    them in a business profile (olo.agent_profile).  A MEMORY.md written before is still injected
    under this config, which is why setup also writes the profile restriction."""
    _profile(home)
    toolsets, names = _surface()
    assert {"memory", "session_search", "olo", "terminal", "file", "code_execution"} <= toolsets
    assert "memory" in names
    assert turn.ledger_truth(home / "olo" / "olo.db")["ORD-3"]["status"] == "cancelled"
    with FakeLLMServer([REMEMBER, Text(STALE)], api_key="sk-offline") as a:
        _session(home, a.base_url, "s-earlier", "What is the status of ORD-3?")
        assert "not available to the Olo business agent" in _tool_results(a.main_requests()[1])
    with FakeLLMServer([Text("ok")], api_key="sk-offline") as b:
        _session(home, b.base_url, "s-memory", "Hello")
        assert STALE not in _system(b.main_requests()[0])          # the guarded write saved nothing
    with FakeLLMServer([SEARCH, Text("ok")], api_key="sk-offline") as c:
        _session(home, c.base_url, "s-search", "What did we say about ORD-3?")
        result = _tool_results(c.main_requests()[1])
        assert "not available to the Olo business agent" in result and STALE not in result
    _earlier_unrestricted_session(home)              # a note saved before the guard existed
    with FakeLLMServer([Text("ok")], api_key="sk-offline") as d:
        _session(home, d.base_url, "s-old-note", "Hello")
        assert STALE in _system(d.main_requests()[0])              # the guard cannot reach the prompt


def _earlier_unrestricted_session(home: Path) -> None:
    """What an earlier session left before the restriction: the memory tool's
    note in MEMORY.md (through the real store) and its answer in the
    SessionDB transcript."""
    from hermes_state import SessionDB
    from tools.memory_tool import MemoryStore
    store = MemoryStore(memory_enabled=True, user_profile_enabled=True)
    store.load_from_disk()
    assert store.add("memory", STALE).get("success"), "the note was not saved"
    db = SessionDB(db_path=home / "state.db")
    db.create_session("s-earlier", source="cli")
    db.append_message("s-earlier", role="user", content="What is the status of ORD-3?")
    db.append_message("s-earlier", role="assistant", content=STALE)
    db.close()


def test_the_olo_profile_restriction_closes_both_paths_and_keeps_the_ledger_tool(home) -> None:
    _profile(home, OLO_PROFILE_CONFIG)          # a process started with the restriction
    _earlier_unrestricted_session(home)
    toolsets, names = _surface()
    assert "memory" not in names and "session_search" not in toolsets
    assert "olo" in toolsets
    # Not enforced by these settings (the documented trust boundary):
    assert {"terminal", "file", "code_execution"} <= toolsets
    with FakeLLMServer([SEARCH, Text("ok")], api_key="sk-offline") as c:
        _session(home, c.base_url, "s-after", "What did we say about ORD-3?")
        first, second = c.main_requests()[:2]
        assert STALE not in _system(first)              # the saved note is no longer injected
        assert "ORD-3 is confirmed and on track" not in _tool_results(second)
        offered = {t["function"]["name"] for t in first.get("tools") or []}
        assert "memory" not in offered and "session_search" not in offered
