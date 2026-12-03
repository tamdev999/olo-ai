"""The operator approves the agent's proposed draft through the installed ``olo-operator``
(M4 batches 3 and 4): propose, inspect, approve, exactly one draft, repeats that change nothing,
and a passphrase that is never piped, passed or recorded (brief steps 1–6).

Rig, identities and method: tests/olo/operator_rig.py.  Needs root, Linux and a
running systemd (the WSL test host); skipped elsewhere, and none of this is evidence there.
"""

from __future__ import annotations

import json
from typing import Iterator

import pytest

from tests.olo.identities import Business
from tests.olo.operator_rig import (
    BIZ,
    BODY,
    NEEDS_SYSTEMD,
    OPERATOR,
    PASSPHRASE,
    SUBJECT,
    Rig,
    agent_proposes,
    ledger_fixture,
    no_passphrase_anywhere,
    rig_fixture,
)

pytestmark = [pytest.mark.platforms("linux"), NEEDS_SYSTEMD]


@pytest.fixture(scope="module")
def rig() -> Iterator[Rig]:
    yield from rig_fixture()


@pytest.fixture()
def biz(rig: Rig, monkeypatch) -> Iterator[Business]:
    yield from ledger_fixture(rig, monkeypatch)


# ── 1–6: propose, inspect, approve, exactly one draft, repeats change nothing ──────────────────


def test_the_operator_approves_the_agents_proposal_with_the_installed_command(
    rig: Rig, biz: Business
) -> None:
    proposal = agent_proposes(rig)
    assert proposal["status"] == "proposed" and proposal["recipient"] == "alice@x.com"
    rid = proposal["request_id"]

    rc, listing = rig.agent_cli("pending")  # the agent's side sees it waiting
    assert rc == 0 and rid in listing and "olo-operator inspect" in listing
    rc, listing = rig.operator("pending")
    assert (
        rc == 0
        and rid in listing
        and "proposed" in listing
        and "alice@x.com" in listing
    )

    rc, shown = rig.operator("inspect", rid)
    assert rc == 0, shown
    with biz.exec_db() as db:
        stored = db.execute(
            "SELECT action_hash, action_json FROM requests WHERE request_id=?", (rid,)
        ).fetchone()
    assert "CREATE GMAIL DRAFT — DO NOT SEND" in shown
    assert f"Action hash {stored['action_hash']}" in shown
    for line in (
        "To          alice@x.com",
        f"Subject     {SUBJECT}",
        "Commitment  ORD-2",
        f"Business    {BIZ}",
        "unchanged since the proposal",
        "Reschedule  customer asked",
    ):
        assert line in shown, line
    for line in BODY.split("\n"):
        assert f"  | {line}\n" in shown

    rc, approved = rig.operator(
        "approve", rid, "--operator", OPERATOR, answer=PASSPHRASE
    )
    assert rc == 0, approved
    assert "CREATE GMAIL DRAFT — DO NOT SEND" in approved
    assert f"Draft created (not sent): local:{rid}" in approved
    drafts = biz.outbox()
    assert [p.stem for p in drafts] == [rid]
    draft = json.loads(drafts[0].read_text())
    assert draft["sent"] is False
    action = json.loads(stored["action_json"])
    assert {k: draft[k] for k in action} == action

    rc, again = rig.operator("approve", rid, "--operator", OPERATOR, answer=PASSPHRASE)
    assert (
        rc == 1 and "EXECUTED" in again and "Passphrase" not in again
    )  # before asking
    rc, rerun = rig.operator("execute", rid)
    assert rc == 0 and "Already executed" in rerun
    replayed = biz.operator_call(
        {
            "op": "approve",
            "request_id": rid,
            "action_hash": stored["action_hash"],
            "operator": OPERATOR,
            "passphrase": PASSPHRASE,
        }
    )
    assert replayed["code"] == "not_awaiting_approval"
    assert [p.stem for p in biz.outbox()] == [rid]

    rc, status = rig.operator("status", rid)
    assert (
        rc == 0 and "state executed" in status and f"approved by: {OPERATOR}" in status
    )
    events = [
        line.split()[1].rstrip(":")
        for line in status.split("History\n", 1)[1].splitlines()
        if line.strip()
    ]
    # the claim, then the journaled dispatch (committed before the write), then the record
    assert events[:5] == ["proposed", "approved", "claimed", "dispatched", "executed"]
    assert "duplicate_execute" in events

    # The passphrase is read from a terminal only, and nothing records it.
    piped = rig.operator_piped(
        "approve", rid, "--operator", OPERATOR, stdin=PASSPHRASE + "\n"
    )
    assert piped.returncode != 0
    as_argument = rig.operator_piped(
        "approve", rid, "--operator", OPERATOR, "--passphrase", PASSPHRASE, stdin=""
    )
    assert (
        as_argument.returncode == 2 and "unrecognized arguments" in as_argument.stderr
    )
    no_passphrase_anywhere(rig, shown, approved, again, status)


def test_a_draft_cannot_be_approved_through_a_pipe(rig: Rig, biz: Business) -> None:
    rid = agent_proposes(rig)["request_id"]
    piped = rig.operator_piped(
        "approve", rid, "--operator", OPERATOR, stdin=PASSPHRASE + "\n"
    )
    assert piped.returncode == 1 and "interactive terminal only" in piped.stderr
    assert biz.state(rid) == "proposed"
