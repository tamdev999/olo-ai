"""Shared rig for the operator-workflow tests (M4 batch 3): real OS identities, the executor
under systemd.  Used by test_operator_actions.py, test_operator_decisions.py and
test_operator_service.py; each module builds its own rig, so each stays within the runner's
per-file time limit.

Two throwaway system users: the business's (it runs the Hermes agent and
``hermes olo``) and the executor's.  The executor is provisioned by
``olo.executor.install`` and runs as a systemd service from the unit
``install.systemd_unit`` generates, installed under ``/run/systemd/system``
(runtime only: gone at reboot, removed after the module).  Everything on the
business side runs in a separate process switched to the business's user
with ``setpriv``: the agent (the real ``AIAgent`` against a scripted
loopback model, so no paid inference) proposes the reply, and the operator
works through the real ``hermes`` executable on a pseudo-terminal, typing
the passphrase at its prompt.  Drafts go to the executor's local outbox; no
Gmail write exists.

Needs root, Linux and a running systemd (the WSL test host); skipped
elsewhere, and none of this is evidence there.
"""

from __future__ import annotations

import json
import os
import pwd
import secrets
import select
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

import pytest

from tests.olo.test_executor_isolation import _chown_tree, _run
from tests.waiting import wait_until


def _systemd_running() -> bool:
    if os.name != "posix" or os.geteuid() != 0 or shutil.which("systemctl") is None:
        return False
    state = _run(["systemctl", "is-system-running"]).stdout.strip()
    return state in ("running", "degraded")


#: Skips a module on hosts without root and a running systemd (beside its platforms marker).
NEEDS_SYSTEMD = pytest.mark.skipif(
    not _systemd_running(),
    reason="creates OS users and a systemd service: needs root and systemd (the WSL test host)",
)

REPO = Path(__file__).resolve().parents[2]
HERMES = str(Path(sys.executable).parent / "hermes")
BIZ = "agentturn"
OPERATOR, PASSPHRASE = "ops", "the-operators-passphrase-for-tests"
PLACEHOLDER = {
    "note": "test placeholder, not a credential",
    "token": "not-a-real-token",
}
SUBJECT = "Re: your delivery ORD-2"
BODY = "Hello Alice,\n\nThe new delivery date works for us. We will confirm it shortly.\n\nThe team"

CLIENT = """
import json, sys
from pathlib import Path
from olo.executor.client import ExecutorUnavailable, request
print(json.dumps(request(Path(sys.argv[1]), json.loads(sys.argv[2]))))
"""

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


def _env(home: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "HERMES_HOME": str(home),
        "LANG": "C.UTF-8",
        "TERM": "dumb",
        "PYTHONPATH": str(REPO),
    }


def _setpriv(user: pwd.struct_passwd) -> list[str]:
    return [
        "setpriv",
        f"--reuid={user.pw_uid}",
        f"--regid={user.pw_gid}",
        "--init-groups",
    ]


class Rig:
    """One business user, one executor user, the executor under systemd."""

    def __init__(
        self, base: Path, biz: pwd.struct_passwd, exe: pwd.struct_passwd
    ) -> None:
        from olo.executor import install

        self.base, self.biz, self.exe = base, biz, exe
        self.root = base / "executor"
        self.cfg = install.provision(
            self.root,
            BIZ,
            exec_user=exe.pw_name,
            business_user=biz.pw_name,
            outbox=True,
        )
        cred = self.root / "credentials" / "gmail_compose.json"
        cred.write_text(json.dumps(PLACEHOLDER), encoding="utf-8")
        os.chown(cred, exe.pw_uid, exe.pw_gid)
        cred.chmod(0o600)
        enrol = _run(
            [
                *_setpriv(exe),
                *install.launch_argv(self.root, "enroll", str(self.cfg), OPERATOR),
            ],
            input=PASSPHRASE + "\n",
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        )
        assert enrol.returncode == 0, enrol.stderr
        self.unit = f"olo-exec-test-{base.name[-6:]}.service"
        self.unit_file = Path("/run/systemd/system") / self.unit

    def start(self) -> None:
        from olo.executor import install

        self.unit_file.write_text(
            install.systemd_unit(
                self.root, BIZ, self.exe.pw_name, python=sys.executable
            ),
            encoding="utf-8",
        )
        self.systemctl("daemon-reload")
        self.systemctl("start", self.unit)
        wait_until(self.serving, timeout=60)

    def serving(self) -> bool:
        """The executor answers (root is refused as a peer, but gets a reply)."""
        from olo.executor.client import ExecutorUnavailable, request

        try:
            return (
                request(self.sock, {"op": "pending", "business_id": BIZ}, timeout=5)[
                    "code"
                ]
                == "peer_refused"
            )
        except (ExecutorUnavailable, FileNotFoundError):
            return False

    @property
    def sock(self) -> Path:
        return self.root / "run" / "executor.sock"

    def systemctl(self, *args: str) -> str:
        r = _run(["systemctl", *args])
        assert r.returncode == 0, (args, r.stderr)
        return r.stdout

    def show(self, prop: str) -> str:
        return self.systemctl("show", "-p", prop, "--value", self.unit).strip()

    def journal(self) -> str:
        return _run(["journalctl", "-u", self.unit, "--no-pager", "-o", "cat"]).stdout

    def outbox(self) -> list[Path]:
        return sorted((self.root / "state" / "outbox").glob("*.json"))

    def exec_db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.root / "state" / "exec.db", timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def close(self) -> None:
        _run(["systemctl", "stop", self.unit])
        self.unit_file.unlink(missing_ok=True)
        _run(["systemctl", "daemon-reload"])
        _run(["systemctl", "reset-failed", self.unit])

    # ── the business side ────────────────────────────────────────────────
    def py(self, home: Path, code: str, *args: str) -> object:
        r = _run(
            [*_setpriv(self.biz), sys.executable, "-c", code, *args], env=_env(home)
        )
        assert r.returncode == 0, r.stderr[-3000:]
        return json.loads(r.stdout.strip().splitlines()[-1])

    def raw(self, home: Path, payload: dict) -> dict:
        """A request straight to the socket, as any process of the business's user could send."""
        return self.py(
            home, CLIENT, str(self.sock), json.dumps({**payload, "business_id": BIZ})
        )  # type: ignore[return-value]

    def hermes(
        self, home: Path, *args: str, stdin: Optional[str] = None
    ) -> subprocess.CompletedProcess:
        return _run([*_setpriv(self.biz), HERMES, *args], env=_env(home), input=stdin)

    def cli(
        self, home: Path, *args: str, answer: Optional[str] = None
    ) -> tuple[int, str]:
        """``hermes olo actions ...`` on a pseudo-terminal; *answer* is typed at the passphrase prompt."""
        master, slave = os.openpty()
        proc = subprocess.Popen(
            [*_setpriv(self.biz), HERMES, "olo", "actions", *args],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=_env(home),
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
                if (
                    answer is not None
                    and not typed
                    and b"Passphrase for operator" in out
                ):
                    os.write(master, answer.encode() + b"\n")
                    typed = True
            elif proc.poll() is not None:
                break
        proc.wait(timeout=30)
        os.close(master)
        return proc.returncode, out.decode("utf-8", "replace").replace("\r\n", "\n")


@contextmanager
def _users() -> Iterator[tuple[pwd.struct_passwd, pwd.struct_passwd]]:
    tag = secrets.token_hex(3)
    names = (f"olot{tag}b", f"olot{tag}e")
    try:
        for n in names:
            r = _run(
                [
                    "useradd",
                    "--system",
                    "--user-group",
                    "--no-create-home",
                    "--shell",
                    "/usr/sbin/nologin",
                    n,
                ]
            )
            assert r.returncode == 0, r.stderr
        yield pwd.getpwnam(names[0]), pwd.getpwnam(names[1])
    finally:
        for n in names:
            _run(["userdel", n])
            _run(["groupdel", n])


def rig_fixture() -> Iterator[Rig]:
    """The rig for one test module: users, executor service; removed afterwards."""
    # Not under /tmp: the unit's PrivateTmp would hide it from the service.
    base = Path("/var/lib") / f"olo-actions-test-{secrets.token_hex(3)}"
    base.mkdir(mode=0o755)
    try:
        with _users() as (biz, exe):
            r = Rig(base, biz, exe)
            try:  # the service stops before its user is deleted
                r.start()
                yield r
            finally:
                r.close()
    finally:
        shutil.rmtree(base, ignore_errors=True)


def home_fixture(rig: Rig, monkeypatch) -> Iterator[Path]:
    """A fresh business (ORD-2 has a pending customer reschedule), owned by the business's user,
    with the agent restricted and the executor connected through the CLI."""
    from hermes_cli import plugins
    from tests.olo.live_agent import turn

    h = rig.base / f"home_{secrets.token_hex(3)}"
    h.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(h))
    plugins._reset_plugin_managers_for_tests()
    with turn.business(
        h
    ):  # its loopback Hindsight serves the agent's recall during the test
        plugins._reset_plugin_managers_for_tests()
        _chown_tree(h, rig.biz)
        h.chmod(0o700)
        applied = rig.hermes(h, "olo", "agent-profile", "--apply")
        assert applied.returncode == 0, applied.stdout + applied.stderr
        rc, out = rig.cli(h, "connect", "--socket", str(rig.sock))
        assert rc == 0 and "Executor connected" in out, out
        yield h


def ord2(home: Path) -> str:
    with sqlite3.connect(home / "olo" / "olo.db") as db:
        return db.execute(
            "SELECT id FROM commitments WHERE business_key='ORD-2'"
        ).fetchone()[0]


def agent_proposes(rig: Rig, home: Path, body: str = BODY) -> dict:
    """The business agent, on a scripted model, reads the customer and proposes the reply."""
    from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall
    from tests.olo.live_agent import turn

    script = [
        ToolCall(
            "olo_customer_context",
            {"customer": turn.ALICE, "question": "ORD-2 delivery"},
        ),
        ToolCall(
            "olo_propose_reply",
            {"commitment_id": ord2(home), "subject": SUBJECT, "body": body},
        ),
        Text("I proposed a reply; it waits for the operator's approval."),
    ]
    with FakeLLMServer(script, api_key="sk-offline") as llm:
        r = _run(
            [
                *_setpriv(rig.biz),
                sys.executable,
                "-c",
                AGENT,
                llm.base_url,
                f"s-{secrets.token_hex(3)}",
                "Alice asked to move ORD-2. Draft a reply.",
            ],
            env=_env(home),
        )
        assert r.returncode == 0, r.stderr[-3000:]
        requests = llm.main_requests()
    offered = {t["function"]["name"] for t in requests[0].get("tools") or []}
    assert offered == {"olo_customer_context", "olo_propose_reply"}
    result = next(
        m["content"]
        for m in requests[-1]["messages"]
        if m["role"] == "tool" and "request_id" in str(m.get("content"))
    )
    return json.loads(result)


def no_passphrase_anywhere(rig: Rig, home: Path, *outputs: str) -> None:
    needle = PASSPHRASE.encode()
    for text in outputs:
        assert PASSPHRASE not in text
    assert needle not in rig.journal().encode()
    for path in [*rig.root.rglob("*"), *home.rglob("*")]:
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
