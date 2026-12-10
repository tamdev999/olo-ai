"""The trigger with the context-first agent: no phrase reading decides who answers.

The deployed trigger sends a request that names no date to the agent only when the phrase
grammar reads a period from it ("next week"); anything else waits for a person.  With the
context-first agent the customer's words are the agent's to read, so the same request goes to
the agent, whatever its wording.  The turn's scope names its run, which binds the tools to
the customer; and an accepted ``olo_submit_proposal`` is the turn's proposal.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from olo import agent_scope
from olo.context_first import runs
from tests.olo.test_agent_trigger import Rig, _looked, _stream
from tests.olo.test_calendar_move_executor import GMAIL_ID
from tests.olo.test_context_first_executor import DAY_AFTER, _to
from tests.olo.test_m4_period_reschedule import worlds  # the fixture

pytestmark = pytest.mark.platforms("linux")


@pytest.mark.parametrize("asked", [
    DAY_AFTER,
    "Could we push it back a week? Same time is fine.",
    "I'm away until Thursday, so sometime after that works. Mornings are tough though.",
])
def test_a_request_the_grammar_cannot_read_reaches_the_context_first_agent(
    worlds, tmp_path, asked
) -> None:
    world = worlds(asked=asked)
    key = f"request:{world.commitment}:gmail:{GMAIL_ID}"
    deployed = Rig(world, tmp_path / "deployed.db")
    assert deployed.run().outcomes == {key: "review"}  # the grammar read no period
    assert deployed.prompts == []
    rig = Rig(world, tmp_path / "context_first.db")
    rig.agent = lambda r, item: _stream(_looked(item))
    assert rig.run(context_first=True).outcomes == {key: "no_proposal"}
    assert len(rig.prompts) == 1


def test_an_accepted_submission_is_the_turns_proposal(worlds, tmp_path) -> None:
    world = worlds(asked=DAY_AFTER)
    key = f"request:{world.commitment}:gmail:{GMAIL_ID}"
    rig = Rig(world, tmp_path / "trigger.db")

    def agent(r, item):
        p = _to(world)
        assert p["ok"], p
        answer = json.dumps({"status": "proposed", "request_id": p["request_id"]})
        return _stream(("olo_submit_proposal", {}, answer))

    rig.agent = agent
    assert rig.run(context_first=True).outcomes == {key: "proposed"}


def test_the_turns_scope_names_its_run(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(agent_scope, "scope_path", lambda: tmp_path / "turn_scope.json")
    assert agent_scope.run_id() == ""
    with agent_scope.held("cid_" + "a" * 24, "c" * 36, timedelta(minutes=5),
                          run="run_x") as turn:
        assert agent_scope.run_id() == "run_x"
        later = datetime.now(UTC) + timedelta(minutes=6)
        assert agent_scope.run_id(later) == ""  # the scope lapsed
        turn.ended()  # else the next turn waits the scope out (one turn at a time)
    with agent_scope.held("cid_" + "a" * 24, "c" * 36, timedelta(minutes=5)) as turn:
        assert agent_scope.run_id() == ""  # a deployed-agent turn is no run
        turn.ended()


def test_a_run_issues_one_handle_per_fact(tmp_path) -> None:
    now = datetime(2026, 12, 5, tzinfo=UTC)
    conn = runs.connect(tmp_path / "cf.db")
    run = runs.open_run(conn, contact_id="cid_x", commitment_id="c1", source_doc_id="gmail:1",
                        message="hi", sent_at="", now=now)
    other = runs.open_run(conn, contact_id="cid_y", commitment_id="c2",
                          source_doc_id="gmail:2", message="hi", sent_at="", now=now)
    a = runs.issue(conn, run.run_id, "slot", {"start": "s1"}, now)
    assert runs.issue(conn, run.run_id, "slot", {"start": "s1"}, now) == a == "slot_h1"
    assert runs.issue(conn, run.run_id, "slot", {"start": "s2"}, now) == "slot_h2"
    assert runs.resolve(conn, run.run_id, "thread_h1", "thread") == {
        "commitment_id": "c1", "source_doc_id": "gmail:1"}
    # Another run's handles, and handles of another kind, name nothing here.
    assert runs.resolve(conn, other.run_id, "slot_h2", "slot") is None
    assert runs.resolve(conn, run.run_id, "slot_h1", "appointment") is None
    assert (tmp_path / "cf.db").stat().st_mode & 0o777 == 0o600
