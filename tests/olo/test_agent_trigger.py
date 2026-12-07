"""The business agent started on a customer's new request (olo.agent_trigger; ACTION_BOUNDARY §12).

The ledger is real: the appointment comes through the Calendar path and the customer's emails
through the real Gmail commitment stage (``MoveWorld``).  The executor is real too, in process,
as its business socket serves the agent.  Only the agent's turn is replaced: by what the real
agent's tools do (propose through the executor), reported the way ``hermes chat --format
stream-json`` reports it (``hermes_cli.stream_json.StreamJsonEmitter``).  Nothing reaches a
model or Google.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hermes_cli.stream_json import StreamJsonEmitter
from olo import agent_trigger
from olo.agent_trigger import PROMPT, Item, Settings, Turn
from tests.olo.fake_calendar import FakeCalendarServer
from tests.olo.test_calendar_commitments import ALICE, OWNER, calendar
from tests.olo.test_calendar_move_executor import AGENT, GMAIL_ID, OPERATOR, MoveWorld
from tests.olo.test_live_reschedule_extraction import request

pytestmark = pytest.mark.platforms("linux")

ENABLED = datetime(2026, 1, 1, tzinfo=UTC)
FIRST = f"request:{{}}:gmail:{GMAIL_ID}"
#: The customer revises the request before any run: December 18 instead of December 17.
REVISED = (
    "I have an appointment with you on Tuesday, December 15, 2026. Instead of December 17, "
    "could we move it to Friday, December 18, 2026?"
)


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


def _looked(item: Item) -> tuple[str, dict, str]:
    return (
        "olo_customer_context",
        {"customer": item.contact_id},
        json.dumps({"current": []}),
    )


def propose_move(rig: Rig, item: Item) -> Turn:
    """The agent reads the customer's context, then proposes the move they asked for."""
    p = rig.world.propose("15:00")
    assert p["ok"], p
    answer = json.dumps({"status": "proposed", "request_id": p["request_id"]})
    return _stream(
        _looked(item),
        ("olo_propose_calendar_move", {"commitment_id": item.commitment_id}, answer),
    )


class Rig:
    """The trigger's store beside one business, its runs and the agent turns they start."""

    def __init__(
        self, world: MoveWorld, path: Path, *, since: datetime = ENABLED
    ) -> None:
        self.world, self.path = world, path
        self.store = agent_trigger.connect_store(path)
        agent_trigger.enable(self.store, since)
        self.prompts: list[str] = []
        self.agent = propose_move

    def pending(self) -> list[dict]:
        reply = self.world.call({"op": "pending"}, AGENT)
        assert reply["ok"], reply
        return reply["requests"]

    def launch(self, prompt: str, item: Item) -> Turn:
        self.prompts.append(prompt)
        return self.agent(self, item)

    def run(self, settings: Settings = Settings(), **kw) -> agent_trigger.Report:
        ledger = sqlite3.connect(
            Path(self.world.cal.db).resolve().as_uri() + "?mode=ro", uri=True
        )
        ledger.row_factory = sqlite3.Row
        try:
            return agent_trigger.run(
                ledger,
                self.store,
                settings,
                open_requests=lambda: self.pending(),
                launch=self.launch,
                **kw,
            )
        finally:
            ledger.close()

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

    def revise(self, msg_id: str = "18c0ffee0000a002") -> str:
        body = f"Hi, {REVISED} Thanks, Joe"
        row = self.world.biz.receive(
            msg_id, body, request(REVISED, proposed="2026-12-18")
        )
        assert row["commitment_outcome"] == "applied", row
        return f"request:{self.world.commitment}:gmail:{msg_id}"


@pytest.fixture()
def rig(tmp_path):
    with calendar(tmp_path) as cal, FakeCalendarServer(OWNER) as gcal:
        world = MoveWorld(cal, gcal, tmp_path)
        yield Rig(world, tmp_path / "agent_trigger.db")
        assert gcal.foreign == []  # nothing ever moved: proposals only


def _open_on(rig: Rig) -> list[dict]:
    return [
        r
        for r in rig.pending()
        if r["action"].get("commitment_id") == rig.world.commitment
    ]


# ── a new request: one turn, its proposal in the operator's queue ────────────


def test_a_customers_new_request_starts_one_turn_whose_proposal_the_operator_sees(
    rig,
) -> None:
    report = rig.run()
    key = FIRST.format(rig.world.commitment)
    assert report.started == [key] and report.outcomes == {key: "proposed"}
    assert report.new_review == []
    contact = rig.row(key)["contact_id"]
    # The prompt names ids only: the customer's words reach the agent through its context tool.
    assert rig.prompts == [
        PROMPT.format(
            contact=contact, commitment=rig.world.commitment, source=f"gmail:{GMAIL_ID}"
        )
    ]
    assert ALICE not in rig.prompts[0] and "December" not in rig.prompts[0]
    row = rig.row(key)
    queue = rig.world.call({"op": "pending"}, OPERATOR)["requests"]
    assert [r["request_id"] for r in queue] == json.loads(row["request_ids"])
    assert queue[0]["state"] == "proposed"  # waiting for the operator: nothing moved
    assert (row["state"], row["session_id"], row["exit_code"], row["tokens"]) == (
        "proposed",
        "sess-1",
        0,
        4321,
    )
    assert rig.events(key) == ["started", "proposed"]
    detail = json.loads(
        rig.store.execute(
            "SELECT detail FROM trigger_events WHERE key=? AND event='proposed'", (key,)
        ).fetchone()[0]
    )
    assert detail["tools"] == ["olo_customer_context", "olo_propose_calendar_move"]


def test_a_request_starts_one_turn_across_runs_and_restarts(rig) -> None:
    rig.run()
    rig.store.close()
    for _ in range(
        3
    ):  # each run as a fresh process would: a new connection to the store
        rig.store = agent_trigger.connect_store(rig.path)
        assert rig.run().started == []
        rig.store.close()
    rig.store = agent_trigger.connect_store(rig.path)
    assert len(rig.prompts) == 1 and len(_open_on(rig)) == 1


def test_two_runs_at_once_start_one_turn(rig) -> None:
    other = Rig(rig.world, rig.path)
    seen: list[agent_trigger.Report] = []

    def meanwhile(r: Rig, item: Item) -> Turn:
        seen.append(other.run())  # a second run while the first one's turn is under way
        return propose_move(r, item)

    rig.agent = meanwhile
    assert len(rig.run().started) == 1
    assert seen[0].started == [] and other.prompts == []
    assert len(_open_on(rig)) == 1


def test_a_turn_that_never_finished_is_never_started_again(rig) -> None:
    def dies(r: Rig, item: Item) -> Turn:
        propose_move(r, item)
        raise KeyboardInterrupt  # the process ends mid-turn: the claim is already committed

    rig.agent = dies
    with pytest.raises(KeyboardInterrupt):
        rig.run()
    key = FIRST.format(rig.world.commitment)
    assert rig.row(key)["state"] == "running"
    rig.agent = propose_move
    assert rig.run(alive=lambda pid: True).started == []  # its run may still be going
    report = rig.run(alive=lambda pid: False)
    assert report.started == [] and report.new_review == [key]
    row = rig.row(key)
    assert row["state"] == "interrupted" and len(json.loads(row["request_ids"])) == 1
    assert len(rig.prompts) == 1 and len(_open_on(rig)) == 1


def test_requests_recorded_before_the_trigger_was_enabled_are_never_started(
    rig, tmp_path
) -> None:
    later = Rig(rig.world, tmp_path / "later.db", since=datetime.now(UTC))
    assert later.run().outcomes == {} and later.prompts == []
    key = later.revise()  # recorded after enabling
    assert later.run().started == [key]


# ── what goes to a person instead ──────────────────────────────────────────────


def test_a_request_replaced_before_any_run_is_skipped_and_only_the_latest_starts(
    rig,
) -> None:
    latest = rig.revise()
    report = rig.run()
    first = FIRST.format(rig.world.commitment)
    assert report.outcomes == {first: "skipped", latest: "proposed"}
    assert rig.row(first)["reason"] == "no longer the commitment's pending request"
    assert len(rig.prompts) == 1 and latest.rsplit(":", 1)[1] in rig.prompts[0]


def test_an_email_olo_recorded_nothing_from_goes_to_review(rig) -> None:
    body = (
        "Hi, I have an appointment with you on Tuesday, December 15, 2026. Could we "
        "move it to Monday, December 21, 2026? Thanks, Joe"
    )
    row = rig.world.biz.receive(
        "18c0ffee0000a003",
        body,
        request(
            "Could we move it to Monday, December 21, 2026?", proposed="2026-12-22"
        ),
    )
    assert row["commitment_outcome"] == "rejected", row
    report = rig.run()
    key = "unrecorded:gmail:18c0ffee0000a003"
    assert report.outcomes[key] == "review" and key in report.new_review
    assert "extraction rejected" in rig.row(key)["reason"]
    assert all("18c0ffee0000a003" not in p for p in rig.prompts)


def test_a_change_with_no_date_goes_to_review(rig) -> None:
    asked = (
        "I have an appointment with you on Tuesday, December 15, 2026. Could we move it "
        "to another day?"
    )
    row = rig.world.biz.receive(
        "18c0ffee0000a004", f"Hi, {asked} Thanks, Joe", request(asked, proposed=None)
    )
    assert row["commitment_outcome"] == "applied", (
        row
    )  # the ledger records an undated request
    report = rig.run()
    key = f"request:{rig.world.commitment}:gmail:18c0ffee0000a004"
    assert rig.row(key)["reason"] == "the customer asked for a change but named no date"
    assert report.outcomes[key] == "review" and rig.prompts == []


def test_a_request_whose_commitment_has_an_approved_action_goes_to_review(rig) -> None:
    p = rig.world.propose("15:00")
    assert rig.world.approve(p)["ok"]
    report = rig.run()
    key = FIRST.format(rig.world.commitment)
    assert report.outcomes == {key: "review"} and rig.prompts == []
    assert "past the operator's approval (approved)" in rig.row(key)["reason"]


@pytest.mark.parametrize(
    "agent, state, why",
    [
        (lambda r, i: _stream(_looked(i)), "no_proposal", "the agent proposed nothing"),
        (lambda r, i: _stream(_looked(i), exit_code=1), "failed", "exit code 1"),
        (
            lambda r, i: (_ for _ in ()).throw(OSError("no such interpreter")),
            "failed",
            "OSError: no such interpreter",
        ),
        (
            lambda r, i: _stream(
                (
                    "olo_propose_reply",
                    {},
                    json.dumps({"status": "proposed", "request_id": "req_" + "0" * 32}),
                )
            ),
            "review",
            "does not hold open",
        ),
        (
            lambda r, i: _stream(
                (
                    "olo_propose_reply",
                    {},
                    json.dumps({"error": "no pending request", "code": "refused"}),
                )
            ),
            "no_proposal",
            "proposed nothing",
        ),
    ],
    ids=[
        "no-proposal",
        "failed",
        "not-started",
        "unknown-request",
        "refused-by-executor",
    ],
)
def test_a_turn_without_a_proposal_of_this_commitment_waits_for_a_person(
    rig, agent, state, why
) -> None:
    rig.agent = agent
    report = rig.run()
    key = FIRST.format(rig.world.commitment)
    assert report.outcomes == {key: state} and report.new_review == [key]
    assert why in rig.row(key)["reason"]
    assert rig.run().started == []  # and is never started again


def test_a_turn_whose_proposals_cannot_be_checked_waits_for_a_person(rig) -> None:
    from olo.executor.client import ExecutorUnavailable

    def then_down(r: Rig, item: Item) -> Turn:
        turn = propose_move(r, item)
        r.pending = lambda: (_ for _ in ()).throw(ExecutorUnavailable("socket gone"))
        return turn

    rig.agent = then_down
    report = rig.run()
    key = FIRST.format(rig.world.commitment)
    row = rig.row(key)
    assert report.outcomes == {key: "review"} and row["state"] == "review"
    assert "could not be read after the turn" in row["reason"]
    assert (
        len(json.loads(row["request_ids"])) == 1
    )  # the turn's own report of its proposal


# ── bounds and audit ──────────────────────────────────────────────────────────


def test_the_days_turns_are_bounded_and_the_rest_wait_for_the_next_run(rig) -> None:
    one = Settings(runs_per_day=1)
    clock = datetime.now(UTC)
    assert len(rig.run(one, now=lambda: clock).started) == 1
    latest = rig.revise()
    report = rig.run(one, now=lambda: clock + timedelta(hours=23))
    assert report.started == [] and report.waiting == [latest]
    assert (
        rig.store.execute("SELECT 1 FROM triggers WHERE key=?", (latest,)).fetchone()
        is None
    )
    assert rig.run(one, now=lambda: clock + timedelta(hours=24, seconds=1)).started == [
        latest
    ]
    assert len(rig.prompts) == 2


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
    rig.run()
    key = FIRST.format(rig.world.commitment)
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
    assert turn.session_id == "sess-9" and turn.request_ids == ()
    assert stream.stat().st_mode & 0o777 == 0o600


def test_the_stream_names_only_requests_a_proposing_tool_reported() -> None:
    proposed = json.dumps({"status": "proposed", "request_id": "req_a"})
    turn = _stream(
        ("olo_customer_context", {}, proposed),  # not a proposing tool
        ("olo_propose_reschedule", {}, proposed),
        ("olo_propose_reply", {}, "[1, 2]"),
        ("olo_propose_reply", {}, "not json"),
    )
    assert turn.request_ids == ("req_a",) and len(turn.tools) == 4
    assert agent_trigger.parse_stream(["garbage", "[]", "{}"], 0) == Turn(0)


# ── the job is installed in the business agent's profile only ─────────────────


def _setup(home: Path, *extra: str) -> subprocess.CompletedProcess:
    code = (
        "import sys; from olo.hermes_plugin import cli_trigger; import argparse;"
        " p = argparse.ArgumentParser(); s = p.add_subparsers(); cli_trigger.register(s);"
        " a = p.parse_args(sys.argv[1:]); a.func(a)"
    )
    return subprocess.run(
        [sys.executable, "-c", code, "agent-trigger", "setup", *extra],
        check=False,
        capture_output=True,
        text=True,
        cwd=str(Path(__file__).resolve().parents[2]),
        env={**os.environ, "HERMES_HOME": str(home)},
    )


def test_setup_schedules_one_no_agent_job_in_the_agents_profile(
    tmp_path, monkeypatch
) -> None:
    from tests.olo.test_installed_schedule import _jobs

    home = tmp_path / "agent"
    (home / "olo").mkdir(parents=True)
    (home / "olo" / "ledger.json").write_text(
        json.dumps({"ledger": str(tmp_path / "olo.db")})
    )
    (home / "olo" / "executor.json").write_text(
        json.dumps({"socket": str(tmp_path / "x.sock")})
    )
    first = _setup(home, "--max-turns", "4")
    assert first.returncode == 0, first.stderr
    again = _setup(home, "--max-turns", "4")
    assert "unchanged" in again.stdout, again.stdout
    job = _jobs(home)["olo-agent-trigger"]
    assert (job["no_agent"], job["script"], job["interpreter"]) == (
        True,
        "olo_agent_trigger.py",
        sys.executable,
    )
    shim = (home / "scripts" / "olo_agent_trigger.py").read_text()
    assert "_t.main(['--max-turns=4', '--runs-per-tick=1', '--runs-per-day=12'," in shim
    monkeypatch.setenv("HERMES_HOME", str(home))
    assert (
        agent_trigger.budget_refusal(Settings()) == ""
    )  # the profile bounds its turns
    store = agent_trigger.connect_store(home / "olo" / "agent_trigger.db")
    assert agent_trigger.enabled_at(
        store
    )  # enabled at the first setup, kept by the second


def test_setup_refuses_the_ledger_owners_profile_and_unbounded_settings(
    tmp_path,
) -> None:
    owner = tmp_path / "owner"
    (owner / "olo").mkdir(parents=True)
    (owner / "olo" / "olo.db").write_bytes(b"")
    out = _setup(owner)
    assert out.returncode == 1 and "this profile owns the ledger" in out.stderr
    assert not (owner / "scripts").exists()
    agent = tmp_path / "agent"
    (agent / "olo").mkdir(parents=True)
    (agent / "olo" / "ledger.json").write_text(
        json.dumps({"ledger": str(tmp_path / "olo.db")})
    )
    (agent / "olo" / "executor.json").write_text(
        json.dumps({"socket": str(tmp_path / "x.sock")})
    )
    out = _setup(agent, "--runs-per-day", "1000")
    assert out.returncode == 1 and "runs_per_day must be" in out.stderr
    assert not (agent / "scripts").exists()
