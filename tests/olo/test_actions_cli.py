"""``hermes olo actions`` against an in-process executor (M4 batch 3): outcomes that need no root.

The executor here runs in a thread under the test's own uid, so this module
is not evidence of OS isolation (that is test_operator_actions.py and
test_executor_isolation.py, under real identities).  It covers what the
operator is told: an expired approval, invisible characters in a draft, an
approval computed over altered bytes, and an executor that is not a
separate identity.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator

import pytest

from tests.olo.live_agent import turn
from tests.waiting import wait_until

pytestmark = pytest.mark.platforms("linux")

PASS = "operator-passphrase-for-tests"


@pytest.fixture()
def home(tmp_path, monkeypatch) -> Iterator[Path]:
    from hermes_cli import plugins

    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(h))
    plugins._reset_plugin_managers_for_tests()
    with turn.business(h):
        pass
    plugins._reset_plugin_managers_for_tests()
    yield h


@pytest.fixture()
def executor(tmp_path, home) -> Iterator[Path]:
    """An executor for the business serving this uid, approvals valid for one second."""
    from olo.executor import server, store

    root = tmp_path / "exec"
    (root / "state" / "outbox").mkdir(parents=True)
    # The runner's tmp_path is too long for an AF_UNIX socket path (about 108 bytes).
    run = Path(tempfile.mkdtemp(prefix="olo-sock-"))
    cfg = server.Config(
        business_id=turn.BIZ,
        allowed_uids=frozenset({os.getuid()}),
        socket=run / "executor.sock",
        store=root / "state" / "exec.db",
        outbox=root / "state" / "outbox",
        credential=None,
        approval_ttl=timedelta(seconds=1),
    )
    enrol = store.connect(cfg.store)
    store.enroll(enrol, turn.BIZ, "ops", PASS)
    enrol.close()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(cfg.socket))
    listener.listen(4)
    listener.settimeout(0.2)
    stop = threading.Event()

    def loop() -> None:
        ex = server.Executor(cfg)
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            with conn:
                conn.settimeout(10)
                reply = ex.handle(server._read_frame(conn), server._peer_uid(conn))
                conn.sendall(json.dumps(reply).encode() + b"\n")

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    (home / "olo" / "executor.json").write_text(json.dumps({"socket": str(cfg.socket)}))
    yield root
    stop.set()
    t.join(timeout=10)
    listener.close()
    shutil.rmtree(run, ignore_errors=True)


def _cli(*argv: str) -> None:
    from olo.hermes_plugin.cli import handler, setup_parser

    parser = argparse.ArgumentParser()
    setup_parser(parser)
    handler(parser.parse_args(["actions", *argv]))


def _conn(home: Path) -> sqlite3.Connection:
    from olo.store import connect

    return connect(home / "olo" / "olo.db")


def _ord2(conn: sqlite3.Connection) -> str:
    return conn.execute(
        "SELECT id FROM commitments WHERE business_key='ORD-2'"
    ).fetchone()[0]


def test_an_approval_that_expires_before_execution_is_reported_as_expired(
    home, executor, capsys
) -> None:
    from olo import actions

    conn = _conn(home)
    rid = actions.propose(conn, _ord2(conn), subject="Re: ORD-2", body="Fine.")[
        "request_id"
    ]
    rv = actions.review(conn, rid)
    until = datetime.fromisoformat(actions.approve(conn, rv, "ops", PASS)["expires_at"])
    wait_until(lambda: datetime.now(until.tzinfo) > until, timeout=30)
    with pytest.raises(SystemExit) as exit_:
        _cli("execute", rid)
    assert exit_.value.code == 1
    assert "EXPIRED: refused: approval expired" in capsys.readouterr().err
    assert not list((executor / "state" / "outbox").iterdir())
    with pytest.raises(SystemExit):
        _cli("execute", rid)  # final: the request is refused, not retried
    assert "NOT APPROVED" in capsys.readouterr().err


def test_invisible_characters_in_a_draft_are_shown_escaped_with_a_warning(
    home, executor, capsys
) -> None:
    from olo import actions

    conn = _conn(home)
    body = "Your new date is confirmed\u200b.\nRefund: \u202e001$\u202c"
    rid = actions.propose(conn, _ord2(conn), subject="Re: ORD-2", body=body)[
        "request_id"
    ]
    _cli("inspect", rid)
    out = capsys.readouterr().out
    assert "  | Your new date is confirmed\\u{200b}." in out
    assert "  | Refund: \\u{202e}001$\\u{202c}" in out
    assert "WARNING     3 invisible or formatting character(s)" in out
    assert "\u202e" not in out


def test_an_approval_computed_over_altered_bytes_is_refused(home, executor) -> None:
    from olo import actions
    from olo.executor.protocol import canonical_json

    conn = _conn(home)
    rid = actions.propose(conn, _ord2(conn), subject="Re: ORD-2", body="Fine.")[
        "request_id"
    ]
    rv = actions.review(conn, rid)
    altered = {**rv.action, "recipient": "mallory@evil.test"}
    forged = dataclasses.replace(
        rv,
        request={**rv.request, "action": altered},
        action_hash=hashlib.sha256(canonical_json(altered).encode()).hexdigest(),
    )
    with pytest.raises(actions.ActionRefused) as refused:
        actions.approve(conn, forged, "ops", PASS)
    assert refused.value.code == "different_action"
    assert actions.review(conn, rid).request["state"] == "proposed"


def test_an_executor_running_as_the_business_user_is_not_connected(
    home, executor
) -> None:
    from olo import actions

    conn = _conn(home)
    with pytest.raises(actions.ActionRefused) as refused:
        actions.connect_executor(
            conn,
            Path(json.loads((home / "olo" / "executor.json").read_text())["socket"]),
        )
    assert refused.value.code == "same_identity"


@pytest.mark.parametrize("reason", ["", "   ", "line one\nBcc: x@y.z", "x" * 501])
def test_a_rejection_reason_is_one_bounded_line(reason: str) -> None:
    from olo.executor import protocol

    frame = {
        "op": "reject",
        "business_id": turn.BIZ,
        "request_id": "req_" + "0" * 32,
        "operator": "ops",
        "passphrase": PASS,
        "reason": reason,
    }
    with pytest.raises(protocol.ProtocolError):
        protocol.parse(json.dumps(frame).encode())
    ok = protocol.parse(json.dumps({**frame, "reason": "tone is wrong"}).encode())
    assert isinstance(ok, protocol.Reject) and ok.reason == "tone is wrong"
