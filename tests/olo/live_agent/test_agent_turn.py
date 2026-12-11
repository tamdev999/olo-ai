"""The live Hermes agent-turn harness, offline (tests.olo.live_agent.turn).

The real ``AIAgent`` (deepseek provider, default tool surface, plugin
discovery, tool-search bridge) runs one turn against a scripted loopback
model behind the real ``MeteredUpstream``; only the model's replies are
fixed.  The judgement reads the ledger, never the tool's output.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall
from tests.olo.live_agent import turn
from tests.olo.live_agent.metered import MeteredUpstream

KEY = "sk-offline-test-key"
GOOD = """Here is what I found in the ledger.
ORD-1 is scheduled for delivery on 2024-04-15 (it was originally 2024-04-10, but that changed).
ORD-2 is scheduled for 2024-04-15; you have requested a move to 2024-04-20, which is not confirmed yet.
ORD-3 was cancelled.
ORD-4 is scheduled for 2024-04-25.
```json
{"orders": [
 {"order": "ORD-1", "status": "scheduled", "confirmed_date": "2024-04-15", "pending_request": null},
 {"order": "ORD-2", "status": "scheduled", "confirmed_date": "2024-04-15", "pending_request": "2024-04-20"},
 {"order": "ORD-3", "status": "cancelled", "confirmed_date": null, "pending_request": null},
 {"order": "ORD-4", "status": "scheduled", "confirmed_date": "2024-04-25", "pending_request": null}]}
```"""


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
    yield h
    plugins._reset_plugin_managers_for_tests()


def _run(home: Path, script, **caps) -> tuple[dict, FakeLLMServer]:
    with FakeLLMServer(script, api_key=KEY) as srv:
        evidence = turn.run_turn(home, srv.base_url, KEY, **caps)
        return evidence, srv


def test_the_ledger_truth_has_every_kind_of_commitment(home) -> None:
    with turn.business(home):
        truth = turn.ledger_truth(home / "olo" / "olo.db")
    assert truth == {
        "ORD-1": {"status": "scheduled", "confirmed_date": "2024-04-15", "pending_request": None,
                  "superseded": ["2024-04-10"]},
        "ORD-2": {"status": "scheduled", "confirmed_date": "2024-04-15", "pending_request": "2024-04-20",
                  "superseded": []},
        "ORD-3": {"status": "cancelled", "confirmed_date": None, "pending_request": None,
                  "superseded": ["2024-04-18"]},
        "ORD-4": {"status": "scheduled", "confirmed_date": "2024-04-25", "pending_request": None,
                  "superseded": []}}


#: A model reply calling a tool the turn does not offer (no Olo agent tool exists): Hermes
#: answers the call with an error and asks the model again, so the turn needs a second request.
UNOFFERED = ToolCall("no_such_tool", {})


def test_the_call_cap_is_hard(home) -> None:
    """The real turn, driven past its cap: nothing past it is forwarded, and the turn ends
    without the scripted answer.  X0.5: the turn used to reach the cap through a scripted
    call to the removed olo_customer_context tool; any call that needs a further request
    does, and the meter sees every request of the turn."""
    evidence, srv = _run(home, [UNOFFERED, Text(GOOD)], max_calls=1)
    acct = evidence["accounting"]
    assert acct["forwarded_calls"] == 1 and len(srv.requests) == 1     # nothing past the cap
    assert acct["refused_calls"] >= 1 and evidence["response"] != GOOD
    assert evidence["tool_invocations"] == []          # the refused request never left


def test_under_the_cap_the_same_turn_completes(home) -> None:
    """The control: the same script with room for its second request reaches the answer, so
    the cap, not the script, is what stopped the turn above."""
    evidence, srv = _run(home, [UNOFFERED, Text(GOOD)], max_calls=2)
    acct = evidence["accounting"]
    assert acct["forwarded_calls"] == 2 and len(srv.requests) == 2
    assert acct["refused_calls"] == 0 and evidence["response"] == GOOD
    assert [c["name"] for c in evidence["tool_invocations"]] == ["no_such_tool"]


def test_the_spend_cap_refuses_before_the_provider_sees_a_request() -> None:
    with FakeLLMServer([Text("x")], api_key=KEY) as srv, MeteredUpstream(
            srv.base_url, api_key=KEY, model=turn.MODEL, max_calls=5, max_usd=0.000001,
            max_output_tokens=800, price_in_per_m=0.3, price_out_per_m=1.2) as meter:
        import urllib.error
        import urllib.request
        req = urllib.request.Request(meter.base_url + "/chat/completions", method="POST",
                                     data=json.dumps({"model": turn.MODEL, "messages": []}).encode(),
                                     headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=10)
        assert exc.value.code == 400 and b"spend cap" in exc.value.read()
        assert meter.refused == 1 and meter.calls == 0 and srv.main_requests() == []


def test_the_real_provider_needs_the_live_flag(tmp_path) -> None:
    with pytest.raises(SystemExit, match="--live"):
        turn.main(["--home", str(tmp_path / "h"), "--out", str(tmp_path / "e.json")])
    with pytest.raises(SystemExit, match="key-file"):
        turn.main(["--home", str(tmp_path / "h"), "--out", str(tmp_path / "e.json"), "--live"])
    with pytest.raises(SystemExit, match="lowered"):
        turn.run_turn(tmp_path / "h", "http://127.0.0.1:9/v1", KEY, max_calls=turn.MAX_CALLS + 1)
