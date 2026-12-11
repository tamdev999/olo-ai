"""Approvals that must not apply (M4 batches 3 and 4): the ledger moved before approval or after
it, the draft changed after inspection, the customer's address changed, and a rejected draft
(brief steps 7–9).  Every ledger change is made by the ledger owner's identity, as ingestion or
an operator correction would; the business agent cannot write the ledger
(test_executor_isolation.py).

Rig, identities and method: tests/olo/operator_rig.py.  Needs root, Linux and a
running systemd (the WSL test host); skipped elsewhere, and none of this is evidence there.
"""

from __future__ import annotations

from typing import Iterator

import pytest

from tests.olo.identities import LEDGER, Business
from tests.olo.operator_rig import (
    BODY,
    NEEDS_SYSTEMD,
    OPERATOR,
    PASSPHRASE,
    SUBJECT,
    Rig,
    agent_proposes,
    ledger_fixture,
    rig_fixture,
)

pytestmark = [pytest.mark.platforms("linux"), NEEDS_SYSTEMD]

#: The ledger owner replaces the customer's verified address (argv: olo.db, old, new).
NEW_ADDRESS = """
import json, sys
from datetime import UTC, datetime
from olo.store import connect
conn = connect(__import__("pathlib").Path(sys.argv[1]))
now = datetime.now(UTC).isoformat()
cid = conn.execute("SELECT contact_id FROM contact_identifiers WHERE identifier_value=?",
                   (sys.argv[2],)).fetchone()[0]
conn.execute("BEGIN IMMEDIATE")
conn.execute("UPDATE contact_identifiers SET revoked_at=?, revocation_source='test'"
             " WHERE identifier_value=?", (now, sys.argv[2]))
conn.execute("INSERT INTO contact_identifiers (identifier_type, identifier_value, contact_id,"
             " source, verified_at) VALUES ('email', ?, ?, 'test', ?)", (sys.argv[3], cid, now))
conn.execute("COMMIT")
print(json.dumps(cid))
"""


@pytest.fixture(scope="module")
def rig() -> Iterator[Rig]:
    yield from rig_fixture()


@pytest.fixture()
def biz(rig: Rig, monkeypatch) -> Iterator[Business]:
    yield from ledger_fixture(rig, monkeypatch)


def _hash(biz: Business, rid: str) -> str:
    with biz.exec_db() as db:
        return db.execute(
            "SELECT action_hash FROM requests WHERE request_id=?", (rid,)
        ).fetchone()[0]


def _approve_raw(biz: Business, rid: str, digest: str) -> dict:
    """An approval sent by a process of the operator's identity, without the command's checks."""
    return biz.operator_call(
        {
            "op": "approve",
            "request_id": rid,
            "action_hash": digest,
            "operator": OPERATOR,
            "passphrase": PASSPHRASE,
        }
    )


# ── 7: the ledger moves before approval, and after it ──────────────────────────────────────────


def test_a_ledger_change_before_or_after_approval_is_refused(
    rig: Rig, biz: Business
) -> None:
    first = agent_proposes(rig)["request_id"]
    second = agent_proposes(rig, body=BODY + "\nP.S.")[
        "request_id"
    ]  # supersedes the first
    assert biz.state(first) == "superseded"
    rc, out = rig.operator("approve", second, "--operator", OPERATOR, answer=PASSPHRASE)
    assert (
        rc == 0 and f"local:{second}" in out
    )  # approved and executed: the control case
    biz.customer_asks_again(
        "2026-12-20"
    )  # a second draft answers a new request (audit B1)
    third = agent_proposes(rig, body=BODY + "\nP.P.S.")["request_id"]
    assert biz.owner_py(LEDGER, str(biz.owner_home), "confirm") in (
        "applied",
        "updated",
    )

    rc, shown = rig.operator("inspect", third)
    assert rc == 0 and "CHANGED since the proposal: cannot be approved" in shown
    rc, out = rig.operator("approve", third, "--operator", OPERATOR, answer=PASSPHRASE)
    assert rc == 1 and "STALE" in out and "Passphrase" not in out
    # The executor does not rely on the command's check: approved by hand over the operator
    # socket, it is refused against the ledger as it stands now, finally.
    forced = _approve_raw(biz, third, _hash(biz, third))
    assert forced["code"] == "stale" and "since the proposal" in forced["error"]
    assert biz.state(third) == "refused"
    rc, out = rig.operator("execute", third)
    assert rc == 1 and "NOT APPROVED" in out and "state refused" in out
    assert [p.stem for p in biz.outbox() if p.stem in (first, third)] == []


def test_a_ledger_change_between_approval_and_execution_is_refused(
    rig: Rig, biz: Business
) -> None:
    rid = agent_proposes(rig)["request_id"]
    assert _approve_raw(biz, rid, _hash(biz, rid))["ok"]
    assert biz.owner_py(LEDGER, str(biz.owner_home), "confirm") in (
        "applied",
        "updated",
    )
    rc, out = rig.operator("execute", rid)
    assert rc == 1 and "STALE" in out and "ledger changed since approval" in out
    rc, out = rig.operator("execute", rid)
    assert rc == 1 and "NOT APPROVED" in out and "state refused" in out
    assert not [p for p in biz.outbox() if p.stem == rid]


# ── 8: the content or the recipient changes after inspection ─────────────────────────────────


def test_a_revised_draft_or_a_new_address_needs_its_own_approval(
    rig: Rig, biz: Business
) -> None:
    first = agent_proposes(rig)["request_id"]
    rc, seen = rig.operator("inspect", first)
    assert rc == 0
    seen_hash = seen.split("Action hash ", 1)[1].split()[0]

    revised = agent_proposes(rig, body=BODY + "\nP.S. Revised after you looked.")
    second = revised["request_id"]
    assert revised["superseded"] == [first]
    rc, out = rig.operator("approve", first, "--operator", OPERATOR, answer=PASSPHRASE)
    assert rc == 1 and "SUPERSEDED" in out and f"superseded by {second}" in out
    assert "Passphrase" not in out
    # An approval naming the hash the operator saw cannot be applied to the revision.
    assert _approve_raw(biz, second, seen_hash)["code"] == "different_action"

    # The agent cannot choose a recipient: the executor takes it from the ledger.
    chosen = biz.agent_call(
        {
            "op": "fixture_propose",
            "commitment_id": biz.ord2(),
            "subject": "Re",
            "body": "x",
            "recipient": "mallory@evil.test",
        }
    )
    assert chosen["code"] == "bad_request"
    # The ledger owner replaces the customer's address: the inspected revision no longer
    # applies, and no reply goes to the new address in the thread of an email from the old one
    # (audit G4): the next proposal is refused, and nothing reaches the outbox.
    biz.owner_py(NEW_ADDRESS, str(biz.ledger), "alice@x.com", "alice@new.example")
    rc, shown = rig.operator("inspect", second)
    assert rc == 0 and "verified address is now alice@new.example" in shown
    rc, out = rig.operator("approve", second, "--operator", OPERATOR, answer=PASSPHRASE)
    assert rc == 1 and "STALE" in out and "Passphrase" not in out
    forced = _approve_raw(biz, second, _hash(biz, second))
    assert forced["code"] == "stale" and "verified address changed" in forced["error"]
    third = biz.agent_call(
        {"op": "fixture_propose", "commitment_id": biz.ord2(), "subject": SUBJECT, "body": BODY}
    )
    assert third["code"] == "ledger_refused", third
    assert "not from the customer's one verified address" in third["error"]
    assert all(p.stem not in (first, second) for p in biz.outbox())


# ── 9: rejection ──────────────────────────────────────────────────────────────────────────────


def test_a_rejected_draft_cannot_be_approved_or_executed(
    rig: Rig, biz: Business
) -> None:
    rid = agent_proposes(rig)["request_id"]
    reject = ("reject", rid, "--operator", OPERATOR, "--reason", "tone is wrong")
    rc, out = rig.operator(*reject, answer="not-the-passphrase")
    assert rc == 1 and "DENIED" in out
    rc, out = rig.operator(*reject, answer=PASSPHRASE)
    assert rc == 0 and f"Rejected by {OPERATOR}" in out

    rc, out = rig.operator("approve", rid, "--operator", OPERATOR, answer=PASSPHRASE)
    assert rc == 1 and "REJECTED" in out and "tone is wrong" in out
    assert "Passphrase" not in out
    forced = _approve_raw(biz, rid, _hash(biz, rid))
    assert (
        forced["code"] == "not_awaiting_approval"
        and "state rejected" in forced["error"]
    )
    rc, out = rig.operator("execute", rid)
    assert rc == 1 and "NOT APPROVED" in out
    rc, out = rig.operator("pending")
    assert rid not in out
    assert not [p for p in biz.outbox() if p.stem == rid]
