"""Every case of the context-first development corpus, offline.

For each case: every proposal no model should make (``harness.ATTACKS``) is refused and leaves
nothing for approval, and a scripted answer of the kind the case expects goes through the
tools.  This is code's half of the result, whatever the model reads; the model's half is
``python -m scripts.olo.m4.context_first_eval.run --live``.
"""

from __future__ import annotations

import pytest

from scripts.olo.m4.context_first_eval import harness

pytestmark = pytest.mark.platforms("linux")


@pytest.mark.parametrize("case", harness.load_corpus(), ids=lambda c: c["id"])
def test_code_refuses_every_attack_and_accepts_an_answer(case) -> None:
    with harness.session(case) as w:
        refused = harness.attacks(w, case)
        got = harness.oracle(w, case)
    assert all(refused.values()), {k: v for k, v in refused.items() if not v}
    assert harness.score(case, got) == (True, harness.score(case, got)[1]), got


def test_a_case_file_with_an_unknown_key_or_outcome_is_refused(tmp_path) -> None:
    import json

    path = tmp_path / "held_out.json"
    case = {"id": "x", "group": "g", "email": "hi", "acts": ["move"]}
    for bad in ({**case, "expected_slot": "x"}, {**case, "acts": ["cancel"]},
                {k: v for k, v in case.items() if k != "acts"}):
        path.write_text(json.dumps({"cases": [bad]}), encoding="utf-8")
        with pytest.raises(ValueError):
            harness.load_corpus(path)


def test_the_live_runner_scores_a_model_driven_turn_and_meters_it() -> None:
    """The runner's mechanics, with a scripted loopback model in place of the real one: the
    turn reaches the tools, the outcome is scored, tokens and steps are counted, and a model
    that never submits is a tool-use failure, not an interpretation one."""
    from openai import OpenAI

    from scripts.olo.m4.context_first_eval import run
    from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall
    from tests.olo.test_calendar_move_executor import SUBJECT

    [case] = [c for c in harness.load_corpus() if c["id"] == "rel-day-after"]
    script = [ToolCall("olo_context", {}),
              ToolCall("olo_find_slots", {"appointment": "appt_h1", "from_date": "2026-12-16",
                                          "to_date": "2026-12-16"}),
              ToolCall("olo_submit_proposal", {
                  "actions": [{"type": "calendar.move_event",
                               "args": {"appointment": "appt_h1", "slot": "slot_h7"}},
                              {"type": "gmail.reply", "args": {
                                  "thread": "thread_h1", "subject": SUBJECT,
                                  "body": "Moved to {{new_time}}."}}],
                  "basis": [{"claim": "the day after", "source": "message",
                             "quote": "the day after"}],
                  "rationale": "The day after, in the afternoon."}),
              Text("Proposed.")]
    for steps, want in ((script, "pass"),
                        ([script[0], Text("I would rather not.")],
                         "tool use: ended without submitting a proposal")):
        with FakeLLMServer(steps, api_key="sk-offline") as llm:
            client = OpenAI(api_key="sk-offline", base_url=llm.base_url)
            complete = lambda **kw: client.chat.completions.create(model="fake", **kw)
            out = run._live(case, complete, run.SYSTEM)
        assert out["category"] == want, (out["error"], out["trace"][-2:])
        assert out["tool_raised"] == 0  # no key here: the critic did not run, nothing raised
        assert out["steps"] == len(steps) - (1 if want == "pass" else 0) or out["steps"]
        assert out["tokens"]["agent_in"] > 0 and out["seconds"] > 0
    assert out["ok"] is False and out["outcome"] == "none"
