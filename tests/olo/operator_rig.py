"""Shared rig for the operator-workflow tests (M4 batches 3 and 4): real OS identities, the
executor under systemd.  Used by test_operator_actions.py, test_operator_decisions.py and
test_operator_service.py; each module builds its own rig, so each stays within the runner's
per-file time limit.

One business laid out by ``tests/olo/identities.py``: a ledger owner, a business agent, an
executor and an operator, each its own system user.  The executor is provisioned by
``olo.executor.install`` and runs as a systemd service from the unit
``install.systemd_unit`` generates, installed under ``/run/systemd/system`` (runtime only:
gone at reboot, removed after the module).  The agent (the real ``AIAgent`` against a
scripted loopback model, so no paid inference) runs as the agent's user in its own Hermes
home and proposes the reply; the operator works through the installed, root-owned
``olo-operator`` command on a pseudo-terminal as the operator's user, typing the passphrase
at its prompt.  Drafts go to the executor's local outbox; no Gmail write exists.

Needs root, Linux and a running systemd (the WSL test host); skipped elsewhere, and none of
this is evidence there.  The checkout may be anywhere, a world-writable Windows mount
included: everything a root-owned interpreter (``olo-boot``) runs comes from root-owned
copies (``identities.stage_source`` for the runtime, ``identities.stage_fixtures`` for a test
fixture), because ``olo-boot`` refuses code from a tree others can write.  That refusal is a
production boundary and is never relaxed for tests.
"""

from __future__ import annotations

import json
import os
import secrets
import select
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterator, Optional

import pytest

from tests.olo.identities import Business, env, identities, roles, run, setpriv
from tests.waiting import wait_until


def _systemd_running() -> bool:
    if os.name != "posix" or os.geteuid() != 0 or shutil.which("systemctl") is None:
        return False
    state = run(["systemctl", "is-system-running"]).stdout.strip()
    return state in ("running", "degraded")


#: Skips a module on hosts without root and a running systemd (beside its platforms marker).
NEEDS_SYSTEMD = pytest.mark.skipif(
    not _systemd_running(),
    reason="creates OS users and a systemd service: needs root and systemd (the WSL test host)",
)

BIZ = "agentturn"
OPERATOR, PASSPHRASE = "ops", "the-operators-passphrase-for-tests"
PASSPHRASE_PROMPT = b"Passphrase for operator"
SUBJECT = "Re: your delivery ORD-2"
BODY = "Hello Alice,\n\nThe new delivery date works for us. We will confirm it shortly.\n\nThe team"

AGENT = """
import sys
from agent.skill_utils import parse_config_string_list
from hermes_cli import plugins
from hermes_cli.config import load_config
from hermes_cli.tools_config import _get_platform_tools
from hermes_constants import get_hermes_home
from hermes_state import SessionDB
from run_agent import AIAgent
plugins.discover_plugins()
config = load_config()
agent = AIAgent(provider="custom", base_url=sys.argv[1], api_key="sk-offline", model="fake-model",
                session_db=SessionDB(db_path=get_hermes_home() / "state.db"), session_id=sys.argv[2],
                quiet_mode=True, platform="cli",
                enabled_toolsets=sorted(_get_platform_tools(config, "cli")),
                disabled_toolsets=parse_config_string_list(config["agent"].get("disabled_toolsets"))
                or None)
try:
    agent.run_conversation(sys.argv[3], conversation_history=[], task_id=sys.argv[2])
finally:
    agent.close()
"""


class Rig:
    """One business's four identities, the executor as a systemd service."""

    def __init__(self, base: Path, biz: Business) -> None:
        self.base, self.biz = base, biz
        self.unit = f"olo-exec-test-{base.name[-6:]}.service"
        self.unit_file = Path("/run/systemd/system") / self.unit

    def start(self) -> None:
        from olo.executor import install

        self.unit_file.write_text(
            install.systemd_unit(
                self.biz.root, BIZ, self.biz.exe.pw_name, python=sys.executable
            ),
            encoding="utf-8",
        )
        self.systemctl("daemon-reload")
        self.systemctl("start", self.unit)
        wait_until(self.serving, timeout=60)

    def serving(self) -> bool:
        """The executor answers on both sockets (root is refused as a peer, but gets a reply)."""
        from olo.executor.client import ExecutorUnavailable, request

        try:
            return all(
                request(s, {"op": "pending", "business_id": BIZ}, timeout=5)["code"]
                == "peer_refused"
                for s in (self.biz.sock, self.biz.op_sock)
            )
        except (ExecutorUnavailable, FileNotFoundError):
            return False

    def systemctl(self, *args: str) -> str:
        r = run(["systemctl", *args])
        assert r.returncode == 0, (args, r.stderr)
        return r.stdout

    def show(self, prop: str) -> str:
        return self.systemctl("show", "-p", prop, "--value", self.unit).strip()

    def journal(self) -> str:
        return run(["journalctl", "-u", self.unit, "--no-pager", "-o", "cat"]).stdout

    def close(self) -> None:
        run(["systemctl", "stop", self.unit])
        self.unit_file.unlink(missing_ok=True)
        run(["systemctl", "daemon-reload"])
        run(["systemctl", "reset-failed", self.unit])

    # ── the operator ─────────────────────────────────────────────────────
    def operator(
        self,
        *args: str,
        answer: Optional[str] = None,
        prompt: bytes = PASSPHRASE_PROMPT,
    ) -> tuple[int, str]:
        """The installed ``olo-operator`` as the operator's user on a pseudo-terminal; *answer*
        is typed at *prompt* (the passphrase prompt)."""
        return self.pty(
            [*setpriv(self.biz.operator), self.biz.operator_cmd, *args],
            {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TERM": "dumb", "HOME": "/"},
            answer,
            prompt,
        )

    @staticmethod
    def pty(
        argv: list[str],
        environ: dict,
        answer: Optional[str],
        prompt: bytes = PASSPHRASE_PROMPT,
    ) -> tuple[int, str]:
        master, slave = os.openpty()
        proc = subprocess.Popen(
            argv,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=environ,
            start_new_session=True,
        )
        os.close(slave)
        out, typed, deadline = b"", False, time.monotonic() + 180
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 0.5)
            if ready:
                try:
                    chunk = os.read(master, 65536)
                except OSError:  # EIO: the child closed the terminal
                    break
                if not chunk:
                    break
                out += chunk
                if answer is not None and not typed and prompt in out:
                    os.write(master, answer.encode() + b"\n")
                    typed = True
            elif proc.poll() is not None:
                break
        proc.wait(timeout=30)
        os.close(master)
        return proc.returncode, out.decode("utf-8", "replace").replace("\r\n", "\n")

    def operator_piped(self, *args: str, stdin: str) -> subprocess.CompletedProcess:
        return run(
            [*setpriv(self.biz.operator), self.biz.operator_cmd, *args],
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            input=stdin,
        )

    # ── the business agent ───────────────────────────────────────────────
    def agent_cli(self, *args: str) -> tuple[int, str]:
        """``hermes olo actions ...`` as the business agent's user."""
        from tests.olo.identities import HERMES

        r = run(
            [*setpriv(self.biz.agent), HERMES, "olo", "actions", *args],
            env=env(self.biz.agent_home),
        )
        return r.returncode, r.stdout + r.stderr


def rig_fixture() -> Iterator[Rig]:
    """The rig for one test module: users, ledger, executor service, agent home; removed
    afterwards."""
    # Not under /tmp: the unit's PrivateTmp would hide it from the service.
    base = Path("/var/lib") / f"olo-actions-test-{secrets.token_hex(3)}"
    base.mkdir(mode=0o755)
    users, groups = roles("x")
    try:
        with identities(users, groups) as ids:
            biz = Business(base, ids, "x", BIZ)
            with pytest.MonkeyPatch.context() as mp:
                with biz.fresh_ledger(mp):
                    pass
            biz.provision()
            biz.enroll(OPERATOR, PASSPHRASE)
            r = Rig(base, biz)
            try:  # the service stops before its users are deleted
                r.start()
                biz.link_agent()
                yield r
            finally:
                r.close()
    finally:
        shutil.rmtree(base, ignore_errors=True)


def ledger_fixture(rig: Rig, monkeypatch) -> Iterator[Business]:
    """A fresh ledger for the test (ORD-2 has a pending customer reschedule), its loopback
    Hindsight serving the agent's recall until the end."""
    with rig.biz.fresh_ledger(monkeypatch):
        yield rig.biz


def agent_proposes(rig: Rig, body: str = BODY, customer: Optional[str] = None) -> dict:
    """The business agent, on a scripted model, reads the customer and proposes the reply."""
    from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall
    from tests.olo.live_agent import turn

    biz = rig.biz
    script = [
        ToolCall(
            "olo_customer_context",
            {"customer": customer or turn.ALICE, "question": "ORD-2 delivery"},
        ),
        ToolCall(
            "olo_propose_reply",
            {"commitment_id": biz.ord2(), "subject": SUBJECT, "body": body},
        ),
        Text("I proposed a reply; it waits for the operator's approval."),
    ]
    with FakeLLMServer(script, api_key="sk-offline") as llm:
        r = run(
            [
                *setpriv(biz.agent),
                sys.executable,
                "-c",
                AGENT,
                llm.base_url,
                f"s-{secrets.token_hex(3)}",
                "Alice asked to move ORD-2. Draft a reply.",
            ],
            env=env(biz.agent_home),
        )
        assert r.returncode == 0, r.stderr[-3000:]
        requests = llm.main_requests()
    assert requests, r.stdout[-3000:] + r.stderr[-3000:]
    offered = {t["function"]["name"] for t in requests[0].get("tools") or []}
    assert offered == {"olo_customer_context", "olo_propose_reply"}
    results = [
        json.loads(m["content"])
        for m in requests[-1]["messages"]
        if m["role"] == "tool"
    ]
    brief = next(r for r in results if "customer" in r)
    # The agent read the ledger it cannot write, and recalled the business's Hindsight.
    assert (
        brief["identity"]["status"] == "verified" and brief["memory"]["status"] == "ok"
    )
    return next(r for r in results if "request_id" in r)


def no_passphrase_anywhere(rig: Rig, *outputs: str) -> None:
    needle = PASSPHRASE.encode()
    for text in outputs:
        assert PASSPHRASE not in text
    assert needle not in rig.journal().encode()
    biz = rig.biz
    for path in [
        *biz.root.rglob("*"),
        *biz.agent_home.rglob("*"),
        *biz.owner_home.rglob("*"),
    ]:
        if path.is_file() and not path.is_socket():
            assert needle not in path.read_bytes(), path


def kill_and_wait_for_restart(rig: Rig) -> None:
    pid, restarts = rig.show("MainPID"), int(rig.show("NRestarts"))
    rig.systemctl("kill", "--signal=SIGKILL", "--kill-who=main", rig.unit)
    wait_until(
        lambda: (
            int(rig.show("NRestarts")) > restarts
            and rig.show("ActiveState") == "active"
            and rig.show("MainPID") not in ("0", pid)
        ),
        timeout=60,
    )
    wait_until(rig.serving, timeout=60)
