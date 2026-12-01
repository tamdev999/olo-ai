"""Approvals that must not apply (M4 batch 3): the ledger moved before approval, the draft or
its recipient changed after inspection, and a rejected draft (brief steps 7–9).

Rig, identities and method: tests/olo/operator_rig.py.  Needs root, Linux and a
running systemd (the WSL test host); skipped elsewhere, and none of this is evidence there.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest

from tests.olo.operator_rig import (
    BODY,
    NEEDS_SYSTEMD,
    OPERATOR,
    PASSPHRASE,
    Rig,
    agent_proposes,
    home_fixture,
    rig_fixture,
)
from tests.olo.test_executor_isolation import LEDGER

pytestmark = [pytest.mark.platforms("linux"), NEEDS_SYSTEMD]


@pytest.fixture(scope="module")
def rig() -> Iterator[Rig]:
    yield from rig_fixture()


@pytest.fixture()
def home(rig: Rig, monkeypatch) -> Iterator[Path]:
    yield from home_fixture(rig, monkeypatch)


# ── 7: the ledger moves before approval ───────────────────────────────────────────────────────


def test_a_ledger_change_before_approval_is_refused(rig: Rig, home: Path) -> None:
    rid = agent_proposes(rig, home)["request_id"]
    assert rig.py(home, LEDGER, str(home), "confirm") in (
        "applied",
        "updated",
    )  # the business answered

    rc, shown = rig.cli(home, "inspect", rid)
    assert rc == 0 and "CHANGED since the proposal: cannot be approved" in shown
    rc, out = rig.cli(home, "approve", rid, "--operator", OPERATOR, answer=PASSPHRASE)
    assert rc == 1 and "STALE" in out and "Passphrase" not in out

    # The executor does not rely on the CLI's check: approved by hand over the socket, the
    # execution is refused against the ledger as it stands now, finally.
    with rig.exec_db() as db:
        digest = db.execute(
            "SELECT action_hash FROM requests WHERE request_id=?", (rid,)
        ).fetchone()[0]
    assert rig.raw(
        home,
        {
            "op": "approve",
            "request_id": rid,
            "action_hash": digest,
            "operator": OPERATOR,
            "passphrase": PASSPHRASE,
        },
    )["ok"]
    rc, out = rig.cli(home, "execute", rid)
    assert rc == 1 and "STALE" in out and "ledger changed since approval" in out
    rc, out = rig.cli(home, "execute", rid)
    assert rc == 1 and "NOT APPROVED" in out and "state refused" in out
    assert not [p for p in rig.outbox() if p.stem == rid]


# ── 8: the content or recipient changes after inspection ─────────────────────────────────────


def test_a_revised_or_altered_draft_needs_its_own_approval(
    rig: Rig, home: Path
) -> None:
    first = agent_proposes(rig, home)["request_id"]
    rc, seen = rig.cli(home, "inspect", first)
    assert rc == 0
    seen_hash = seen.split("Action hash ", 1)[1].split()[0]

    revised = agent_proposes(rig, home, body=BODY + "\nP.S. Revised after you looked.")
    second = revised["request_id"]
    assert revised["replaces"] == [first]
    rc, out = rig.cli(home, "approve", first, "--operator", OPERATOR, answer=PASSPHRASE)
    assert (
        rc == 1
        and "SUPERSEDED" in out
        and f"superseded by {second}" in out
        and "Passphrase" not in out
    )

    # An approval naming the hash the operator saw cannot be applied to the revision.
    forged = rig.raw(
        home,
        {
            "op": "approve",
            "request_id": second,
            "action_hash": seen_hash,
            "operator": OPERATOR,
            "passphrase": PASSPHRASE,
        },
    )
    assert forged["code"] == "different_action"

    # A different recipient: any process of the business's user can propose one over the socket.
    action = rig.raw(home, {"op": "status", "request_id": second})["action"]
    third = rig.raw(
        home,
        {
            "op": "propose",
            **{
                k: action[k]
                for k in (
                    "contact_id",
                    "commitment_id",
                    "basis",
                    "subject",
                    "body",
                    "thread_id",
                )
            },
            "recipient": "mallory@evil.test",
        },
    )
    rc, shown = rig.cli(home, "inspect", third["request_id"])
    assert rc == 0 and "To          mallory@evil.test" in shown
    rc, out = rig.cli(home, "execute", third["request_id"])
    assert rc == 1 and "NOT APPROVED" in out
    rc, out = rig.cli(
        home, "approve", second, "--operator", OPERATOR, answer=PASSPHRASE
    )
    assert rc == 1 and f"superseded by {third['request_id']}" in out
    assert not rig.outbox() or all(
        p.stem not in (first, second, third["request_id"]) for p in rig.outbox()
    )


# ── 9: rejection ──────────────────────────────────────────────────────────────────────────────


def test_a_rejected_draft_cannot_be_approved_or_executed(rig: Rig, home: Path) -> None:
    rid = agent_proposes(rig, home)["request_id"]
    rc, out = rig.cli(
        home,
        "reject",
        rid,
        "--operator",
        OPERATOR,
        "--reason",
        "tone is wrong",
        answer="not-the-passphrase",
    )
    assert rc == 1 and "DENIED" in out
    rc, out = rig.cli(
        home,
        "reject",
        rid,
        "--operator",
        OPERATOR,
        "--reason",
        "tone is wrong",
        answer=PASSPHRASE,
    )
    assert rc == 0 and f"Rejected by {OPERATOR}" in out

    rc, out = rig.cli(home, "approve", rid, "--operator", OPERATOR, answer=PASSPHRASE)
    assert (
        rc == 1
        and "REJECTED" in out
        and "tone is wrong" in out
        and "Passphrase" not in out
    )
    with rig.exec_db() as db:
        digest = db.execute(
            "SELECT action_hash FROM requests WHERE request_id=?", (rid,)
        ).fetchone()[0]
    forced = rig.raw(
        home,
        {
            "op": "approve",
            "request_id": rid,
            "action_hash": digest,
            "operator": OPERATOR,
            "passphrase": PASSPHRASE,
        },
    )
    assert (
        forced["code"] == "not_awaiting_approval"
        and "state rejected" in forced["error"]
    )
    rc, out = rig.cli(home, "execute", rid)
    assert rc == 1 and "NOT APPROVED" in out
    rc, out = rig.cli(home, "pending")
    assert rid not in out
    assert not [p for p in rig.outbox() if p.stem == rid]
