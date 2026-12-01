"""The executor boundary under real OS identities (M4 batch 2).

Four throwaway system users are created for the module: two businesses' users
(the identity that runs the Hermes agent, ingestion and ``hermes olo``) and
one executor user per business.  Each executor is provisioned by
``olo.executor.install`` (root-owned code copy, private state and credential
directories, a socket directory only its business's group can enter) and
runs as its own user with ``python -I``.  Every business-side action runs in
a separate process switched to the business's user with ``setpriv``: what
the kernel allows is what is tested.  The business is built by the real
worker (``tests.olo.live_agent.turn``); its order ORD-2 has a pending
customer reschedule.  No Gmail write exists: drafts go to the executor's
local outbox.  The credential file holds a non-secret placeholder.

Needs root (to create users and switch identities); on a host without root
the module is skipped, and none of this is evidence there.
"""

from __future__ import annotations

import json
import os
import pwd
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

import pytest

from tests.waiting import wait_until

pytestmark = [
    pytest.mark.platforms("linux"),
    pytest.mark.skipif(
        os.name != "posix" or os.geteuid() != 0,
        reason="creates OS users and switches identity: needs root (the WSL test host)",
    ),
]

REPO = Path(__file__).resolve().parents[2]
PASS_A, PASS_B = "operator-a-passphrase", "operator-b-passphrase"
PLACEHOLDER = {
    "note": "test placeholder, not a credential",
    "token": "not-a-real-token",
}

CLIENT = """
import json, sys
from pathlib import Path
from olo.executor.client import ExecutorUnavailable, request
try:
    print(json.dumps(request(Path(sys.argv[1]), json.loads(sys.argv[2]))))
except ExecutorUnavailable as exc:
    print(json.dumps({"unavailable": str(exc)}))
"""

LEDGER = """
import json, sys
from datetime import UTC, datetime
from pathlib import Path
from olo.draft_action import draft_proposal, ledger_basis
from olo.ledger import LedgerEvent, apply_to_commitment, get_current_state
from olo.store import connect
conn = connect(Path(sys.argv[1]) / "olo" / "olo.db")
cid = conn.execute("SELECT id FROM commitments WHERE business_key='ORD-2'").fetchone()[0]
if sys.argv[2] == "propose":
    print(json.dumps(draft_proposal(conn, cid, subject="Re: ORD-2", body="Thank you, the new date works.",
                                    thread_id="")))
elif sys.argv[2] == "basis":
    print(json.dumps(ledger_basis(conn, cid)))
elif sys.argv[2] == "confirm":
    s = get_current_state(conn, cid)
    now = datetime.now(UTC).isoformat()
    ev = LedgerEvent(event_type=s["event_type"], contact_id=s["contact_id"], business_key="ORD-2",
                     source_doc_id="sig:isolation-test", source_kind="email.sent", occurred_at=now,
                     actor_role="business", action="confirm_change", confirmed_date=s["pending_proposed_date"],
                     prior_confirmed_date=s["scheduled_date"])
    print(json.dumps(apply_to_commitment(conn, ev, cid, recorded_at=now).outcome))
"""

PROBE = """
import json, os, sys
from pathlib import Path
out = {}
for p in sys.argv[1:]:
    try:
        if os.path.isdir(p):
            os.listdir(p)
        elif p.endswith(".py"):
            open(p, "a").close()
        else:
            open(p).read()
        out[p] = "ok"
    except OSError as exc:
        out[p] = type(exc).__name__
print(json.dumps(out))
"""

HERMES_READ = """
import json, sys
from hermes_cli import plugins
import model_tools
plugins.discover_plugins()
print(model_tools.handle_function_call("read_file", {"path": sys.argv[1]}))
"""


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, check=False, **kw)


def _as(
    user: pwd.struct_passwd, argv: list[str], home: Path, stdin: str | None = None
) -> subprocess.CompletedProcess:
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "HERMES_HOME": str(home),
        "LANG": "C.UTF-8",
        "PYTHONPATH": str(REPO),
    }
    return _run(
        [
            "setpriv",
            f"--reuid={user.pw_uid}",
            f"--regid={user.pw_gid}",
            "--init-groups",
            *argv,
        ],
        env=env,
        input=stdin,
    )


def _py(user: pwd.struct_passwd, code: str, home: Path, *args: str) -> object:
    r = _as(user, [sys.executable, "-c", code, *args], home)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


@contextmanager
def _users() -> Iterator[dict[str, pwd.struct_passwd]]:
    tag = secrets.token_hex(3)
    names = {k: f"olot{tag}{k}" for k in ("ba", "bb", "ea", "eb")}
    try:
        for n in names.values():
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
        yield {k: pwd.getpwnam(n) for k, n in names.items()}
    finally:
        for n in names.values():
            _run(["userdel", n])
            _run(["groupdel", n])


def _chown_tree(root: Path, user: pwd.struct_passwd) -> None:
    for p in [root, *root.rglob("*")]:
        os.lchown(p, user.pw_uid, user.pw_gid)


class World:
    """Two businesses, their executors, and the helpers to act as each identity."""

    def __init__(self, base: Path, users: dict[str, pwd.struct_passwd]) -> None:
        from olo.executor import install

        self.base, self.u = base, users
        self.home_b = base / "home_b"
        self.home_b.mkdir()
        _chown_tree(self.home_b, users["bb"])
        self.home_b.chmod(0o700)
        self.roots = {"a": base / "exec_a", "b": base / "exec_b"}
        self.cfg = {
            "a": install.provision(
                self.roots["a"],
                "agentturn",
                exec_user=users["ea"].pw_name,
                business_user=users["ba"].pw_name,
                outbox=True,
            ),
            "b": install.provision(
                self.roots["b"],
                "bizb",
                exec_user=users["eb"].pw_name,
                business_user=users["bb"].pw_name,
                outbox=True,
                approval_ttl_seconds=1,
            ),
        }
        cred = self.roots["a"] / "credentials" / "gmail_compose.json"
        cred.write_text(json.dumps(PLACEHOLDER), encoding="utf-8")
        os.chown(cred, users["ea"].pw_uid, users["ea"].pw_gid)
        cred.chmod(0o600)
        for k, op, pw in (("a", "opa", PASS_A), ("b", "opb", PASS_B)):
            r = _as(
                users["e" + k],
                install.launch_argv(self.roots[k], "enroll", str(self.cfg[k]), op),
                self.roots[k],
                stdin=pw + "\n",
            )
            assert r.returncode == 0, r.stderr
        self.procs: dict[str, subprocess.Popen] = {}
        for k in ("a", "b"):
            self.start(k)

    def sock(self, k: str) -> Path:
        return self.roots[k] / "run" / "executor.sock"

    def start(self, k: str) -> None:
        from olo.executor import install

        if self.sock(k).exists():
            self.sock(k).unlink()
        log = open(self.base / f"exec_{k}.log", "a", encoding="utf-8")
        user = self.u["e" + k]
        self.procs[k] = subprocess.Popen(
            [
                "setpriv",
                f"--reuid={user.pw_uid}",
                f"--regid={user.pw_gid}",
                "--init-groups",
                *install.launch_argv(self.roots[k], "serve", str(self.cfg[k])),
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        )
        wait_until(lambda: self.sock(k).exists(), timeout=30)

    def kill(self, k: str) -> None:
        self.procs[k].send_signal(signal.SIGKILL)
        self.procs[k].wait(timeout=30)

    def stop(self) -> None:
        for p in self.procs.values():
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=30)

    def call(self, who: str, k: str, payload: dict, home: Path) -> dict:
        return _py(self.u[who], CLIENT, home, str(self.sock(k)), json.dumps(payload))  # type: ignore[return-value]

    def exec_db(self, k: str) -> sqlite3.Connection:
        conn = sqlite3.connect(self.roots[k] / "state" / "exec.db", timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def outbox(self, k: str) -> list[Path]:
        return sorted((self.roots[k] / "state" / "outbox").glob("*.json"))


@pytest.fixture(scope="module")
def world() -> Iterator[World]:
    base = Path(tempfile.mkdtemp(prefix="olo-iso-", dir="/tmp"))
    base.chmod(0o755)
    w = None
    try:
        with _users() as users:
            w = World(base, users)
            yield w
            w.stop()
    finally:
        if w is not None:
            w.stop()
        shutil.rmtree(base, ignore_errors=True)


@pytest.fixture()
def home_a(world: World, tmp_path, monkeypatch) -> Path:
    """A fresh business A (agentturn) owned by its OS user."""
    from hermes_cli import plugins
    from tests.olo.live_agent import turn

    home = world.base / f"home_a_{secrets.token_hex(3)}"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    plugins._reset_plugin_managers_for_tests()
    with turn.business(home):
        pass
    plugins._reset_plugin_managers_for_tests()
    _chown_tree(home, world.u["ba"])
    home.chmod(0o700)
    return home


def _approve(
    world: World,
    who: str,
    k: str,
    home: Path,
    reply: dict,
    operator: str,
    passphrase: str,
) -> dict:
    return world.call(
        who,
        k,
        {
            "op": "approve",
            "business_id": reply["action"]["business_id"],
            "request_id": reply["request_id"],
            "action_hash": reply["action_hash"],
            "operator": operator,
            "passphrase": passphrase,
        },
        home,
    )


def _execute(world: World, home: Path, request_id: str, basis: str) -> dict:
    return world.call(
        "ba",
        "a",
        {
            "op": "execute",
            "business_id": "agentturn",
            "request_id": request_id,
            "basis": basis,
        },
        home,
    )


def _proposed(world: World, home: Path) -> dict:
    proposal = _py(world.u["ba"], LEDGER, home, str(home), "propose")
    reply = world.call("ba", "a", proposal, home)  # type: ignore[arg-type]
    assert reply["ok"], reply
    return reply


def _basis(world: World, home: Path) -> str:
    return _py(world.u["ba"], LEDGER, home, str(home), "basis")  # type: ignore[return-value]


def test_the_business_user_cannot_reach_the_executors_secrets(
    world: World, home_a: Path
) -> None:
    root = world.roots["a"]
    targets = [
        root / "credentials" / "gmail_compose.json",
        root / "credentials",
        root / "state" / "exec.db",
        root / "state" / "outbox",
        root / "executor.json",
        root / "code" / "olo" / "executor" / "server.py",
    ]
    seen = _py(world.u["ba"], PROBE, home_a, *map(str, targets))
    assert seen == {str(t): "PermissionError" for t in targets}
    # Hermes's own read_file, run as the business user in a profile without the Olo guard.
    plain = world.base / f"plain_{secrets.token_hex(3)}"
    plain.mkdir()
    _chown_tree(plain, world.u["ba"])
    r = _as(world.u["ba"], [sys.executable, "-c", HERMES_READ, str(targets[0])], plain)
    assert r.returncode == 0, r.stderr[-2000:]
    seen_by_hermes = json.loads(r.stdout.strip().splitlines()[-1])
    assert PLACEHOLDER["token"] not in r.stdout
    assert (
        seen_by_hermes["content"] == "" and seen_by_hermes["error"]
    )  # the 0700 directory hides it
    # Enrolling an operator needs the executor's store: refused to the business user.
    from olo.executor import install

    enrol = _as(
        world.u["ba"],
        install.launch_argv(root, "enroll", str(world.cfg["a"]), "intruder"),
        home_a,
        stdin="intruder-passphrase\n",
    )
    assert enrol.returncode != 0
    with world.exec_db("a") as db:
        assert [r["actor"] for r in db.execute("SELECT actor FROM operators")] == [
            "opa"
        ]


def test_the_executor_refuses_to_run_as_root_or_as_the_business_user(
    world: World, home_a: Path
) -> None:
    from olo.executor import install

    argv = install.launch_argv(world.roots["a"], "serve", str(world.cfg["a"]))
    as_business = _as(
        world.u["ba"], argv, home_a
    )  # cannot even read the executor's configuration
    assert as_business.returncode != 0 and "Permission denied" in as_business.stderr
    # Given the configuration, an executor started under a business uid refuses to serve.
    from olo.executor.server import Config, self_check

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(os, "geteuid", lambda: world.u["ba"].pw_uid)
        assert any(
            "distinct identity" in p for p in self_check(Config.load(world.cfg["a"]))
        )
    as_root = _run(argv, env={"PATH": "/usr/bin:/bin"})
    assert as_root.returncode == 2 and "running as root" in as_root.stderr


def test_an_approved_draft_is_written_once_exactly_as_approved(
    world: World, home_a: Path
) -> None:
    reply = _proposed(world, home_a)
    rid, basis = reply["request_id"], _basis(world, home_a)
    assert (
        reply["action"]["recipient"] == "alice@x.com"
        and reply["action"]["basis"] == basis
    )
    assert _execute(world, home_a, rid, basis)["error"].startswith(
        "refused: not approved"
    )
    assert (
        _approve(world, "ba", "a", home_a, reply, "opa", "wrong-passphrase!")["error"]
        == "refused: operator not authorised"
    )
    forged = {**reply, "action_hash": "0" * 64}
    assert (
        "different action"
        in _approve(world, "ba", "a", home_a, forged, "opa", PASS_A)["error"]
    )
    assert _approve(world, "ba", "a", home_a, reply, "opa", PASS_A)["ok"]
    done = _execute(world, home_a, rid, basis)
    assert done["ok"] and done["draft_id"] == f"local:{rid}" and not done["duplicate"]
    again = _execute(world, home_a, rid, basis)
    assert again["ok"] and again["duplicate"] and again["draft_id"] == done["draft_id"]
    assert (
        "not awaiting approval"
        in _approve(world, "ba", "a", home_a, reply, "opa", PASS_A)["error"]
    )
    written = [p for p in world.outbox("a") if p.stem == rid]
    assert len(written) == 1
    draft = json.loads(written[0].read_text())
    assert (
        draft["sent"] is False
        and {k: draft[k] for k in reply["action"]} == reply["action"]
    )
    status = world.call(
        "ba",
        "a",
        {"op": "status", "business_id": "agentturn", "request_id": rid},
        home_a,
    )
    events = [e["event"] for e in status["history"]]
    assert events[0] == "proposed" and "approval_denied" in events
    assert events[-3:] == [
        "executed",
        "duplicate_execute",
        "refused",
    ]  # the replayed approval
    assert status["approved_by"] == "opa" and status["state"] == "executed"
    with (
        world.exec_db("a") as db,
        pytest.raises(sqlite3.IntegrityError, match="append-only"),
    ):
        db.execute("DELETE FROM events")


def test_a_ledger_change_after_approval_refuses_the_draft(
    world: World, home_a: Path
) -> None:
    reply = _proposed(world, home_a)
    rid, basis = reply["request_id"], _basis(world, home_a)
    assert _approve(world, "ba", "a", home_a, reply, "opa", PASS_A)["ok"]
    assert _py(world.u["ba"], LEDGER, home_a, str(home_a), "confirm") in (
        "applied",
        "updated",
    )
    now = _basis(world, home_a)
    assert now != basis
    refused = _execute(world, home_a, rid, now)
    assert refused["error"] == "refused: ledger changed since approval"
    assert "not approved (state refused" in _execute(world, home_a, rid, basis)["error"]
    assert (
        "not awaiting approval"
        in _approve(world, "ba", "a", home_a, reply, "opa", PASS_A)["error"]
    )
    assert not [p for p in world.outbox("a") if p.stem == rid]


def test_an_expired_approval_is_refused(world: World) -> None:
    proposal = {
        "op": "propose",
        "business_id": "bizb",
        "contact_id": "cid_" + "b" * 20,
        "commitment_id": "11111111-2222-4333-8444-555555555555",
        "basis": "c" * 64,
        "recipient": "bob@y.com",
        "subject": "Re: your request",
        "body": "Noted.",
        "thread_id": "",
    }
    reply = world.call("bb", "b", proposal, world.home_b)
    approved = _approve(world, "bb", "b", world.home_b, reply, "opb", PASS_B)
    assert approved["ok"]
    until = datetime.fromisoformat(approved["expires_at"])
    wait_until(lambda: datetime.now(until.tzinfo) > until, timeout=30)
    late = world.call(
        "bb",
        "b",
        {
            "op": "execute",
            "business_id": "bizb",
            "request_id": reply["request_id"],
            "basis": "c" * 64,
        },
        world.home_b,
    )
    assert late["error"] == "refused: approval expired"
    assert not world.outbox("b")


def test_one_business_cannot_use_another_business_executor_or_operator(
    world: World, home_a: Path
) -> None:
    other = {
        "op": "propose",
        "business_id": "bizb",
        "contact_id": "cid_" + "b" * 20,
        "commitment_id": "11111111-2222-4333-8444-555555555555",
        "basis": "c" * 64,
        "recipient": "bob@y.com",
        "subject": "x",
        "body": "y",
        "thread_id": "",
    }
    assert "Permission denied" in world.call("ba", "b", other, home_a)["unavailable"]
    assert (
        world.call("ba", "a", other, home_a)["error"]
        == "this executor serves another business"
    )
    reply_b = world.call("bb", "b", other, world.home_b)
    assert (
        _approve(world, "bb", "b", world.home_b, reply_b, "opa", PASS_A)["error"]
        == "refused: operator not authorised"
    )
    from olo.executor.client import request

    assert (
        request(
            world.sock("a"),
            {
                "op": "status",
                "business_id": "agentturn",
                "request_id": "req_" + "0" * 32,
            },
        )["error"]
        == "peer not authorised for this business"
    )  # root connects, but is not the business's uid
    with world.exec_db("a") as db:
        events = {r["event"] for r in db.execute("SELECT event FROM events")}
    assert {"cross_business_refused", "peer_refused"} <= events


def test_the_executor_accepts_only_its_closed_request_shapes(
    world: World, home_a: Path
) -> None:
    good = _py(world.u["ba"], LEDGER, home_a, str(home_a), "propose")
    hostile = [
        {"op": "run", "cmd": "id"},
        {**good, "path": "/etc/shadow"},  # type: ignore[dict-item]
        {**good, "body": "hi\x00there"},  # type: ignore[dict-item]
        {**good, "recipient": "alice@x.com, mallory@evil.test"},  # type: ignore[dict-item]
        {**good, "subject": "Re\r\nBcc: mallory@evil.test"},  # type: ignore[dict-item]
        {
            "op": "execute",
            "business_id": "agentturn",
            "request_id": "../../etc/passwd",
            "basis": "0" * 64,
        },
        {**good, "body": "x" * 70_000},  # type: ignore[dict-item]
    ]
    with world.exec_db("a") as db:
        before = db.execute("SELECT COUNT(*) FROM requests").fetchone()[0]
    for payload in hostile:
        reply = world.call("ba", "a", payload, home_a)
        assert not reply["ok"] and reply["error"].startswith("refused"), (
            payload.get("op"),
            reply,
        )
    with world.exec_db("a") as db:
        assert db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == before


def test_an_interrupted_execution_is_completed_without_a_second_draft(
    world: World, home_a: Path
) -> None:
    basis = _basis(world, home_a)
    # Each approved before the next proposal: a proposal supersedes one not yet approved.
    first = _proposed(world, home_a)
    assert _approve(world, "ba", "a", home_a, first, "opa", PASS_A)["ok"]
    second = _proposed(world, home_a)
    assert _approve(world, "ba", "a", home_a, second, "opa", PASS_A)["ok"]
    # The interruption is constructed in the store, not produced by a crash: claimed, nothing
    # written (first); claimed, draft already written but not recorded (second).
    with world.exec_db("a") as db:
        db.execute(
            "UPDATE requests SET state='claimed' WHERE request_id IN (?,?)",
            (first["request_id"], second["request_id"]),
        )
    stray = world.roots["a"] / "state" / "outbox" / f"{second['request_id']}.json"
    stray.write_text(
        json.dumps(
            {
                "idempotency_key": second["request_id"],
                "sent": False,
                "written": "before",
            }
        )
    )
    os.chown(stray, world.u["ea"].pw_uid, world.u["ea"].pw_gid)
    one = _execute(world, home_a, first["request_id"], basis)
    two = _execute(world, home_a, second["request_id"], basis)
    assert one["ok"] and two["ok"]
    assert (
        json.loads(stray.read_text())["written"] == "before"
    )  # adopted, not rewritten
    with world.exec_db("a") as db:
        details = dict(
            db.execute(
                "SELECT request_id, detail FROM events WHERE event='executed'"
                " AND request_id IN (?,?)",
                (first["request_id"], second["request_id"]),
            ).fetchall()
        )
    assert details == {first["request_id"]: "created", second["request_id"]: "adopted"}


def test_a_dead_executor_executes_nothing_and_resumes_from_its_store(
    world: World, home_a: Path
) -> None:
    reply = _proposed(world, home_a)
    basis = _basis(world, home_a)
    assert _approve(world, "ba", "a", home_a, reply, "opa", PASS_A)["ok"]
    world.kill("a")
    try:
        down = _execute(world, home_a, reply["request_id"], basis)
        assert "unavailable" in down
        assert not [p for p in world.outbox("a") if p.stem == reply["request_id"]]
    finally:
        world.start("a")
    up = _execute(world, home_a, reply["request_id"], basis)
    assert up["ok"] and not up["duplicate"]
