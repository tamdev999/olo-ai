"""The operator approves the agent's proposed draft through ``hermes olo actions`` (M4 batch 3):
propose, inspect, approve, exactly one draft, repeats that change nothing, and a passphrase
that is never piped, passed or recorded (brief steps 1–6).

Rig, identities and method: tests/olo/operator_rig.py.  Needs root, Linux and a
running systemd (the WSL test host); skipped elsewhere, and none of this is evidence there.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator

import pytest

from tests.olo.operator_rig import (
    BIZ,
    BODY,
    NEEDS_SYSTEMD,
    OPERATOR,
    PASSPHRASE,
    SUBJECT,
    Rig,
    agent_proposes,
    home_fixture,
    no_passphrase_anywhere,
    rig_fixture,
)

pytestmark = [pytest.mark.platforms("linux"), NEEDS_SYSTEMD]


@pytest.fixture(scope="module")
def rig() -> Iterator[Rig]:
    yield from rig_fixture()


@pytest.fixture()
def home(rig: Rig, monkeypatch) -> Iterator[Path]:
    yield from home_fixture(rig, monkeypatch)


# ── 1–6: propose, inspect, approve, exactly one draft, repeats change nothing ──────────────────


def test_the_operator_approves_the_agents_proposal_through_the_cli(
    rig: Rig, home: Path
) -> None:
    proposal = agent_proposes(rig, home)
    assert proposal["status"] == "proposed" and proposal["recipient"] == "alice@x.com"
    rid = proposal["request_id"]

    rc, listing = rig.cli(home, "pending")
    assert (
        rc == 0
        and rid in listing
        and "proposed" in listing
        and "alice@x.com" in listing
    )

    rc, shown = rig.cli(home, "inspect", rid)
    assert rc == 0, shown
    with rig.exec_db() as db:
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

    rc, approved = rig.cli(
        home, "approve", rid, "--operator", OPERATOR, answer=PASSPHRASE
    )
    assert rc == 0, approved
    assert (
        "CREATE GMAIL DRAFT — DO NOT SEND" in approved
        and f"Draft created (not sent): local:{rid}" in approved
    )
    drafts = rig.outbox()
    assert [p.stem for p in drafts] == [rid]
    draft = json.loads(drafts[0].read_text())
    assert draft["sent"] is False
    assert {k: draft[k] for k in json.loads(stored["action_json"])} == json.loads(
        stored["action_json"]
    )

    rc, again = rig.cli(home, "approve", rid, "--operator", OPERATOR, answer=PASSPHRASE)
    assert (
        rc == 1 and "EXECUTED" in again and "Passphrase" not in again
    )  # refused before asking
    rc, rerun = rig.cli(home, "execute", rid)
    assert rc == 0 and "Already executed" in rerun
    replayed = rig.raw(
        home,
        {
            "op": "approve",
            "request_id": rid,
            "action_hash": stored["action_hash"],
            "operator": OPERATOR,
            "passphrase": PASSPHRASE,
        },
    )
    assert replayed["code"] == "not_awaiting_approval"
    assert [p.stem for p in rig.outbox()] == [rid]

    rc, status = rig.cli(home, "status", rid)
    assert (
        rc == 0 and "state executed" in status and f"approved by: {OPERATOR}" in status
    )
    events = [
        line.split()[1].rstrip(":")
        for line in status.split("History\n", 1)[1].splitlines()
        if line.strip()
    ]
    assert events[:4] == ["proposed", "approved", "claimed", "executed"]
    assert "duplicate_execute" in events

    # The passphrase is read from a terminal only, and nothing records it.
    piped = rig.hermes(
        home,
        "olo",
        "actions",
        "approve",
        rid,
        "--operator",
        OPERATOR,
        stdin=PASSPHRASE + "\n",
    )
    assert piped.returncode != 0
    as_argument = rig.hermes(
        home,
        "olo",
        "actions",
        "approve",
        rid,
        "--operator",
        OPERATOR,
        "--passphrase",
        PASSPHRASE,
    )
    assert (
        as_argument.returncode == 2 and "unrecognized arguments" in as_argument.stderr
    )
    no_passphrase_anywhere(rig, home, shown, approved, again, status)


def test_a_draft_cannot_be_approved_through_a_pipe(rig: Rig, home: Path) -> None:
    rid = agent_proposes(rig, home)["request_id"]
    piped = rig.hermes(
        home,
        "olo",
        "actions",
        "approve",
        rid,
        "--operator",
        OPERATOR,
        stdin=PASSPHRASE + "\n",
    )
    assert piped.returncode == 1 and "interactive terminal only" in piped.stderr
    with rig.exec_db() as db:
        assert (
            db.execute(
                "SELECT state FROM requests WHERE request_id=?", (rid,)
            ).fetchone()[0]
            == "proposed"
        )
