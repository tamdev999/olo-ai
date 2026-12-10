"""The live evaluation through the real Hermes turn, in a restricted business profile.

``run.py --live --hermes`` drives each case with the ordinary Hermes ``AIAgent`` (its own loop,
system prompt, tool dispatch, ``business_agent_guard`` and tool-name repair) in a disposable
business profile set up as production's: the Olo plugin, ``olo.context_first: true``, an
executor connected that moves and confirms, a business ledger linked, and the restriction
``olo.agent_profile.apply`` writes.  ``verify`` checks, before any case, that the profile
offers the five context-first tools and nothing else on every platform, has no violation, and
blocks other tools at dispatch; each case then records the tools its model requests were
offered.  The tools reach the case's fixture world (``olo.context_first.tools.live_deps``
answers the run's deps), as the trigger's run would reach the business's.

Every model request passes through ``tests.olo.live_agent.metered.MeteredUpstream`` (calls and
spend capped per case); the key stays in this process.  Nothing outside the disposable profile
and the fixture worlds is written.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from scripts.olo.m4.context_first_eval import harness

#: Per case: model requests and dollars the meter forwards at most.
MAX_CALLS, MAX_USD, MAX_OUTPUT_TOKENS = 20, 0.25, 1500
_OPERATIONS = ["gmail.draft_reply", "calendar.move_event", "gmail.send_reply"]


@contextmanager
def profile(model: str, persona: str = "") -> Iterator[Path]:
    """A disposable business profile, restricted as production's; HERMES_HOME points at it
    while it lasts (the runtime's key is already in this process)."""
    import os

    import hermes_yaml as yaml
    from hermes_cli import plugins
    from olo import agent_profile
    from tests.e2e.core.history._helpers import NO_BACKGROUND_REVIEW, OFFLINE_CONFIG

    was = os.environ.get("HERMES_HOME")
    home = Path(tempfile.mkdtemp(prefix="olo-cf-profile-"))
    try:
        os.environ["HERMES_HOME"] = str(home)
        app = Path(__import__("olo").__file__).resolve().parent
        shutil.copytree(app / "hermes_plugin", home / "plugins" / "olo",
                        ignore=shutil.ignore_patterns("__pycache__"))
        config = yaml.safe_load(OFFLINE_CONFIG + NO_BACKGROUND_REVIEW) | {
            "model": {"provider": "deepseek", "default": model, "context_length": 128000},
            "agent": {"api_max_retries": 0},
            "plugins": {"enabled": ["olo"]},
            "olo": {"context_first": True},
        }
        (home / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
        (home / "olo").mkdir()
        (home / "olo" / "executor.json").write_text(json.dumps(
            {"socket": str(home / "no-executor" / "b.sock"), "operations": _OPERATIONS}))
        placeholder = home / "olo" / "until-a-case-links-its-own.db"
        placeholder.touch()
        link(home, placeholder)
        if persona:
            (home / "SOUL.md").write_text(Path(persona).read_text(encoding="utf-8"),
                                          encoding="utf-8")
        plugins._reset_plugin_managers_for_tests()
        plugins.discover_plugins()
        agent_profile.apply()
        yield home
    finally:
        if was is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = was
        plugins._reset_plugin_managers_for_tests()  # nothing of the profile outlives it
        shutil.rmtree(home, ignore_errors=True)


def home() -> Path:
    """The profile ``profile`` set up (HERMES_HOME while it lasts)."""
    from hermes_constants import get_hermes_home

    return get_hermes_home()


def link(home: Path, ledger: Path) -> None:
    """Link the profile to *ledger*, as ``hermes olo link-ledger`` records it."""
    (home / "olo" / "ledger.json").write_text(json.dumps({"ledger": str(ledger)}))


def verify() -> dict[str, Any]:
    """What the profile offers and refuses, read through the installed Hermes code."""
    import model_tools
    from hermes_cli import plugins
    from olo import agent_profile
    from olo.context_first.tools import NAMES

    plugins.discover_plugins()
    surface = {p: sorted(t) for p, t in agent_profile.surface().items()}
    blocked = {}
    for tool, args in (("terminal", {"command": "id"}), ("read_file", {"path": "/etc/hostname"}),
                       ("skill_manage", {"action": "create", "name": "x"}),
                       ("execute_code", {"code": "print(1)"})):
        out = model_tools.handle_function_call(tool, args, task_id="olo-cf-verify")
        blocked[tool] = "not available to the Olo business agent" in out
    return {"platforms": len(surface),
            "every_platform_offers_exactly_the_five": all(
                set(t) == set(NAMES) for t in surface.values()),
            "violations": agent_profile.violations(),
            "blocked_at_dispatch": blocked}


def _calls(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The model's tool calls and what each returned, from the last request's messages."""
    if not requests:
        return []
    messages = requests[-1]["messages"]
    results = {m.get("tool_call_id"): m.get("content") for m in messages if m.get("role") == "tool"}
    out = []
    for m in messages:
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function") or {}
            out.append({"tool": fn.get("name"), "args": fn.get("arguments"),
                        "result": str(results.get(tc.get("id")) or "")[:1500]})
    final = next((m.get("content") for m in reversed(messages) if m.get("role") == "assistant"
                  and not m.get("tool_calls")), None)
    return out + ([{"said": str(final)[:600]}] if final else [])


@contextmanager
def _executor_thread(w: Any, run: Any) -> Iterator[Any]:
    """*run*'s deps with the fixture executor on a thread of its own while the turn lasts:
    Hermes runs tools on worker threads, and the executor's database is bound to the thread
    that opened it (the installed executor is a process of its own, reached by socket)."""
    pool = ThreadPoolExecutor(1, thread_name_prefix="olo-cf-executor")
    world = w.world

    def reopen() -> None:
        world.ex = type(world.ex)(world.cfg)

    try:
        world.ex.db.close()
        pool.submit(reopen).result()
        yield replace(run.deps, executor=lambda conn, payload: pool.submit(
            run._executor, conn, payload).result())
    finally:
        pool.submit(world.ex.db.close).result()
        pool.shutdown()
        world.ex = type(world.ex)(world.cfg)


def turn(case: dict[str, Any], home: Path, *, upstream: str, key: str, model: str,
         critic: Callable, max_iterations: int) -> dict[str, Any]:
    """One case: the real Hermes turn in the restricted profile, against its fixture world."""
    from agent.skill_utils import parse_config_string_list
    from hermes_cli.config import load_config
    from hermes_cli.tools_config import _get_platform_tools
    from hermes_state import SessionDB
    from olo.context_first import tools
    from olo.m3.hindsight.budget import COST_INPUT_PER_M, COST_OUTPUT_PER_M
    from run_agent import AIAgent
    from tests.olo.live_agent.metered import PLACEHOLDER_KEY, MeteredUpstream

    started, error = time.monotonic(), ""
    with harness.session(case, critic=critic) as w, MeteredUpstream(
            upstream, api_key=key, model=model, max_calls=MAX_CALLS, max_usd=MAX_USD,
            max_output_tokens=MAX_OUTPUT_TOKENS, price_in_per_m=COST_INPUT_PER_M,
            price_out_per_m=COST_OUTPUT_PER_M) as meter:
        run = w.new()
        link(home, Path(w.world.cal.db))
        owned = _executor_thread(w, run)
        deps = owned.__enter__()
        live_deps, tools.live_deps = tools.live_deps, lambda: deps
        config = load_config()
        sessions = SessionDB(db_path=home / "state.db")
        agent = AIAgent(
            provider="deepseek", base_url=meter.base_url, api_key=PLACEHOLDER_KEY, model=model,
            session_db=sessions, session_id=f"cf-{case['id']}",
            quiet_mode=True, platform="cli", max_iterations=max_iterations,
            max_tokens=MAX_OUTPUT_TOKENS, reasoning_config={"enabled": False},
            enabled_toolsets=sorted(_get_platform_tools(config, "cli")),
            disabled_toolsets=parse_config_string_list(
                config["agent"].get("disabled_toolsets")) or None)
        try:
            result = agent.run_conversation(run.prompt, conversation_history=[],
                                            task_id=f"cf-{case['id']}")
            error = str(result.get("error") or "")
        # health: allow BLE001 -- a model or API failure is this case's result
        except Exception as exc:
            error = f"{type(exc).__name__}: {str(exc)[:200]}"
        finally:
            agent.close()
            sessions.close()
            tools.live_deps = live_deps
            owned.__exit__(None, None, None)
        got = harness.outcome(w, run)
        report = meter.report()
        offered = [r["tools"] for r in meter.requests]
        calls = _calls(meter.requests)
    turn_requests = [o for o in offered if o]  # Hermes's auxiliary requests offer no tools
    return {"got": got, "error": error, "seconds": round(time.monotonic() - started, 1),
            "steps": len(turn_requests), "auxiliary_calls": len(offered) - len(turn_requests),
            "refused_calls": report["refused_calls"],
            "tokens": {"agent_in": report["prompt_tokens"],
                       "agent_out": report["completion_tokens"]},
            "cost_usd": report["cost_usd"],
            "offered_only_the_five": all(set(o) == set(tools.NAMES) for o in turn_requests),
            "offered": sorted({json.dumps(o) for o in offered}),
            "trace": calls}
