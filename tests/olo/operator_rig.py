"""Shared rig for the operator-workflow tests (M4 batches 3 and 4): real OS identities, the
executor under systemd.  Used by test_operator_actions.py, test_operator_decisions.py and
test_operator_service.py; each module builds its own rig, so each stays within the runner's
per-file time limit.

One business laid out by ``tests/olo/identities.py``: a ledger owner, a business agent, an
executor and an operator, each its own system user.  The executor is provisioned by
``olo.executor.install`` and runs as a systemd service from the unit
``install.systemd_unit`` generates, installed under ``/run/systemd/system`` (runtime only:
gone at reboot, removed after the module), serving the test-only proposal operation
(``tests.olo.executor_fixture``): a process of the agent's user proposes the reply over the
business socket, as the agent proposes nothing in this phase.  The operator works through the
installed, root-owned ``olo-operator`` command on a pseudo-terminal as the operator's user,
typing the passphrase at its prompt.  Drafts go to the executor's local outbox; no Gmail write exists.

Needs root, Linux and a running systemd (the WSL test host); skipped elsewhere, and none of
this is evidence there.  The checkout may be anywhere, a world-writable Windows mount
included: everything a root-owned interpreter (``olo-boot``) runs comes from root-owned
copies (``identities.stage_source`` for the runtime, ``identities.stage_fixtures`` for a test
fixture), because ``olo-boot`` refuses code from a tree others can write.  That refusal is a
production boundary and is never relaxed for tests.
"""

from __future__ import annotations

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

from tests.olo.identities import (
    Business,
    env,
    identities,
    roles,
    run,
    setpriv,
    stage_fixtures,
)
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

class Rig:
    """One business's four identities, the executor as a systemd service."""

    def __init__(self, base: Path, biz: Business) -> None:
        self.base, self.biz = base, biz
        self.unit = f"olo-exec-test-{base.name[-6:]}.service"
        self.unit_file = Path("/run/systemd/system") / self.unit

    def start(self) -> None:
        self.unit_file.write_text(self.unit_text(), encoding="utf-8")
        self.systemctl("daemon-reload")
        self.systemctl("start", self.unit)
        wait_until(self.serving, timeout=60)

    def unit_text(self) -> str:
        """``install.systemd_unit``, its ``ExecStart`` serving the test-only proposal operations
        (``tests.olo.executor_fixture``) through the boot's ``python -c``."""
        from olo.executor import install
        from tests.olo.executor_fixture import serve_argv

        unit = install.systemd_unit(
            self.biz.root, BIZ, self.biz.exe.pw_name, python=sys.executable
        )
        staged = stage_fixtures(self.base / "fixture", "tests.olo.executor_fixture")
        argv = serve_argv(self.biz.root, self.biz.root / "executor.json", staged)
        lines = [
            "ExecStart=" + " ".join(install._quote(a) for a in argv)
            if line.startswith("ExecStart=")
            else line
            for line in unit.split("\n")
        ]
        return "\n".join(lines)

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
    """A fresh ledger for the test (ord-2's Calendar event awaits the business's response), its
    loopback Hindsight serving the agent's recall until the end."""
    with rig.biz.fresh_ledger(monkeypatch):
        yield rig.biz


def agent_proposes(rig: Rig, body: str = BODY) -> dict:
    """A process of the business agent's user proposes the reply to the customer's email about
    ord-2 over the business socket (the test-only ``fixture_propose``: the business socket proposes
    nothing else in this phase)."""
    biz = rig.biz
    reply = biz.agent_call(
        {"op": "fixture_propose", "commitment_id": biz.ord2(), "subject": SUBJECT, "body": body}
    )
    assert reply.get("ok"), reply
    return reply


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
