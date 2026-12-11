"""The executor's sockets survive what clients do to them (independent audit V2).

Before the fix, ``serve`` handled one connection at a time and sent each reply outside its error
handling: a client that left before its reply killed the executor with ``BrokenPipeError``, and a
business client that connected and sent nothing held the loop, operator socket included, for ten
seconds per connection.  A request with no newline was processed when the client closed.

The real ``server.serve`` runs in its own process on real Unix sockets, its business and
operator sockets both open to this test's uid (the roles are told apart by socket here; which
uid may use which socket is tested under separate Linux users in test_executor_isolation.py).
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterator

import pytest

from olo.executor.client import request
from tests.olo.test_executor_recovery import BIZ, PASS, ROOT, World
from tests.waiting import wait_until

pytestmark = pytest.mark.platforms("linux")

SERVE = r"""
import dataclasses, os, sys
from pathlib import Path
from olo.executor import config, server
from tests.olo import executor_fixture
executor_fixture.install()
cfg = config.Config.load(Path(sys.argv[1]))
me = frozenset({os.getuid()})
run = Path(sys.argv[2])
cfg = dataclasses.replace(cfg, allowed_uids=me, operator_uids=me,
                          socket=run / "b" / "s", operator_socket=run / "o" / "s")
server.serve(cfg)
"""


class Served:
    def __init__(self, world: World) -> None:
        import os

        from olo.executor import store

        # Both sockets are this test's uid here: the operator decides from it.
        store.enroll(world.ex.db, BIZ, "ops", PASS, uid=os.getuid())
        world.ex.db.close()
        self.world = world
        self.run = Path(tempfile.mkdtemp(prefix="olo-ipc-"))  # AF_UNIX paths are short
        for d in ("b", "o"):
            (self.run / d).mkdir()
        self.business, self.operator = self.run / "b" / "s", self.run / "o" / "s"
        self.log = world.tmp / "serve.log"
        self.proc = subprocess.Popen(
            [sys.executable, "-c", SERVE, str(world.cfg_path), str(self.run)],
            cwd=ROOT,
            stdout=self.log.open("w"),
            stderr=subprocess.STDOUT,
        )
        wait_until(
            lambda: self.operator.exists() or self.proc.poll() is not None, timeout=60
        )
        assert self.proc.poll() is None, self.log.read_text()

    def ask(self, payload: dict, *, operator: bool = True, timeout: float = 30) -> dict:
        sock = self.operator if operator else self.business
        return request(sock, {"business_id": BIZ, **payload}, timeout=timeout)

    def raw(self, operator: bool = False) -> socket.socket:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(str(self.operator if operator else self.business))
        return s

    def alive(self) -> bool:
        return self.proc.poll() is None

    def requests(self) -> int:
        import sqlite3

        with sqlite3.connect(self.world.tmp / "state" / "exec.db") as db:
            return db.execute("SELECT COUNT(*) FROM requests").fetchone()[0]

    def stop(self) -> None:
        self.proc.kill()
        self.proc.wait(timeout=30)
        shutil.rmtree(self.run, ignore_errors=True)


@pytest.fixture()
def served(tmp_path) -> Iterator[Served]:
    s = Served(World(tmp_path))
    yield s
    s.stop()


def _propose(s: Served) -> dict:
    return s.ask(
        {
            "op": "fixture_propose",
            "commitment_id": s.world.commitments[0],
            "subject": "Re: your delivery",
            "body": "Sure.",
        },
        operator=False,
    )


def test_clients_that_leave_before_their_reply_do_not_stop_the_executor(
    served: Served,
) -> None:
    rid = _propose(served)["request_id"]
    frame = (
        json.dumps({"op": "status", "business_id": BIZ, "request_id": rid}).encode()
        + b"\n"
    )
    for _ in range(6):  # more than systemd's default start limit (5 in 10 s)
        s = served.raw(operator=True)
        s.sendall(frame)
        s.close()  # gone before the executor has read the ledger and answered
    # Accepted after the six (one listening queue): answered only if the executor survived them.
    assert served.ask({"op": "status", "request_id": rid})["state"] == "proposed"
    assert served.alive(), served.log.read_text()


def test_a_stalled_business_client_does_not_hold_up_the_operator(
    served: Served,
) -> None:
    rid = _propose(served)["request_id"]
    stalled = [served.raw() for _ in range(3)]
    stalled[0].sendall(b'{"op": "pend')  # part of a request, then nothing
    began = time.monotonic()
    reply = served.ask({"op": "status", "request_id": rid})
    took = time.monotonic() - began
    assert reply["ok"] and took < 3, (
        took
    )  # before: 10 s per stalled connection (20 s here)
    for s in stalled:
        s.close()


def test_many_idle_business_connections_do_not_hold_up_the_operator(
    served: Served,
) -> None:
    rid = _propose(served)["request_id"]
    idle = []
    for _ in range(20):
        try:
            idle.append(served.raw())
        except OSError:
            break  # the backlog is full: refused at connect, which is the point
    began = time.monotonic()
    assert served.ask({"op": "status", "request_id": rid})["ok"]
    assert time.monotonic() - began < 3  # before: 10 s per idle connection ahead of it
    for s in idle:
        s.close()
    assert served.alive()


def test_a_request_without_its_newline_is_not_acted_on(served: Served) -> None:
    before = served.requests()
    s = served.raw()
    s.sendall(
        json.dumps(
            {
                "op": "fixture_propose",
                "business_id": BIZ,
                "commitment_id": served.world.commitments[0],
                "subject": "s",
                "body": "b",
            }
        ).encode()
    )  # complete JSON, no newline
    s.shutdown(socket.SHUT_WR)
    s.settimeout(10)
    answer = s.recv(65536)
    s.close()
    assert (
        answer == b"" and served.requests() == before
    )  # before: a proposal was created


def test_an_oversized_or_malformed_request_is_refused_and_the_executor_goes_on(
    served: Served,
) -> None:
    s = served.raw()
    s.sendall(b"a" * (70 * 1024))
    s.settimeout(10)
    reply = json.loads(s.recv(65536))
    s.close()
    assert reply["code"] == "bad_request" and "too large" in reply["error"]
    for junk in (b"\xff\xfe\n", b"[1, 2]\n", b"{}\n"):
        s = served.raw()
        s.sendall(junk)
        s.settimeout(10)
        assert json.loads(s.recv(65536))["code"] == "bad_request"
        s.close()
    assert served.alive() and _propose(served)["ok"]


def test_an_operator_who_loses_the_reply_to_execute_gets_the_outcome_on_reconnecting(
    served: Served,
) -> None:
    p = _propose(served)
    rid = p["request_id"]
    assert served.ask(
        {
            "op": "approve",
            "request_id": rid,
            "action_hash": p["action_hash"],
            "operator": "ops",
            "passphrase": PASS,
        }
    )["ok"]
    s = served.raw(operator=True)
    s.sendall(
        json.dumps({"op": "execute", "business_id": BIZ, "request_id": rid}).encode()
        + b"\n"
    )
    s.close()  # the reply is lost
    wait_until(
        lambda: served.ask({"op": "status", "request_id": rid})["state"] == "executed",
        timeout=30,
    )
    again = served.ask({"op": "execute", "request_id": rid})
    assert again["ok"] and again["duplicate"] and again["draft_id"] == f"local:{rid}"
    assert len(served.world.drafts()) == 1 and served.alive()


def test_the_executor_settles_a_claimed_request_when_it_starts(tmp_path) -> None:
    """Killed after writing the draft, before recording it: the service's next start records it
    (recovered), with the approval expired meanwhile."""
    world = World(tmp_path)
    rid, digest = world.approved()
    assert world.crash(rid, "recorded") == 70
    world.expire(rid)
    s = Served(world)
    try:
        wait_until(lambda: "serving the business" in s.log.read_text(), timeout=30)
        assert "reconciled at start: {'swept': 0, 'recovered': 1}" in s.log.read_text()
        st = s.ask({"op": "status", "request_id": rid})
        assert st["state"] == "executed" and st["result"] == f"local:{rid}"
        assert world.valid(rid, digest) and len(world.drafts()) == 1
    finally:
        s.stop()


def test_an_unexpected_error_in_one_request_is_contained_and_logged(caplog) -> None:
    import threading

    from olo.executor import server

    class Failing:
        def begin(self, frame: bytes, peer_uid: int, role: str) -> dict:
            raise RuntimeError("a bug in one request")

    run = Path(tempfile.mkdtemp(prefix="olo-ipc-"))
    sock = run / "s"
    stop = threading.Event()
    loop = threading.Thread(
        target=server.Server(Failing(), {server._listen(sock): server.OPERATOR}).run,
        args=(stop.is_set,),
        daemon=True,
    )
    loop.start()
    try:
        for _ in range(3):
            reply = request(sock, {"op": "pending", "business_id": BIZ}, timeout=30)
            assert reply["code"] == "internal_error" and "status" in reply["error"]
        assert loop.is_alive()
        assert "a bug in one request" in caplog.text and "Traceback" in caplog.text
    finally:
        stop.set()
        loop.join(timeout=30)
        shutil.rmtree(run, ignore_errors=True)
