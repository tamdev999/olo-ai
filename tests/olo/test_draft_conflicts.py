"""One draft per commitment and ledger state, and what an operator is told of the others.

Independent audit of batch 6: B1A (an earlier request's unknown outcome stopped being shown once
it settled), B1B (a commitment that already had an executed or approved draft accepted another
proposal), B2 (closing a request whose draft Gmail had named said "not known"), and B5 (a
deferred job that raised left the executor ``writer_busy`` for good).  The executor runs against
the strict fake Gmail (``tests/olo/fake_gmail.py``) or the local outbox.
"""

from __future__ import annotations

import json
import socket
import threading

import pytest

from olo.executor import operator, server, store
from tests.olo.test_executor_recovery import AGENT, OPERATOR, PASS, World
from tests.olo.test_gmail_draft_writer import (
    GmailWorld,
    _created_unread,
    _lost_and_hidden,
    _show,
    strict_fake,
)
from tests.waiting import wait_until

pytestmark = pytest.mark.platforms("linux")


@pytest.fixture()
def gmail():
    yield from strict_fake()


@pytest.fixture()
def world(tmp_path, gmail) -> GmailWorld:
    return GmailWorld(tmp_path, gmail.api, gmail.token())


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


# ── B1A: an earlier outcome stays shown, and settles nothing in a later request's favour ──


def test_a_closed_request_found_later_still_blocks_a_second_draft_and_stays_shown(
    world, gmail
) -> None:
    """B1A: R1's create was lost and R1 was closed.  No R2 is proposed for the same ledger
    state; when R1 is found and recorded, R2 still is not; after the customer asks again, R2
    is proposed with R1 shown as the draft it made, and R1's unknown past is kept."""
    r1 = _lost_and_hidden(world, gmail)
    assert world.close(r1)["ok"]
    assert world.propose()["code"] == "outcome_unknown"
    _show(gmail)
    assert world.reconcile(r1)["state"] == "executed"
    refused = world.propose()
    assert refused["code"] == "draft_exists" and r1 in refused["error"], refused
    world.revise_ledger()
    r2 = world.propose()
    assert r2["ok"] and r2["earlier_unknown"] == [r1], r2
    [earlier] = r2["earlier_drafts"]
    assert earlier == {
        **earlier,
        "request_id": r1,
        "state": "executed",
        "verified": True,
    }
    assert earlier["outcome"] == "created" and not earlier["same_ledger"]
    st = world.status(r2["request_id"])
    assert st["earlier_drafts"] == r2["earlier_drafts"] and st["earlier_unknown"] == [
        r1
    ]
    assert gmail.creates() == 1


def test_a_request_accepted_before_the_check_is_stopped_at_approval_and_execution(
    world, gmail, monkeypatch
) -> None:
    """B1A on a store batch 6 left behind: R2 was proposed for the same ledger state as the
    closed R1 (as batch 6 allowed).  Once R1 is found, R2's approval is refused; and an R2
    approved before R1 was found is refused at execution, with nothing written."""
    r1 = _lost_and_hidden(world, gmail)
    assert world.close(r1)["ok"]
    with monkeypatch.context() as batch6:
        batch6.setattr(server.Executor, "_conflict", lambda *a: None)
        early, late = world.propose(), None
        assert _approve(world, early)["ok"]  # approved while R1 was still unresolved
        late = world.propose()
    _show(gmail)
    assert world.reconcile(r1)["state"] == "executed"
    approval = _approve(world, late)
    assert approval["code"] == "draft_exists", approval
    assert world.status(late["request_id"])["state"] == "refused"
    run = world.execute(early["request_id"])
    assert run["code"] == "draft_exists", run
    assert world.status(early["request_id"])["state"] == "refused"
    assert gmail.creates() == 1


# ── B1B: an executed or approved draft is never joined by another ─────────────


def test_an_executed_draft_is_never_joined_by_a_second_for_the_same_request(
    world, gmail
) -> None:
    """B1B: R1 made its draft; the agent's next proposal for the unchanged commitment is
    refused, and stays refused after a restart; a new request from the customer allows one."""
    r1, _ = world.approved()
    assert world.execute(r1)["ok"]
    refused = world.propose()
    assert refused["code"] == "draft_exists" and r1 in refused["error"], refused
    world.restart()
    assert world.propose()["code"] == "draft_exists"
    world.revise_ledger()
    r2 = world.propose()
    assert r2["ok"] and r2["earlier_unknown"] == []
    assert [d["request_id"] for d in r2["earlier_drafts"]] == [r1]
    assert gmail.creates() == 1


def test_an_approved_request_is_never_superseded_or_joined(world, gmail) -> None:
    """B1B: while R1 is approved and not executed, no other proposal is accepted (whatever the
    ledger says); once its approval has lapsed, R1 can no longer write, and one is."""
    r1, _ = world.approved()
    pending = world.propose()
    assert pending["code"] == "approval_pending" and r1 in pending["error"], pending
    world.revise_ledger()
    assert world.propose()["code"] == "approval_pending"
    assert world.status(r1)["state"] == "approved"
    world.expire(r1)
    r2 = world.propose()
    assert r2["ok"] and r2["earlier_drafts"] == [], r2
    assert world.execute(r1)["code"] == "expired"
    assert gmail.creates() == 0


def test_a_request_killed_in_flight_blocks_another_across_a_restart(
    world, gmail
) -> None:
    """B1: a create that may have been sent, by an executor killed after its dispatch, blocks
    a second proposal before and after the restart's reconcile."""
    rid, _ = world.approved()
    assert world.die_in_execute(rid, "dispatched") == 70
    assert world.propose()["code"] == "outcome_unknown"
    world.restart()
    assert world.status(rid)["state"] == "reconciliation_required"
    assert world.propose()["code"] == "outcome_unknown"
    assert gmail.creates() == 0


def test_concurrent_executors_on_one_store_make_one_draft(world, gmail) -> None:
    """B1: four executors over the same store (as racing processes would be) each propose,
    approve and execute for the same commitment; exactly one draft is made."""
    results: list[dict] = []

    def one() -> None:
        ex = server.Executor(world.cfg)
        try:
            p = ex.handle(
                json.dumps(
                    {
                        "business_id": world.cfg.business_id,
                        "op": "fixture_propose",
                        "commitment_id": world.commitments[0],
                        "subject": "Re: your delivery",
                        "body": "Sure, the 12th works.",
                    }
                ).encode(),
                AGENT,
                server.BUSINESS,
            )
            if p.get("ok"):
                frame = {
                    "business_id": world.cfg.business_id,
                    "request_id": p["request_id"],
                }
                ex.handle(
                    json.dumps(
                        {
                            **frame,
                            "op": "approve",
                            "action_hash": p["action_hash"],
                            "operator": "ops",
                            "passphrase": PASS,
                        }
                    ).encode(),
                    OPERATOR,
                    server.OPERATOR,
                )
                results.append(
                    ex.handle(
                        json.dumps({**frame, "op": "execute"}).encode(),
                        OPERATOR,
                        server.OPERATOR,
                    )
                )
        finally:
            ex.db.close()

    threads = [threading.Thread(target=one) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert sum(r.get("ok", False) for r in results) == 1, results
    assert gmail.creates() == 1 and len(gmail.drafts) == 1


def test_the_local_outbox_keeps_one_draft_per_request_too(tmp_path) -> None:
    """B1B with the local writer (the default): the same rule, the same workflow otherwise."""
    world = World(tmp_path)
    r1, _ = world.approved()
    assert world.execute(r1)["ok"]
    assert world.propose()["code"] == "draft_exists"
    world.revise_ledger()
    r2, _ = world.approved()
    assert world.execute(r2)["ok"]
    assert len(world.drafts()) == 2


def test_the_operator_is_shown_each_earlier_draft(world, gmail, capsys) -> None:
    r1, _ = world.approved()
    assert world.execute(r1)["ok"]
    world.revise_ledger()
    r2 = world.propose()
    operator.show(json.loads(json.dumps(world.status(r2["request_id"]))))
    out = capsys.readouterr().out
    assert f"WARNING     {r1} (executed) made draft gmail:" in out
    assert "(verified), for an earlier state of the ledger" in out


# ── B2: closing keeps what is known ──────────────────────────────────────────


def test_closing_a_request_whose_draft_gmail_named_keeps_that_draft(
    world, gmail, capsys
) -> None:
    """B2: Gmail made a draft (its id is recorded) that a person then sent: the closed request
    says so, and keeps why it was not settled; it never says whether a draft exists is not
    known."""
    rid, draft_id = _created_unread(world, gmail)
    gmail.send(draft_id)
    assert world.reconcile(rid)["evidence"]["outbox"] == "gone"
    closed = world.close(rid)
    assert closed["ok"], closed
    st = world.status(rid)
    assert st["remote"]["outcome"] == "created"
    assert (
        f"made draft gmail:{draft_id}" in st["result"]
        and "not known" not in st["result"]
    )
    assert "it was: reconciliation required" in st["result"]
    operator.show(json.loads(json.dumps(st)))
    assert "no longer in Drafts" in capsys.readouterr().out


def test_closing_a_request_whose_outcome_is_unknown_still_says_so(world, gmail) -> None:
    rid = _lost_and_hidden(world, gmail, created=False)
    assert world.close(rid)["ok"]
    assert "whether a draft exists is not known" in world.status(rid)["result"]


# ── B5: a job that raises releases the writer ────────────────────────────────


def _boom(*_a, **_k):
    raise RuntimeError("a writer regression")


def test_a_create_job_that_raises_releases_the_writer_and_is_never_repeated(
    world, gmail, monkeypatch
) -> None:
    """B5: the worker's create job raises.  The executor answers, is not left busy, and keeps
    the dispatch open: the next execute only looks, never creates."""
    rid, _ = world.approved()
    monkeypatch.setattr(server.Executor, "_create", _boom)
    out = world.ex.begin(
        json.dumps(
            {"business_id": world.cfg.business_id, "op": "execute", "request_id": rid}
        ).encode(),
        OPERATOR,
        server.OPERATOR,
    )
    assert isinstance(out, server.Deferred)
    srv = server.Server(world.ex, {})
    ours, theirs = socket.socketpair()
    try:
        srv.jobs.append((srv.worker.submit(out.job), out, ours))
        wait_until(lambda: srv.jobs[0][0].done(), timeout=10)
        srv._finish_jobs()
        reply = json.loads(theirs.recv(65536))
    finally:
        srv.worker.shutdown(wait=True)
        theirs.close()
    assert reply["code"] == "write_failed", reply
    assert world.ex._busy == ""
    assert world.status(rid)["state"] == "claimed"
    monkeypatch.undo()
    assert world.execute(rid)["code"] == "reconciliation_required"
    assert gmail.creates() == 0


def test_a_lookup_job_that_raises_inline_releases_the_writer(
    world, gmail, monkeypatch
) -> None:
    rid = _lost_and_hidden(world, gmail)
    monkeypatch.setattr(server.Executor, "_find", _boom)
    assert world.reconcile(rid)["code"] == "unresolved"
    assert world.ex._busy == ""
    assert store.get(world.ex.db, rid)["state"] == "reconciliation_required"
    assert gmail.creates() == 1
