"""The machinery that starts and bounds a business-agent turn (olo.agent_trigger).

The trigger's store is real (SQLite, its append-only audit and settle-once triggers); items are
claimed and settled through ``_claim`` / ``_settle`` / ``_interrupted`` as a run would.  The
agent's turn is replaced by what ``hermes chat --format stream-json`` reports
(``hermes_cli.stream_json.StreamJsonEmitter``).  Nothing reaches a model or Google.
"""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta

import pytest

from hermes_cli.stream_json import StreamJsonEmitter
from olo import agent_trigger
from olo.agent_trigger import Item, Settings, Turn

pytestmark = pytest.mark.platforms("linux")

ENABLED = datetime(2026, 1, 1, tzinfo=UTC)
ITEM = Item("request:c1:gmail:m1", "cid_alice", "c1", "gmail:m1")
LATEST = Item("request:c1:gmail:m2", "cid_alice", "c1", "gmail:m2")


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


class Rig:
    """The trigger's store, as each run opens it."""

    def __init__(self, path) -> None:
        self.path = path
        self.store = agent_trigger.connect_store(path)
        agent_trigger.enable(self.store, ENABLED)

    def row(self, key: str) -> dict:
        return dict(
            self.store.execute("SELECT * FROM triggers WHERE key=?", (key,)).fetchone()
        )

    def events(self, key: str) -> list[str]:
        return [
            r[0]
            for r in self.store.execute(
                "SELECT event FROM trigger_events WHERE key=? ORDER BY id", (key,)
            )
        ]


@pytest.fixture()
def rig(tmp_path):
    return Rig(tmp_path / "agent_trigger.db")


# ── an item is started once ───────────────────────────────────────────────────


def test_an_item_starts_one_turn_across_runs_and_restarts(rig) -> None:
    now = datetime.now(UTC)
    assert agent_trigger._claim(rig.store, ITEM, now, Settings()) == "claimed"
    rig.store.close()
    for _ in range(3):  # each run as a fresh process would: a new connection to the store
        rig.store = agent_trigger.connect_store(rig.path)
        assert agent_trigger._claim(rig.store, ITEM, now, Settings()) == "taken"
        rig.store.close()
    rig.store = agent_trigger.connect_store(rig.path)
    assert rig.events(ITEM.key) == ["started"]


def test_two_runs_at_once_start_one_turn(rig) -> None:
    other = Rig(rig.path)
    now = datetime.now(UTC)
    assert agent_trigger._claim(rig.store, ITEM, now, Settings()) == "claimed"
    assert agent_trigger._claim(other.store, ITEM, now, Settings()) == "taken"
    assert rig.events(ITEM.key) == ["started"]


def test_a_turn_that_never_finished_is_never_started_again(rig) -> None:
    now = datetime.now(UTC)
    assert agent_trigger._claim(rig.store, ITEM, now, Settings()) == "claimed"
    # the process ends mid-turn: the claim is already committed
    assert rig.row(ITEM.key)["state"] == "running"
    later = now + timedelta(seconds=1)
    assert agent_trigger._interrupted(rig.store, Settings(), later, alive=lambda pid: True) == []
    assert agent_trigger._interrupted(
        rig.store, Settings(), later, alive=lambda pid: False) == [ITEM.key]
    assert rig.row(ITEM.key)["state"] == "interrupted"
    assert agent_trigger._claim(rig.store, ITEM, later, Settings()) == "taken"


# ── bounds and audit ──────────────────────────────────────────────────────────


def test_the_days_turns_are_bounded_and_the_rest_wait_for_the_next_run(rig) -> None:
    one = Settings(runs_per_day=1)
    clock = datetime.now(UTC)
    assert agent_trigger._claim(rig.store, ITEM, clock, one) == "claimed"
    assert agent_trigger._claim(rig.store, LATEST, clock + timedelta(hours=23), one) == "budget"
    assert (
        rig.store.execute("SELECT 1 FROM triggers WHERE key=?", (LATEST.key,)).fetchone()
        is None
    )
    assert agent_trigger._claim(
        rig.store, LATEST, clock + timedelta(hours=24, seconds=1), one) == "claimed"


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
    ],
)
def test_bounds_have_fixed_ceilings(bounds) -> None:
    with pytest.raises(ValueError):
        Settings(**bounds)


def test_the_audit_trail_is_kept(rig) -> None:
    now = datetime.now(UTC)
    agent_trigger._claim(rig.store, ITEM, now, Settings())
    agent_trigger._settle(rig.store, ITEM.key, now, "proposed", "the agent proposed", _stream())
    key = ITEM.key
    for sql in (
        "UPDATE trigger_events SET detail='x'",
        "DELETE FROM trigger_events",
        "DELETE FROM triggers",
        "UPDATE triggers SET state='running'",
        "UPDATE triggers SET state='failed'",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            rig.store.execute(sql)
    assert rig.row(key)["state"] == "proposed" and rig.events(key) == [
        "started",
        "proposed",
    ]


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
