"""The live agent turn through Hermes's installed ``deepseek`` provider profile, offline.

``test_agent_turn`` points bundled plugins at an empty directory, so Hermes's
``deepseek`` provider profile never loads there and its requests carry no
``thinking`` field at all.  The live run (``turn.main``) loads the installed
bundled plugins, and that profile sends ``thinking`` on every deepseek-flash
request, enabled unless the caller disables it (found before the live
Workstream C run, 2026-11-28).  This runs ``turn.main`` exactly as the live run
did, in a child process with no plugin override, against a scripted loopback
model, and checks what reached the provider: the approved acceptance
configuration is non-thinking deepseek-flash within its caps, with no retries.

The child refuses every lookup or connection off this machine, and the only
key is the offline placeholder.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import hermes_yaml as yaml

from tests.fakes.fake_llm_provider import FakeLLMServer, Text
from tests.olo.live_agent import turn
from tests.olo.live_agent.test_agent_turn import GOOD, LOOKUP

OFFLINE_KEY = "sk-offline"  # what turn.main sends without --live
# The child: a loopback-only network guard, then the live CLI path unchanged.
CHILD = r"""
import json, sys
LOOP = ("127.0.0.1", "::1", "localhost")
refused = []
def guard(event, args):
    if event == "socket.getaddrinfo":
        host = args[0].decode() if isinstance(args[0], bytes) else args[0]
        if host and host not in LOOP:
            refused.append(host)
            raise PermissionError(f"offline test: {host}")
    elif event == "socket.connect":
        addr = args[1]
        if isinstance(addr, tuple) and addr and isinstance(addr[0], str) and addr[0] not in LOOP:
            refused.append(addr[0])
            raise PermissionError(f"offline test: {addr[0]}")
sys.addaudithook(guard)
import providers
from tests.olo.live_agent import turn
rc = turn.main(sys.argv[2:])
profile = providers.get_provider_profile("deepseek")
json.dump({"rc": rc, "refused": refused, "profile": type(profile).__name__,
           "profiles_dir": str(providers._BUNDLED_PLUGINS_DIR)}, open(sys.argv[1], "w"))
"""


def test_the_live_path_sends_non_thinking_deepseek_flash_within_its_caps(
    tmp_path,
) -> None:
    home, evidence_path, child_path = (
        tmp_path / "home",
        tmp_path / "evidence.json",
        tmp_path / "child.json",
    )
    env = {k: v for k, v in os.environ.items() if k != "HERMES_BUNDLED_PLUGINS"}
    env["PYTHONPATH"] = os.pathsep.join(
        [str(turn.REPO)] + [p for p in [env.get("PYTHONPATH")] if p]
    )
    with FakeLLMServer([LOOKUP, Text(GOOD)], api_key=OFFLINE_KEY) as srv:
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                CHILD,
                str(child_path),
                "--home",
                str(home),
                "--out",
                str(evidence_path),
                "--upstream",
                srv.base_url,
            ],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        reached = list(srv.requests)
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-4000:]
    child = json.loads(child_path.read_text(encoding="utf-8"))
    assert child["refused"] == [], child[
        "refused"
    ]  # nothing tried to leave the machine
    # the installed bundled profile, not a test override and not the generic one
    assert child["profile"] == "DeepSeekProfile"
    assert Path(child["profiles_dir"]) == turn.REPO / "plugins" / "model-providers"

    # exactly the two scripted replies were asked for: no retry, no auxiliary call
    assert [r["kind"] for r in reached] == ["main", "main"]
    for request in reached:
        body = request["body"]
        assert body["model"] == turn.MODEL
        assert body["thinking"] == {"type": "disabled"}
        assert "reasoning_effort" not in body
        assert body["max_tokens"] == turn.MAX_OUTPUT_TOKENS

    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["verdict"]["passed"], evidence["verdict"]["problems"]
    assert evidence["model"] == turn.MODEL
    assert [r["thinking"] for r in evidence["requests"]] == [{"type": "disabled"}] * 2
    acct = evidence["accounting"]
    assert acct["forwarded_calls"] == 2 and acct["refused_calls"] == 0
    assert [r["status"] for r in acct["per_request"]] == [200, 200]
    assert acct["caps"] == {
        "calls": turn.MAX_CALLS,
        "usd": turn.MAX_USD,
        "max_output_tokens": turn.MAX_OUTPUT_TOKENS,
    }
    config = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert (
        config["model"]["provider"] == "deepseek"
        and config["model"]["default"] == turn.MODEL
    )
    assert config["agent"]["api_max_retries"] == 0
