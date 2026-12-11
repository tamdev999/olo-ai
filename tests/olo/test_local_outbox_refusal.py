"""A local request refused once its outbox is proven empty no longer blocks its replacement.

Independent audit of batch 7 (a869e7d0), REG-LOCAL-OUTBOX-RECONCILE-DEADLOCK and
REG-LOCAL-OUTBOX-EXPIRED-DEADLOCK: with the local outbox (the default writer), a create that
failed (``OutboxConflict`` on a corrupted draft, or ``OSError``) left its dispatch open.  When the
outbox, read directly, later showed no draft and the request was refused (after an operator's
reconcile, or when its approval expired), the journal still said a draft might exist, and every
new proposal for the same commitment and ledger state was refused ``outcome_unknown`` for good.

The executor now records that proof as ``not_created`` (appended; the dispatch stays in the
history), only where ``absence_is_final``.  Anything the outbox shows that is not proven absence
(a partial or foreign draft, a link, an unreadable outbox, a draft published before the write
failed) keeps the request open and blocking; Gmail's not found is still never proof.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading

import pytest

from olo.executor import outbox, server, store
from olo.executor.outbox import draft_bytes
from tests.olo.test_executor_recovery import AGENT, OPERATOR, PASS, World
from tests.olo.test_gmail_draft_writer import GmailWorld, _lost_and_hidden, strict_fake

pytestmark = pytest.mark.platforms("linux")


@pytest.fixture()
def world(tmp_path) -> World:
    return World(tmp_path)


def _enospc(*_a, **_k):
    raise OSError(28, "No space left on device")


def _operator_op(world: World, op: str, rid: str) -> dict:
    return world.call(
        {"op": op, "request_id": rid, "operator": "ops", "passphrase": PASS}
    )


def _approve(world: World, p: dict) -> dict:
    return world.call(
        {
            "op": "approve",
            "request_id": p["request_id"],
            "action_hash": p["action_hash"],
            "operator": "ops",
            "passphrase": PASS,
        }
    )


def _names(world: World, rid: str) -> list[str]:
    return [e for e, _ in world.events(rid)]


def _conflicted(world: World) -> str:
    """Neon's case A, first half: a corrupted draft holds the request's name, so the create
    meets ``OutboxConflict`` and the request awaits reconciliation."""
    rid, _ = world.approved()
    (world.outbox / f"{rid}.json").write_bytes(b'{"idempotency_key": "')
    reply = world.execute(rid)
    assert reply["code"] == "reconciliation_required", reply
    return rid


def _conflict_removed(world: World, monkeypatch) -> str:
    """Case A: the operator removes the invalid file; reconcile reads the outbox, finds no
    draft, and refuses the request."""
    rid = _conflicted(world)
    (world.outbox / f"{rid}.json").unlink()
    settled = _operator_op(world, "reconcile", rid)
    assert settled["ok"] and settled["state"] == "refused", settled
    return rid


def _write_failed(world: World, monkeypatch) -> str:
    rid, _ = world.approved()
    with monkeypatch.context() as full:
        full.setattr(os, "write", _enospc)
        failed = world.execute(rid)
    assert failed["code"] == "write_failed", failed
    assert world.drafts() == [] and world.status(rid)["state"] == "claimed"
    return rid


def _write_failed_expired(world: World, monkeypatch) -> str:
    """Case B: the write fails (ENOSPC), nothing is published, the approval expires; the next
    execute reads the outbox, finds no draft, and refuses the request."""
    rid = _write_failed(world, monkeypatch)
    world.expire(rid)
    assert world.execute(rid)["code"] == "expired"
    return rid


def _write_failed_restart_expired(world: World, monkeypatch) -> str:
    """Case B with a restart between the failure and the expiry: the start's reconcile reads
    the outbox first."""
    rid = _write_failed(world, monkeypatch)
    assert world.restart().get("pending") == 1
    world.expire(rid)
    assert world.execute(rid)["code"] == "expired"
    return rid


REFUSALS = {
    "conflict_removed": _conflict_removed,
    "write_failed_expired": _write_failed_expired,
    "write_failed_restart_expired": _write_failed_restart_expired,
}


def _replaces(world: World, refused: str) -> str:
    """A new proposal for the same commitment and ledger state is accepted, approved and
    written; it is then the one draft, and blocks a third."""
    p = world.propose()
    assert p.get("ok"), p
    assert p["earlier_drafts"] == [] and p["earlier_unknown"] == [], p
    assert _approve(world, p)["ok"]
    done = world.execute(p["request_id"])
    assert done["ok"] and not done["recovered"], done
    assert [d.name for d in world.drafts()] == [f"{p['request_id']}.json"]
    third = world.propose()
    assert third["code"] == "draft_exists" and p["request_id"] in third["error"], third
    assert world.status(refused)["state"] == "refused"
    return p["request_id"]


# ── the two regressions ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("refusal", sorted(REFUSALS))
def test_a_local_request_refused_with_no_draft_does_not_block_its_replacement(
    world, monkeypatch, refusal
) -> None:
    rid = REFUSALS[refusal](world, monkeypatch)
    st = world.status(rid)
    assert st["state"] == "refused" and st["remote"]["outcome"] == "not_created", st
    names = _names(world, rid)
    # Appended, never rewritten: the dispatch stays, answered by the proof, before the refusal.
    assert names.count("dispatched") == names.count("not_created") == 1, names
    assert (
        names.index("dispatched") < names.index("not_created") < names.index("refused")
    )
    if refusal == "conflict_removed":
        assert "reconciliation_required" in names
    _replaces(world, rid)


# ── what is not proven absence stays open and blocking ───────────────────────────────────


def _left_partial(world: World, rid: str, monkeypatch) -> None:
    pass  # the corrupted draft stays where it is


def _left_foreign(world: World, rid: str, monkeypatch) -> None:
    row = store.get(world.ex.db, rid)
    action = json.loads(row["action_json"])
    (world.outbox / f"{rid}.json").write_bytes(
        draft_bytes(
            rid, {**action, "body": "We cancelled your order."}, row["action_hash"]
        )
    )


def _left_link(world: World, rid: str, monkeypatch) -> None:
    (world.outbox / f"{rid}.json").unlink()
    (world.tmp / "elsewhere.json").write_bytes(b"{}")
    (world.outbox / f"{rid}.json").symlink_to(world.tmp / "elsewhere.json")


def _left_unreadable(world: World, rid: str, monkeypatch) -> None:
    (
        world.outbox / f"{rid}.json"
    ).unlink()  # absent, but the outbox cannot be read to see it
    real = os.open

    def eio(path, *a, **k):
        if rid in str(path):
            raise OSError(5, "Input/output error")
        return real(path, *a, **k)

    monkeypatch.setattr(os, "open", eio)


LEFT = {
    "partial": _left_partial,
    "foreign": _left_foreign,
    "link": _left_link,
    "unreadable": _left_unreadable,
}


@pytest.mark.parametrize("left", sorted(LEFT))
def test_an_uncertain_local_draft_keeps_its_request_open_and_blocking(
    world, monkeypatch, left
) -> None:
    rid = _conflicted(world)
    with monkeypatch.context() as m:
        LEFT[left](world, rid, m)
        settled = _operator_op(world, "reconcile", rid)
    assert settled["code"] == "unresolved", settled
    for _ in range(2):  # before and after a restart
        st = world.status(rid)
        assert st["state"] == "reconciliation_required"
        assert st["remote"]["outcome"] == "unknown", st
        assert "not_created" not in _names(world, rid)
        assert world.propose()["code"] == "outcome_unknown"
        world.restart()


def test_a_write_that_failed_after_publishing_is_recovered_never_refused(
    world, monkeypatch
) -> None:
    """The draft is linked into place and the directory sync then fails: the write reports an
    error, but the draft exists.  It is recovered (even after the approval expired), never
    taken for absent, and it blocks a second draft."""
    rid, digest = world.approved()
    with monkeypatch.context() as m:
        m.setattr(outbox, "_fsync_dir", _enospc)
        assert world.execute(rid)["code"] == "write_failed"
    world.expire(rid)
    done = world.execute(rid)
    assert done["ok"] and done["recovered"], done
    assert world.valid(rid, digest) and len(world.drafts()) == 1
    names = _names(world, rid)
    assert "not_created" not in names and "refused" not in names
    assert world.propose()["code"] == "draft_exists"


def test_a_successful_local_draft_still_blocks_across_a_restart(world) -> None:
    rid, _ = world.approved()
    assert world.execute(rid)["ok"]
    for _ in range(2):
        assert world.propose()["code"] == "draft_exists"
        world.restart()
    assert len(world.drafts()) == 1


# ── a store the audited executor left: recovered at start ────────────────────────────────


def _as_audited(world: World, monkeypatch, refusal: str) -> str:
    """The refusal as a869e7d0 recorded it (no ``not_created`` for the proven absence), with
    its deadlock as Neon reproduced it."""
    with monkeypatch.context() as audited:
        # raising=False: on a869e7d0 there is nothing to disable; the scenario is the same.
        audited.setattr(server.Executor, "_absent", lambda *a, **k: None, raising=False)
        rid = REFUSALS[refusal](world, monkeypatch)
        assert world.status(rid)["remote"]["outcome"] == "unknown"
        assert world.propose()["code"] == "outcome_unknown"
    return rid


def _without_new_states(path) -> None:
    """Rebuild ``requests`` with the CHECK of a store from before ``reconciliation_required``
    and ``closed_unresolved``, rows unchanged."""
    create = store._DDL.split("CREATE TABLE IF NOT EXISTS requests", 1)[1].split(
        ";", 1
    )[0]
    old = re.sub(r",\s*'reconciliation_required',\s*'closed_unresolved'", "", create)
    assert old != create
    conn = sqlite3.connect(path, isolation_level=None)
    conn.executescript(
        "BEGIN; CREATE TABLE requests_old" + old + ";"
        " INSERT INTO requests_old SELECT * FROM requests; DROP TABLE requests;"
        " ALTER TABLE requests_old RENAME TO requests; COMMIT;"
    )
    conn.close()


@pytest.mark.parametrize(
    ("refusal", "old_schema"),
    [
        ("conflict_removed", False),
        ("write_failed_expired", False),
        ("write_failed_expired", True),
    ],
)
def test_a_deadlocked_store_is_recovered_at_start(
    world, monkeypatch, refusal, old_schema
) -> None:
    rid = _as_audited(world, monkeypatch, refusal)
    world.ex.db.close()
    db = world.tmp / "state" / "exec.db"
    if old_schema:
        _without_new_states(db)
    world.ex = server.Executor(world.cfg)  # migrates the store
    schema = world.ex.db.execute(
        "SELECT sql FROM sqlite_master WHERE name='requests'"
    ).fetchone()[0]
    assert "'closed_unresolved'" in schema
    assert world.ex.reconcile().get("absent_recorded") == 1
    st = world.status(rid)
    assert st["state"] == "refused" and st["remote"]["outcome"] == "not_created"
    assert world.restart().get("absent_recorded") is None  # recorded once
    _replaces(world, rid)


def test_a_draft_that_appeared_under_a_refused_request_keeps_it_blocking(
    world, monkeypatch
) -> None:
    """At start only an absence seen now is recorded: something under the refused request's
    name (whatever put it there) keeps its commitment blocked."""
    rid = _as_audited(world, monkeypatch, "write_failed_expired")
    (world.outbox / f"{rid}.json").write_bytes(b"{}")
    assert world.restart().get("absent_recorded") is None
    assert world.status(rid)["remote"]["outcome"] == "unknown"
    assert world.propose()["code"] == "outcome_unknown"


# ── racing replacements ──────────────────────────────────────────────────────────────────


def test_racing_replacements_after_a_refusal_make_one_local_draft(
    world, monkeypatch
) -> None:
    """After case B, four executors over the same store (as racing processes would be) each
    propose, approve and execute a replacement: exactly one draft is written."""
    refused = _write_failed_expired(world, monkeypatch)
    world.ex.db.close()
    barrier = threading.Barrier(4, timeout=60)
    results: list[dict] = []

    def one() -> None:
        ex = server.Executor(world.cfg)

        def call(payload: dict, uid: int) -> dict:
            role = server.BUSINESS if uid == AGENT else server.OPERATOR
            return ex.handle(
                json.dumps({"business_id": world.cfg.business_id, **payload}).encode(),
                uid,
                role,
            )

        try:
            barrier.wait()
            p = call(
                {
                    "op": "fixture_propose",
                    "commitment_id": world.commitments[0],
                    "subject": "Re: your delivery",
                    "body": "Sure, the 12th works.",
                },
                AGENT,
            )
            if not p.get("ok"):
                return
            approved = call(
                {
                    "op": "approve",
                    "request_id": p["request_id"],
                    "action_hash": p["action_hash"],
                    "operator": "ops",
                    "passphrase": PASS,
                },
                OPERATOR,
            )
            if approved.get("ok"):
                results.append(
                    call({"op": "execute", "request_id": p["request_id"]}, OPERATOR)
                )
        finally:
            ex.db.close()

    threads = [threading.Thread(target=one) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    world.ex = server.Executor(world.cfg)
    assert sum(r.get("ok", False) for r in results) == 1, results
    assert len(world.drafts()) == 1 and refused not in world.drafts()[0].name


# ── Gmail: not found is still never proof ────────────────────────────────────────────────


@pytest.fixture()
def gmail():
    yield from strict_fake()


def test_gmail_not_found_still_blocks_the_same_ledger_state(tmp_path, gmail) -> None:
    """Gmail made nothing and every lookup finds nothing: the request's outcome stays unknown
    through reconcile, restarts and its close, and no replacement is accepted."""
    world = GmailWorld(tmp_path, gmail.api, gmail.token())
    rid = _lost_and_hidden(world, gmail, created=False)
    assert world.reconcile(rid)["code"] == "unresolved"
    world.restart()
    assert world.propose()["code"] == "outcome_unknown"
    assert world.close(rid)["ok"]
    world.restart()
    st = world.status(rid)
    assert st["state"] == "closed_unresolved" and st["remote"]["outcome"] == "unknown"
    assert "not_created" not in [e["event"] for e in st["history"]]
    assert world.propose()["code"] == "outcome_unknown"
    assert gmail.drafts == {}
