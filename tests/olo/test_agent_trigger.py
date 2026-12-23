"""The machinery that starts and bounds a business-agent turn (olo.agent_trigger).

What starts one, and the claim that starts it once, are test_x2_dispatch.py's.  The
agent's turn is replaced by what ``hermes chat --format stream-json`` reports
(``hermes_cli.stream_json.StreamJsonEmitter``).  Nothing reaches a model or Google.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys

import pytest

from hermes_cli.stream_json import StreamJsonEmitter
from olo import agent_trigger
from olo.agent_trigger import Settings, Turn

pytestmark = pytest.mark.platforms("linux")


def _stream(
    *tools: tuple[str, dict, str], exit_code: int = 0, session: str = "sess-1"
) -> Turn:
    """What ``hermes chat --format stream-json`` writes for a turn calling *tools*."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        emitter = StreamJsonEmitter(model="deepseek-flash", session_id=session)
        for n, (name, args, result) in enumerate(tools):
            emitter.on_tool_progress(
                "tool.started", name, args=args, tool_call_id=f"c{n}"
            )
            emitter.on_tool_progress(
                "tool.completed", name, result=result, tool_call_id=f"c{n}"
            )
        emitter.emit_result(
            {"final_response": "Done.", "total_tokens": 4321}, session, exit_code
        )
    return agent_trigger.parse_stream(out.getvalue().splitlines(), exit_code)


# ── bounds ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "bounds",
    [
        {"max_turns": 0},
        {"max_turns": 13},
        {"runs_per_tick": 6},
        {"runs_per_day": 101},
        {"turn_seconds": 59},
        {"turn_seconds": 1801},
        {"max_turns": True},
        {"attempts": 0},
        {"attempts": 11},
    ],
)
def test_bounds_have_fixed_ceilings(bounds) -> None:
    with pytest.raises(ValueError):
        Settings(**bounds)


# ── the agent's turn: Hermes's own one-shot CLI ───────────────────────────────


def test_the_turn_is_a_bounded_hermes_one_shot_the_gateway_accepts() -> None:
    from hermes_cli._parser import build_top_level_parser
    from hermes_cli.gateway_chat import validate_options

    argv = agent_trigger.agent_argv(
        "the prompt", Settings(max_turns=4, turn_seconds=240)
    )
    assert argv[:3] == [sys.executable, "-m", "hermes_cli.main"]
    parser, _subs, _chat = build_top_level_parser()
    args = parser.parse_args(argv[3:])
    assert (args.command, args.query, args.max_turns, args.output_format) == (
        "chat",
        "the prompt",
        4,
        "stream-json",
    )
    validate_options(args)  # the gateway runs the turn: no option it would refuse


@pytest.mark.parametrize(
    ("agent", "refused"),
    [
        ({"run_budget_seconds": 240}, False),
        ({"run_budget_seconds": 120.5}, False),
        ({}, True),
        ({"run_budget_seconds": None}, True),
        ({"run_budget_seconds": 241}, True),
        ({"run_budget_seconds": 0}, True),
        ({"run_budget_seconds": True}, True),
    ],
)
def test_no_turn_starts_unless_the_gateway_bounds_it_within_turn_seconds(
    tmp_path, monkeypatch, agent, refused
) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text(json.dumps({"agent": agent}))  # JSON is YAML
    why = agent_trigger.budget_refusal(Settings(turn_seconds=240))
    assert bool(why) is refused, why


def test_a_turn_past_its_time_is_killed_with_what_it_reported(tmp_path) -> None:
    script = (
        "import json, time; print(json.dumps({'type': 'system', 'subtype': 'init',"
        " 'session_id': 'sess-9'}), flush=True); time.sleep(60)"
    )
    stream = tmp_path / "turn.jsonl"
    turn = agent_trigger.launch_turn([sys.executable, "-c", script], stream, timeout=1)
    assert turn.exit_code < 0 and turn.error == "killed after 1s"
    assert turn.session_id == "sess-9"
    assert stream.stat().st_mode & 0o777 == 0o600


def test_the_stream_names_every_tool_and_ignores_what_is_not_an_event() -> None:
    proposed = json.dumps({"status": "proposed", "request_id": "req_a"})
    turn = _stream(
        ("olo_customer_context", {}, proposed),
        ("olo_propose_reschedule", {}, proposed),
        ("olo_propose_reply", {}, "[1, 2]"),
        ("olo_propose_reply", {}, "not json"),
    )
    assert len(turn.tools) == 4
    assert agent_trigger.parse_stream(["garbage", "[]", "{}"], 0) == Turn(0)
