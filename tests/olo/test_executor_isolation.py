"""The executor boundary under real OS identities (M4 batches 2 and 4).

Two businesses, each with four throwaway system users (ledger owner, business agent,
executor, operator) and a ledger group, laid out by ``olo.executor.install`` as in
production (``tests/olo/identities.py``).  Each executor runs as its own user with
``python -I`` from its root-owned code copy, reads its business's ledger read-only through
the ledger group, and serves the business agent and the operator on separate sockets.
Every action runs in a separate process switched to its user with ``setpriv``: what the
kernel allows is what is tested.  No Gmail write exists: drafts go to the executor's local
outbox.  The credential file holds a non-secret placeholder.

Needs root (to create users and switch identities); on a host without root the module is
skipped, and none of this is evidence there.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional

import pytest

from tests.olo import executor_fixture
from tests.olo.identities import (
    CLIENT,
    LEDGER,
    PLACEHOLDER,
    PROBE,
    TAMPER,
    Business,
    identities,
    py,
    roles,
    run,
    setpriv,
    stage_fixtures,
)
from tests.waiting import wait_until

pytestmark = [
    pytest.mark.platforms("linux"),
    pytest.mark.skipif(
        os.name != "posix" or os.geteuid() != 0,
        reason="creates OS users and switches identity: needs root (the WSL test host)",
    ),
]

FIXTURE = "tests.olo.executor_fixture"
PASS_A, PASS_B = "operator-a-passphrase", "operator-b-passphrase"
SUBJECT, BODY = "Re: Your delivery ORD-2", "Thank you, the new date works."


class World:
    """Two businesses and their executors, each started as its own user."""

    def __init__(self, base: Path, a: Business, b: Business) -> None:
        self.base, self.a, self.b = base, a, b
        self.procs: dict[str, subprocess.Popen] = {}

    def start(self, biz: Business) -> None:
        for sock in (biz.sock, biz.op_sock):
            if sock.exists():
                sock.unlink()
        log = open(self.base / f"{biz.root.name}.log", "a", encoding="utf-8")
        self.procs[biz.business_id] = subprocess.Popen(
            [*setpriv(biz.exe), *executor_fixture.serve_argv(
                biz.root, biz.cfg, stage_fixtures(self.base / "fixtures", FIXTURE))],
            stdout=log,
            stderr=subprocess.STDOUT,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        )
        wait_until(lambda: biz.sock.exists() and biz.op_sock.exists(), timeout=30)

    def kill(self, biz: Business) -> None:
        self.procs[biz.business_id].send_signal(signal.SIGKILL)
        self.procs[biz.business_id].wait(timeout=30)

    def stop(self) -> None:
        for p in self.procs.values():
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=30)


@pytest.fixture(scope="module")
def world() -> Iterator[World]:
    base = Path(tempfile.mkdtemp(prefix="olo-iso-", dir="/tmp"))
    base.chmod(0o755)
    users_a, group_a = roles("a")
    users_b, group_b = roles("b")
    w = None
    try:
        with identities(users_a + users_b, {**group_a, **group_b}) as ids:
            a = Business(base, ids, "a", "agentturn")
            b = Business(base, ids, "b", "bizb")
            with pytest.MonkeyPatch.context() as mp:
                for biz, ttl in ((a, 900), (b, 1)):
                    with biz.fresh_ledger(mp):
                        pass
                    biz.provision(ttl=ttl)
            a.enroll("opa", PASS_A)
            b.enroll("opb", PASS_B)
            w = World(base, a, b)
            for biz in (a, b):
                w.start(biz)
                biz.link_agent()
            yield w
            w.stop()
    finally:
        if w is not None:
            w.stop()
        shutil.rmtree(base, ignore_errors=True)


@pytest.fixture()
def a(world: World, monkeypatch) -> Iterator[Business]:
    """Business A with a fresh ledger: ord-2's Calendar event awaits the business's response."""
    with world.a.fresh_ledger(monkeypatch):
        yield world.a


@pytest.fixture()
def b(world: World, monkeypatch) -> Iterator[Business]:
    with world.b.fresh_ledger(monkeypatch):
        yield world.b


def _propose(biz: Business) -> dict:
    reply = biz.agent_call(
        {"op": "fixture_propose", "commitment_id": biz.ord2(), "subject": SUBJECT, "body": BODY}
    )
    assert reply["ok"], reply
    return reply


def _approve(biz: Business, reply: dict, operator: str, passphrase: str, **kw) -> dict:
    return biz.operator_call(
        {
            "op": "approve",
            "request_id": reply["request_id"],
            "action_hash": reply["action_hash"],
            "operator": operator,
            "passphrase": passphrase,
        },
        **kw,
    )


def _execute(biz: Business, request_id: str) -> dict:
    return biz.operator_call({"op": "execute", "request_id": request_id})


def test_the_business_agent_can_neither_decide_nor_reach_secrets_nor_write_the_ledger(
    world: World, a: Business
) -> None:
    root = a.root
    secrets_ = [
        root / "credentials" / "gmail_compose.json",
        root / "credentials",
        root / "state" / "exec.db",
        root / "state" / "outbox",
        root / "executor.json",
        root / "op",  # the operator socket's directory
    ]
    trusted_code = [
        root / "code" / "olo" / "executor" / "server.py",
        root / "code" / "olo" / "executor" / "operator.py",
        root / "code" / "olo" / "draft_action.py",
        root / "bin" / "olo-operator",
    ]
    targets = [*secrets_, *trusted_code]
    assert py(a.agent, PROBE, a.agent_home, *map(str, targets)) == {
        str(t): "PermissionError" for t in targets
    }
    # X1 remediation B4: the ledger owner (the worker) reads the executor's non-secret
    # configuration in place, and nothing else here (test_the_worker_reads_the_executors_...).
    assert py(a.owner, PROBE, a.owner_home, *map(str, targets)) == {
        str(t): ("ok" if t == root / "executor.json" else "PermissionError") for t in targets
    }

    # The ledger: readable through the ledger group, writable in no way.
    assert py(a.agent, TAMPER, a.agent_home, str(a.ledger)) == {
        "sql_write": "OperationalError",  # attempt to write a readonly database
        "db_write": "PermissionError",
        "wal_write": "PermissionError",
        "shm_write": "PermissionError",
        "replace": "PermissionError",
        "plant": "PermissionError",
        "read": "ok",
    }

    # Deciding: the business socket refuses every decision, even with the operator's passphrase
    # and the exact hash; the operator socket refuses the agent's uid at the directory.
    reply = _propose(a)
    for payload in (
        {
            "op": "approve",
            "request_id": reply["request_id"],
            "action_hash": reply["action_hash"],
            "operator": "opa",
            "passphrase": PASS_A,
        },
        {
            "op": "reject",
            "request_id": reply["request_id"],
            "operator": "opa",
            "passphrase": PASS_A,
            "reason": "no",
        },
        {"op": "execute", "request_id": reply["request_id"]},
    ):
        refused = a.agent_call(payload)
        assert refused["code"] == "not_permitted", refused
    assert (
        "Permission denied"
        in a.agent_call({"op": "pending"}, sock=a.op_sock)["unavailable"]
    )
    assert a.state(reply["request_id"]) == "proposed"

    # Enrolling an operator needs the executor's store.
    from olo.executor import install

    enrol = run(
        [
            *setpriv(a.agent),
            *install.launch_argv(
                root, "enroll", str(a.cfg), "intruder", a.agent.pw_name
            ),
        ],
        input="intruder-passphrase\n",
        env={"PATH": "/usr/bin:/bin"},
    )
    assert enrol.returncode != 0 and "Permission denied" in enrol.stderr
    with a.exec_db() as db:
        assert [r["actor"] for r in db.execute("SELECT actor FROM operators")] == [
            "opa"
        ]


#: The worker's view of the executor's files (argv: config, credentials, state, outbox, the two
#: socket directories): what it may read, and every write and listing it attempts.
WORKER_VIEW = """
import json, os, sys
cfg, cred, state, outbox, run_dir, op_dir = sys.argv[1:7]
out = {}
def attempt(name, fn):
    try:
        fn()
        out[name] = "ok"
    except OSError as exc:
        out[name] = type(exc).__name__
attempt("read_config", lambda: open(cfg).read())
attempt("append_config", lambda: open(cfg, "a").close())
attempt("replace_config", lambda: os.replace(cfg, cfg + ".x"))
attempt("chmod_config", lambda: os.chmod(cfg, 0o666))
attempt("list_credentials", lambda: os.listdir(cred))
attempt("list_state", lambda: os.listdir(state))
attempt("list_outbox", lambda: os.listdir(outbox))
attempt("list_business_socket_dir", lambda: os.listdir(run_dir))
attempt("list_operator_socket_dir", lambda: os.listdir(op_dir))
from olo.memory.vault import enforced_configuration
c = enforced_configuration(__import__("pathlib").Path(cfg))
out["parsed_business"] = c.business_id
out["groups"] = sorted(os.getgroups())
print(json.dumps(out))
"""


def test_the_worker_reads_the_executors_configuration_and_nothing_else(
    world: World, a: Business
) -> None:
    """X1 remediation B4, under the kernel: the ledger owner reads executor.json through its
    one ACL entry and parses it with the executor's own parser; it cannot modify it, cannot
    list the executor's credentials, state or outbox, cannot reach either socket directory,
    and gained no group (its only group is still its own)."""
    from olo.executor import install

    root = a.root
    st = os.stat(a.cfg)
    assert (st.st_uid, oct(st.st_mode & 0o777)) == (0, "0o640")
    assert install.config_acl(a.cfg) == {
        "users": {a.owner.pw_uid: "r"}, "groups": {}, "mask": "r", "other": ""}
    got = py(a.owner, WORKER_VIEW, a.owner_home, str(a.cfg), str(root / "credentials"),
             str(root / "state"), str(root / "state" / "outbox"), str(root / "run"),
             str(root / "op"))
    assert got == {
        "read_config": "ok", "append_config": "PermissionError",
        "replace_config": "PermissionError", "chmod_config": "PermissionError",
        "list_credentials": "PermissionError", "list_state": "PermissionError",
        "list_outbox": "PermissionError", "list_business_socket_dir": "PermissionError",
        "list_operator_socket_dir": "PermissionError", "parsed_business": a.business_id,
        "groups": [a.owner.pw_gid],
    }
    # Its socket requests are refused as before: it is neither the agent nor an operator.
    for sock in (a.sock, a.op_sock):
        reply = py(a.owner, CLIENT, a.owner_home, str(sock),
                   json.dumps({"business_id": a.business_id, "op": "pending"}))
        assert "Permission denied" in reply["unavailable"], sock
    # The business agent still cannot read the configuration.
    assert py(a.agent, PROBE, a.agent_home, str(a.cfg)) == {str(a.cfg): "PermissionError"}


def test_the_executor_refuses_to_run_as_root_a_client_or_on_a_ledger_a_client_owns(
    world: World, a: Business
) -> None:
    from olo.executor import install

    argv = install.launch_argv(a.root, "serve", str(a.cfg))
    as_agent = run([*setpriv(a.agent), *argv], env={"PATH": "/usr/bin:/bin"})
    assert as_agent.returncode != 0 and "Permission denied" in as_agent.stderr
    as_root = run(argv, env={"PATH": "/usr/bin:/bin"})
    assert as_root.returncode == 2 and "running as root" in as_root.stderr

    # The same configuration pointed at a copy of the ledger the agent owns: refused at start.
    forged_dir = world.base / "forged"
    forged_dir.mkdir(mode=0o755)
    shutil.copyfile(a.ledger, forged_dir / "olo.db")
    os.chown(forged_dir / "olo.db", a.agent.pw_uid, a.agent.pw_gid)
    (forged_dir / "olo.db").chmod(0o644)
    cfg = json.loads(a.cfg.read_text())
    forged_cfg = forged_dir / "executor.json"
    forged_cfg.write_text(json.dumps({**cfg, "ledger": str(forged_dir / "olo.db")}))
    os.chown(forged_cfg, 0, a.exe.pw_gid)
    forged_cfg.chmod(0o640)
    try:
        forged = run(
            [*setpriv(a.exe), *install.launch_argv(a.root, "serve", str(forged_cfg))],
            env={"PATH": "/usr/bin:/bin"},
        )
        assert forged.returncode == 2
        assert "must belong to the ledger owner's own identity" in forged.stderr
    finally:
        shutil.rmtree(forged_dir)


def test_an_approved_draft_is_written_once_exactly_as_approved(
    world: World, a: Business
) -> None:
    reply = _propose(a)
    rid = reply["request_id"]
    # Recipient, customer and fingerprint come from the ledger, read by the executor.
    assert reply["action"]["recipient"] == "alice@x.com"
    assert reply["action"]["basis"] == a.basis()
    assert reply["action"]["subject"] == SUBJECT and reply["action"]["body"] == BODY
    assert _execute(a, rid)["error"].startswith("refused: not approved")
    assert _approve(a, reply, "opa", "wrong-passphrase!")["code"] == "denied"
    assert (
        _approve(a, {**reply, "action_hash": "0" * 64}, "opa", PASS_A)["code"]
        == "different_action"
    )
    assert _approve(a, reply, "opa", PASS_A)["ok"]
    done = _execute(a, rid)
    assert done["ok"] and done["draft_id"] == f"local:{rid}" and not done["duplicate"]
    again = _execute(a, rid)
    assert again["ok"] and again["duplicate"] and again["draft_id"] == done["draft_id"]
    assert _approve(a, reply, "opa", PASS_A)["code"] == "not_awaiting_approval"
    written = [p for p in a.outbox() if p.stem == rid]
    assert len(written) == 1
    draft = json.loads(written[0].read_text())
    assert draft["sent"] is False
    assert {k: draft[k] for k in reply["action"]} == reply["action"]
    status = a.operator_call({"op": "status", "request_id": rid})
    events = [e["event"] for e in status["history"]]
    assert events[0] == "proposed" and "approval_denied" in events
    assert events[-3:] == ["executed", "duplicate_execute", "refused"]
    assert status["approved_by"] == "opa" and status["state"] == "executed"
    import sqlite3

    with a.exec_db() as db, pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("DELETE FROM events")


def test_a_ledger_change_before_approval_refuses_the_approval(
    world: World, a: Business
) -> None:
    reply = _propose(a)
    # The ledger owner records the business's confirmation: a legitimate change.
    assert a.owner_py(LEDGER, str(a.owner_home), "confirm") in ("applied", "updated")
    shown = a.operator_call({"op": "status", "request_id": reply["request_id"]})
    assert not shown["ledger_current"]
    assert shown["context"]["basis"] != reply["action"]["basis"]
    refused = _approve(a, reply, "opa", PASS_A)
    assert refused["code"] == "stale"
    assert a.state(reply["request_id"]) == "refused"  # final
    assert _approve(a, reply, "opa", PASS_A)["code"] == "not_awaiting_approval"
    assert not [p for p in a.outbox() if p.stem == reply["request_id"]]


def test_a_ledger_change_after_approval_refuses_the_draft(
    world: World, a: Business
) -> None:
    reply = _propose(a)
    rid = reply["request_id"]
    assert _approve(a, reply, "opa", PASS_A)["ok"]
    assert a.owner_py(LEDGER, str(a.owner_home), "confirm") in ("applied", "updated")
    refused = _execute(a, rid)
    assert refused["error"] == "refused: ledger changed since approval"
    assert "not approved (state refused" in _execute(a, rid)["error"]
    assert not [p for p in a.outbox() if p.stem == rid]


def test_an_expired_approval_is_refused(world: World, b: Business) -> None:
    reply = _propose(b)
    approved = _approve(b, reply, "opb", PASS_B)
    assert approved["ok"]
    until = datetime.fromisoformat(approved["expires_at"])
    wait_until(lambda: datetime.now(until.tzinfo) > until, timeout=30)
    assert _execute(b, reply["request_id"])["error"] == "refused: approval expired"
    assert _execute(b, reply["request_id"])["code"] == "not_approved"  # final
    assert not [p for p in b.outbox() if p.stem == reply["request_id"]]


def test_one_business_cannot_use_another_business_executor_operator_or_ledger(
    world: World, a: Business, b: Business
) -> None:
    from olo.executor.client import request

    # A's agent: B's sockets are closed to it; naming B on A's socket is refused; B's ledger
    # is unreadable to it.
    assert (
        "Permission denied"
        in a.agent_call({"op": "pending"}, sock=b.sock)["unavailable"]
    )
    other = a.agent_call(
        {
            "op": "fixture_propose",
            "business_id": "bizb",
            "commitment_id": b.ord2(),
            "subject": SUBJECT,
            "body": BODY,
        }
    )
    assert other["code"] == "other_business"
    assert py(a.agent, TAMPER, a.agent_home, str(b.ledger))["read"] in (
        "PermissionError",
        "OperationalError",
    )
    # A's operator: B's operator socket is closed to it, and A's operator name and passphrase
    # mean nothing to B's executor.
    reply_b = _propose(b)
    assert (
        "Permission denied"
        in a.operator_call({"op": "pending", "business_id": "bizb"}, sock=b.op_sock)[
            "unavailable"
        ]
    )
    assert _approve(b, reply_b, "opa", PASS_A)["code"] == "denied"
    # Root connects, but is neither the agent nor an operator.
    for sock in (a.sock, a.op_sock):
        assert (
            request(sock, {"op": "pending", "business_id": "agentturn"})["code"]
            == "peer_refused"
        )
    with a.exec_db() as db:
        events = {r["event"] for r in db.execute("SELECT event FROM events")}
    assert {"cross_business_refused", "peer_refused"} <= events


def test_the_executor_accepts_only_its_closed_request_shapes(
    world: World, a: Business
) -> None:
    good = {
        "op": "fixture_propose",
        "commitment_id": a.ord2(),
        "subject": SUBJECT,
        "body": BODY,
    }
    hostile = [
        {"op": "run", "cmd": "id"},
        {**good, "path": "/etc/shadow"},
        {
            **good,
            "recipient": "mallory@evil.test",
        },  # the recipient comes from the ledger
        {**good, "basis": "0" * 64},  # so does the fingerprint
        {**good, "body": "hi\x00there"},
        {**good, "subject": "Re\r\nBcc: mallory@evil.test"},
        {**good, "body": "x" * 70_000},
        {**good, "commitment_id": "../../etc/passwd"},
    ]
    with a.exec_db() as db:
        before = db.execute("SELECT COUNT(*) FROM requests").fetchone()[0]
    for payload in hostile:
        reply = a.agent_call(payload)
        assert not reply["ok"] and reply["error"].startswith("refused"), (
            payload,
            reply,
        )
    # An execution carries no ledger state: a fingerprint is refused on the operator socket too.
    substituted = a.operator_call(
        {"op": "execute", "request_id": "req_" + "0" * 32, "basis": "0" * 64}
    )
    assert substituted["code"] == "bad_request"
    with a.exec_db() as db:
        assert db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == before


def _claimed(biz: Business) -> dict:
    """An approved request left 'claimed', as an executor killed mid-execution leaves it."""
    reply = _propose(biz)
    assert _approve(biz, reply, "opa", PASS_A)["ok"]
    with biz.exec_db() as db:
        db.execute(
            "UPDATE requests SET state='claimed' WHERE request_id=?",
            (reply["request_id"],),
        )
    return reply


def _draft_in_outbox(biz: Business, reply: dict, data: Optional[bytes] = None) -> Path:
    """The executor's draft of *reply*, written as the executor would have (or *data*)."""
    from olo.executor.outbox import draft_bytes

    path = biz.root / "state" / "outbox" / f"{reply['request_id']}.json"
    path.write_bytes(
        data
        if data is not None
        else draft_bytes(reply["request_id"], reply["action"], reply["action_hash"])
    )
    os.chown(path, biz.exe.pw_uid, biz.exe.pw_gid)
    path.chmod(0o600)
    return path


def test_an_interrupted_execution_is_completed_without_a_second_draft(
    world: World, a: Business
) -> None:
    # The interruption is constructed in the store and the outbox (the crash points themselves
    # are killed for real in test_executor_recovery.py): claimed with no draft (first), with
    # its complete draft (second), with something else under its name (third).  While one is
    # claimed no other request for the commitment is accepted, and each answers a new request
    # from the customer (one draft per ledger state, audit B1).
    first = _claimed(a)
    one = _execute(a, first["request_id"])
    assert one["ok"] and not one["recovered"]
    a.customer_asks_again("2026-12-20")
    second = _claimed(a)
    written = _draft_in_outbox(a, second)
    before = written.read_bytes()
    # Meanwhile the approval expires and the ledger owner legitimately confirms the change:
    # neither undoes a draft that exists.
    with a.exec_db() as db:
        db.execute(
            "UPDATE requests SET expires_at='2020-01-01T00:00:00+00:00' WHERE request_id=?",
            (second["request_id"],),
        )
    assert a.owner_py(LEDGER, str(a.owner_home), "confirm") in ("applied", "updated")
    two = _execute(a, second["request_id"])
    assert two["ok"] and two["recovered"] and written.read_bytes() == before
    a.customer_asks_again("2026-12-21")
    third = _claimed(a)
    junk = _draft_in_outbox(a, third, b'{"idempotency_key": "')
    three = _execute(a, third["request_id"])
    assert three["code"] == "reconciliation_required"
    assert junk.read_bytes() == b'{"idempotency_key": "'
    assert a.state(third["request_id"]) == "reconciliation_required"
    with a.exec_db() as db:
        details = dict(
            db.execute(
                "SELECT request_id, detail FROM events WHERE event='executed'"
                " AND request_id IN (?,?,?)",
                (first["request_id"], second["request_id"], third["request_id"]),
            ).fetchall()
        )
    assert details == {
        first["request_id"]: "created",
        second["request_id"]: "recovered",
    }
    assert len([p for p in a.outbox() if p.stem == second["request_id"]]) == 1


def test_a_killed_executor_records_at_start_the_draft_it_had_written(
    world: World, a: Business
) -> None:
    req = _claimed(a)
    _draft_in_outbox(a, req)
    world.kill(a)
    with a.exec_db() as db:  # the approval expires while it is down
        db.execute(
            "UPDATE requests SET expires_at='2020-01-01T00:00:00+00:00' WHERE request_id=?",
            (req["request_id"],),
        )
    world.start(
        a
    )  # as its own user, from its root-owned code: it settles before serving
    status = a.operator_call({"op": "status", "request_id": req["request_id"]})
    assert (
        status["state"] == "executed"
        and status["result"] == f"local:{req['request_id']}"
    )
    assert [(e["event"], e["detail"]) for e in status["history"]][-1] == (
        "executed",
        "recovered",
    )


def test_a_dead_executor_executes_nothing_and_resumes_from_its_store(
    world: World, a: Business
) -> None:
    reply = _propose(a)
    assert _approve(a, reply, "opa", PASS_A)["ok"]
    world.kill(a)
    try:
        down = _execute(a, reply["request_id"])
        assert "unavailable" in down
        assert not [p for p in a.outbox() if p.stem == reply["request_id"]]
    finally:
        world.start(a)
    up = _execute(a, reply["request_id"])
    assert up["ok"] and not up["duplicate"]
    assert PLACEHOLDER["token"] not in json.dumps(up)
