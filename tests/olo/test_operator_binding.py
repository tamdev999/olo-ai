"""Operators are bound to their OS users, and an undetermined outcome is settled only by what the
outbox verifies (independent audit P3; the Task 2 ``reconciliation_required`` state).

Before the fix the executor checked a passphrase against the operator *name* a request carried,
whichever operator uid sent it, and counted lockout failures by name alone: any operator's OS
user could lock another operator out, and, knowing a passphrase, act in that operator's name.
A request left ``reconciliation_required`` had no way out.

The executor's ``handle`` as the sockets deliver requests, with the uid the kernel would report
(the same requests over real sockets and real users: test_executor_isolation.py,
test_operator_service.py).
"""

from __future__ import annotations

import dataclasses
import json
import os
import sqlite3

import pytest

from olo.executor import server, store
from olo.executor.outbox import draft_bytes
from tests.olo.test_executor_recovery import AGENT, BIZ, OPERATOR, PASS, World

pytestmark = pytest.mark.platforms("linux")

EVE, EVE_PASS = 2001, "eve-passphrase-for-tests"


@pytest.fixture()
def world(tmp_path) -> World:
    w = World(tmp_path)
    w.ex.db.close()
    w.cfg = dataclasses.replace(w.cfg, operator_uids=frozenset({OPERATOR, EVE}))
    w.ex = server.Executor(w.cfg)
    store.enroll(w.ex.db, BIZ, "eve", EVE_PASS, uid=EVE)
    return w


def _approve(
    w: World, rid: str, digest: str, name: str, passphrase: str, uid: int
) -> dict:
    return w.call(
        {
            "op": "approve",
            "request_id": rid,
            "action_hash": digest,
            "operator": name,
            "passphrase": passphrase,
        },
        uid,
    )


def test_an_operator_cannot_decide_in_another_operators_name(world: World) -> None:
    p = world.propose()
    as_ops_from_eve = _approve(
        world, p["request_id"], p["action_hash"], "ops", PASS, EVE
    )
    assert as_ops_from_eve["code"] == "denied"  # even with ops's own passphrase
    assert world.status(p["request_id"])["state"] == "proposed"
    assert _approve(world, p["request_id"], p["action_hash"], "ops", PASS, OPERATOR)[
        "ok"
    ]
    assert world.status(p["request_id"])["approved_by"] == "ops"


def test_another_operators_failures_do_not_lock_an_operator_out(world: World) -> None:
    p = world.propose()
    for _ in range(store.LOCKOUT_FAILURES + 1):
        assert (
            _approve(
                world, p["request_id"], p["action_hash"], "ops", "wrong-guess-123", EVE
            )["code"]
            == "denied"
        )
    assert _approve(world, p["request_id"], p["action_hash"], "ops", PASS, OPERATOR)[
        "ok"
    ]


def test_an_operators_own_failures_still_lock_it_out(world: World) -> None:
    p = world.propose()
    for _ in range(store.LOCKOUT_FAILURES):
        _approve(
            world, p["request_id"], p["action_hash"], "ops", "wrong-guess-123", OPERATOR
        )
    assert (
        _approve(world, p["request_id"], p["action_hash"], "ops", PASS, OPERATOR)[
            "code"
        ]
        == "denied"
    )


def test_an_operator_enrolled_before_binding_must_be_enrolled_again(tmp_path) -> None:
    path = tmp_path / "exec.db"
    old = sqlite3.connect(path)
    old.executescript(
        store._DDL.replace(
            "    uid         INTEGER,   -- the one OS user who may decide as this operator"
            " (NULL: re-enrol)\n",
            "",
        )
    )
    old.execute("INSERT INTO operators VALUES ('acme','ops',x'00',x'00',1,'t',NULL)")
    old.commit()
    old.close()
    conn = store.connect(path)
    assert conn.execute("SELECT uid FROM operators").fetchone()[0] is None
    assert not store.verify_operator(conn, "acme", "ops", PASS, peer_uid=OPERATOR)


# ── reconciliation_required: settled only by what the outbox verifies ──────────────────────


def _undetermined(w: World, stored: bytes) -> tuple[str, str]:
    """A request an interrupted execution left with *stored* under its name."""
    rid, digest = w.approved()
    w.ex.db.execute("UPDATE requests SET state='claimed' WHERE request_id=?", (rid,))
    (w.outbox / f"{rid}.json").write_bytes(stored)
    assert w.execute(rid)["code"] == "reconciliation_required"
    return rid, digest


def _reconcile(
    w: World, rid: str, name: str = "ops", passphrase: str = PASS, uid: int = OPERATOR
) -> dict:
    return w.call(
        {
            "op": "reconcile",
            "request_id": rid,
            "operator": name,
            "passphrase": passphrase,
        },
        uid,
    )


def test_status_shows_the_outbox_evidence(world: World) -> None:
    rid, _ = _undetermined(world, b'{"idempotency_key": "')
    st = world.status(rid)
    assert st["state"] == "reconciliation_required"
    assert st["evidence"] == {
        "outbox": "invalid",
        "why": "the draft is not complete JSON (21 bytes)",
        "writer": "local",
    }


def test_something_else_under_its_name_stays_unresolved(world: World) -> None:
    rid, _ = _undetermined(world, b"junk")
    r = _reconcile(world, rid)
    assert r["code"] == "unresolved" and r["evidence"]["outbox"] == "invalid"
    assert world.status(rid)["state"] == "reconciliation_required"
    assert (world.outbox / f"{rid}.json").read_bytes() == b"junk"  # never touched


def test_a_verified_absence_is_recorded_refused_and_nothing_is_written(
    world: World,
) -> None:
    rid, _ = _undetermined(world, b"junk")
    (world.outbox / f"{rid}.json").unlink()  # the operator removed what was there
    r = _reconcile(world, rid)
    assert r["ok"] and r["state"] == "refused"
    assert world.drafts() == []
    st = world.status(rid)
    assert st["state"] == "refused" and "a new proposal is needed" in st["result"]
    assert (
        world.execute(rid)["code"] == "not_approved"
    )  # the approval does not carry over


def test_the_approved_draft_verified_is_recorded_executed(world: World) -> None:
    rid, digest = _undetermined(world, b"junk")
    action = json.loads(
        world.ex.db.execute(
            "SELECT action_json FROM requests WHERE request_id=?", (rid,)
        ).fetchone()[0]
    )
    good = draft_bytes(rid, action, digest)
    (world.outbox / f"{rid}.json").write_bytes(
        good
    )  # e.g. restored from the executor's copy
    r = _reconcile(world, rid)
    assert r["ok"] and r["state"] == "executed" and r["draft_id"] == f"local:{rid}"
    assert (world.outbox / f"{rid}.json").read_bytes() == good
    events = [(e["event"], e["actor"]) for e in world.status(rid)["history"]]
    assert ("reconciliation_required", "") in events and ("executed", "ops") in events


def test_reconcile_is_an_authenticated_operator_decision_only(world: World) -> None:
    other = world.propose()  # superseded by the next proposal: never unresolved
    rid, _ = _undetermined(world, b"junk")
    assert _reconcile(world, rid, uid=EVE)["code"] == "denied"
    assert _reconcile(world, rid, passphrase="wrong-guess-123")["code"] == "denied"
    assert (
        _reconcile(world, rid, uid=AGENT)["code"] == "not_permitted"
    )  # business socket
    assert _reconcile(world, other["request_id"])["code"] == "not_unresolved"
    # While a draft of this commitment may exist, no replacement is proposed (audit G1).
    assert world.propose()["code"] == "outcome_unknown"
    assert world.status(rid)["state"] == "reconciliation_required"


def test_the_executor_never_writes_while_reconciling(world: World, monkeypatch) -> None:
    rid, _ = _undetermined(world, b"junk")
    (world.outbox / f"{rid}.json").unlink()

    def no_write(*args, **kwargs):
        raise AssertionError("reconcile wrote a draft")

    monkeypatch.setattr(world.ex.writer, "create", no_write)
    assert _reconcile(world, rid)["state"] == "refused"
    assert not os.listdir(world.outbox)
