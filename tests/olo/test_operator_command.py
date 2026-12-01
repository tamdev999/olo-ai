"""``olo-operator`` and the executor's ledger reads against an in-process executor (M4 batches
3 and 4): outcomes that need no root.

The executor here runs in a thread under the test's own uid and serves both of its sockets to
it, so this module is not evidence of OS isolation (that is test_executor_isolation.py and the
test_operator_*.py modules, under real identities).  It covers what the operator is told (an
expired approval, invisible characters, a changed address), an approval computed over altered
bytes, decisions refused on the business socket, a proposal whose ledger facts come from the
ledger, an unreadable ledger, and an executor that is not a separate identity.
"""

from __future__ import annotations

import json
import os
import select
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


class Executor:
    """The executor in a thread: its business and operator sockets, approvals valid one second."""

    def __init__(self, root: Path, run: Path, ledger: Path) -> None:
        from olo.executor import server, store

        self.root, self.run = root, run
        self.cfg = server.Config(
            business_id=turn.BIZ,
            allowed_uids=frozenset({os.getuid()}),
            operator_uids=frozenset({os.getuid()}),
            socket=run / "business" / "executor.sock",
            operator_socket=run / "op" / "operator.sock",
            ledger=ledger,
            store=root / "state" / "exec.db",
            outbox=root / "state" / "outbox",
            credential=None,
            approval_ttl=timedelta(seconds=1),
        )
        enrol = store.connect(self.cfg.store)
        store.enroll(enrol, turn.BIZ, "ops", PASS)
        enrol.close()
        self.stop = threading.Event()
        self.roles = {}
        for path, role in (
            (self.cfg.socket, server.BUSINESS),
            (self.cfg.operator_socket, server.OPERATOR),
        ):
            path.parent.mkdir()
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(str(path))
            listener.listen(4)
            self.roles[listener] = role
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self) -> None:
        """As ``server.serve``: one thread, both sockets."""
        from olo.executor import server

        ex = server.Executor(self.cfg)
        while not self.stop.is_set():
            ready, _, _ = select.select(list(self.roles), [], [], 0.2)
            for listener in ready:
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(10)
                    reply = ex.handle(
                        server._read_frame(conn),
                        server._peer_uid(conn),
                        self.roles[listener],
                    )
                    conn.sendall(json.dumps(reply).encode() + b"\n")

    def call(self, payload: dict, *, operator: bool = True) -> dict:
        from olo.executor.client import request

        sock = self.cfg.operator_socket if operator else self.cfg.socket
        return request(sock, {"business_id": turn.BIZ, **payload})

    def close(self) -> None:
        self.stop.set()
        self.thread.join(timeout=10)
        for listener in self.roles:
            listener.close()
        shutil.rmtree(self.run, ignore_errors=True)


@pytest.fixture()
def executor(tmp_path, home) -> Iterator[Executor]:
    root = tmp_path / "exec"
    (root / "state" / "outbox").mkdir(parents=True)
    # The runner's tmp_path is too long for an AF_UNIX socket path (about 108 bytes).
    run = Path(tempfile.mkdtemp(prefix="olo-sock-"))
    ex = Executor(root, run, home / "olo" / "olo.db")
    (home / "olo" / "executor.json").write_text(
        json.dumps({"socket": str(ex.cfg.socket)})
    )
    yield ex
    ex.close()


def _operator(ex: Executor, *argv: str) -> None:
    from olo.executor.operator import main

    main([str(ex.cfg.operator_socket), turn.BIZ, *argv])


def _ord2(home: Path) -> str:
    with sqlite3.connect(home / "olo" / "olo.db") as db:
        return db.execute(
            "SELECT id FROM commitments WHERE business_key='ORD-2'"
        ).fetchone()[0]


def _propose(home: Path, body: str = "Fine.") -> dict:
    from olo import actions

    return actions.propose(
        actions.open_ledger(), _ord2(home), subject="Re: ORD-2", body=body
    )


def test_an_approval_that_expires_before_execution_is_reported_as_expired(
    home, executor, capsys
) -> None:
    reply = _propose(home)
    rid = reply["request_id"]
    approved = executor.call(
        {
            "op": "approve",
            "request_id": rid,
            "action_hash": reply["action_hash"],
            "operator": "ops",
            "passphrase": PASS,
        }
    )
    until = datetime.fromisoformat(approved["expires_at"])
    wait_until(lambda: datetime.now(until.tzinfo) > until, timeout=30)
    with pytest.raises(SystemExit) as exit_:
        _operator(executor, "execute", rid)
    assert exit_.value.code == 1
    assert "EXPIRED: refused: approval expired" in capsys.readouterr().err
    assert not list((executor.root / "state" / "outbox").iterdir())
    with pytest.raises(SystemExit):
        _operator(
            executor, "execute", rid
        )  # final: the request is refused, not retried
    assert "NOT APPROVED" in capsys.readouterr().err


def test_invisible_characters_in_a_draft_are_shown_escaped_with_a_warning(
    home, executor, capsys
) -> None:
    body = "Your new date is confirmed\u200b.\nRefund: \u202e001$\u202c"
    rid = _propose(home, body)["request_id"]
    _operator(executor, "inspect", rid)
    out = capsys.readouterr().out
    assert "  | Your new date is confirmed\\u{200b}." in out
    assert "  | Refund: \\u{202e}001$\\u{202c}" in out
    assert "WARNING     3 invisible or formatting character(s)" in out
    assert "\u202e" not in out


def test_an_approval_computed_over_altered_bytes_is_refused(home, executor) -> None:
    import hashlib

    from olo.executor.protocol import canonical_json

    reply = _propose(home)
    altered = {**reply["action"], "recipient": "mallory@evil.test"}
    forged = executor.call(
        {
            "op": "approve",
            "request_id": reply["request_id"],
            "action_hash": hashlib.sha256(canonical_json(altered).encode()).hexdigest(),
            "operator": "ops",
            "passphrase": PASS,
        }
    )
    assert forged["code"] == "different_action"
    assert (
        executor.call({"op": "status", "request_id": reply["request_id"]})["state"]
        == "proposed"
    )


def test_the_business_socket_accepts_proposals_only_and_their_ledger_facts_come_from_the_ledger(
    home, executor
) -> None:
    from olo.draft_action import ledger_basis
    from olo.store import connect

    reply = _propose(home)
    action = reply["action"]
    with connect(home / "olo" / "olo.db") as conn:
        assert action["basis"] == ledger_basis(conn, _ord2(home))
    assert action["recipient"] == turn.ALICE and action["thread_id"] == ""
    for payload in (
        {
            "op": "approve",
            "request_id": reply["request_id"],
            "action_hash": reply["action_hash"],
            "operator": "ops",
            "passphrase": PASS,
        },
        {"op": "execute", "request_id": reply["request_id"]},
        {
            "op": "reject",
            "request_id": reply["request_id"],
            "operator": "ops",
            "passphrase": PASS,
            "reason": "no",
        },
    ):
        assert executor.call(payload, operator=False)["code"] == "not_permitted"
    for extra in (
        {"recipient": "mallory@evil.test"},
        {"basis": "0" * 64},
        {"thread_id": "abc"},
    ):
        refused = executor.call(
            {
                "op": "propose",
                "commitment_id": _ord2(home),
                "subject": "s",
                "body": "b",
                **extra,
            },
            operator=False,
        )
        assert refused["code"] == "bad_request"
    # A commitment without a pending customer reschedule cannot be answered.
    with sqlite3.connect(home / "olo" / "olo.db") as db:
        ord1 = db.execute(
            "SELECT id FROM commitments WHERE business_key='ORD-1'"
        ).fetchone()[0]
    refused = executor.call(
        {"op": "propose", "commitment_id": ord1, "subject": "s", "body": "b"},
        operator=False,
    )
    assert refused["code"] == "ledger_refused"


def test_a_changed_address_or_an_unreadable_ledger_stops_the_approval(
    home, executor, capsys
) -> None:
    reply = _propose(home)
    rid = reply["request_id"]
    ledger = home / "olo" / "olo.db"
    # Unreadable: refused for now, not finally.
    aside = ledger.with_name("olo.db.aside")
    ledger.rename(aside)
    try:
        down = executor.call(
            {
                "op": "approve",
                "request_id": rid,
                "action_hash": reply["action_hash"],
                "operator": "ops",
                "passphrase": PASS,
            }
        )
        assert down["code"] == "ledger_unavailable"
        _operator(executor, "inspect", rid)
        assert "cannot be approved" in capsys.readouterr().out
    finally:
        aside.rename(ledger)
    assert executor.call({"op": "status", "request_id": rid})["state"] == "proposed"
    # The customer's verified address changes in the ledger: the draft no longer applies.
    now = datetime.now().isoformat()
    with sqlite3.connect(ledger) as db:
        contact = db.execute(
            "SELECT contact_id FROM contact_identifiers WHERE identifier_value=?",
            (turn.ALICE,),
        ).fetchone()[0]
        db.execute(
            "UPDATE contact_identifiers SET revoked_at=? WHERE identifier_value=?",
            (now, turn.ALICE),
        )
        db.execute(
            "INSERT INTO contact_identifiers (identifier_type, identifier_value, contact_id,"
            " source, verified_at) VALUES ('email', 'alice@new.example', ?, 'test', ?)",
            (contact, now),
        )
    _operator(executor, "inspect", rid)
    assert "verified address is now alice@new.example" in capsys.readouterr().out
    stale = executor.call(
        {
            "op": "approve",
            "request_id": rid,
            "action_hash": reply["action_hash"],
            "operator": "ops",
            "passphrase": PASS,
        }
    )
    assert stale["code"] == "stale" and "verified address changed" in stale["error"]
    assert executor.call({"op": "status", "request_id": rid})["state"] == "refused"


def test_an_executor_running_as_the_business_agent_is_not_connected(
    home, executor
) -> None:
    from olo import actions

    with pytest.raises(actions.ActionRefused) as refused:
        actions.connect_executor(actions.open_ledger(), executor.cfg.socket)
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
