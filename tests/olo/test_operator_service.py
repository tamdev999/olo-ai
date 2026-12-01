"""The executor as a systemd service (M4 batch 3): its identity, restart after SIGKILL with a
request pending and with one claimed, an unavailable executor (brief step 10), and the
reproduction of the ledger-integrity limit (docs/olo/m4/ACTION_BOUNDARY.md §5).

Rig, identities and method: tests/olo/operator_rig.py.  Needs root, Linux and a
running systemd (the WSL test host); skipped elsewhere, and none of this is evidence there.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator

import pytest

from tests.olo.operator_rig import (
    NEEDS_SYSTEMD,
    OPERATOR,
    PASSPHRASE,
    Rig,
    agent_proposes,
    home_fixture,
    kill_and_wait_for_restart,
    rig_fixture,
)
from tests.olo.test_executor_isolation import LEDGER, PROBE
from tests.waiting import wait_until

pytestmark = [pytest.mark.platforms("linux"), NEEDS_SYSTEMD]


@pytest.fixture(scope="module")
def rig() -> Iterator[Rig]:
    yield from rig_fixture()


@pytest.fixture()
def home(rig: Rig, monkeypatch) -> Iterator[Path]:
    yield from home_fixture(rig, monkeypatch)


# ── 10: the service dies with a request pending, and with one claimed ─────────────────────────


def test_the_service_runs_as_the_executor_and_recovers_after_being_killed(
    rig: Rig, home: Path
) -> None:
    pid = rig.show("MainPID")
    uid = next(
        line.split()[1].rstrip(":")
        for line in Path(f"/proc/{pid}/status").read_text().splitlines()
        if line.startswith("Uid:")
    )
    assert int(uid) == rig.exe.pw_uid and rig.show("User") == rig.exe.pw_name
    targets = [
        rig.root / "credentials" / "gmail_compose.json",
        rig.root / "state" / "exec.db",
        rig.root / "state" / "outbox",
        rig.cfg,
    ]
    assert rig.py(home, PROBE, *map(str, targets)) == {
        str(t): "PermissionError" for t in targets
    }

    # Pending: proposed, then the service is killed; systemd restarts it and the request is there.
    pending_id = agent_proposes(rig, home)["request_id"]
    kill_and_wait_for_restart(rig)
    rc, listing = rig.cli(home, "pending")
    assert rc == 0 and pending_id in listing
    rc, out = rig.cli(
        home, "approve", pending_id, "--operator", OPERATOR, answer=PASSPHRASE
    )
    assert rc == 0 and f"local:{pending_id}" in out

    # Claimed: the draft write fails after the claim, the service is killed, then retried.
    claimed_id = agent_proposes(rig, home)["request_id"]
    outbox = rig.root / "state" / "outbox"
    outbox.chmod(0o500)  # the executor's own directory, made unwritable to it by root
    try:
        rc, out = rig.cli(
            home, "approve", claimed_id, "--operator", OPERATOR, answer=PASSPHRASE
        )
        assert (
            rc == 1
            and "WRITE FAILED" in out
            and "approved, but no draft was created" in out
        )
        with rig.exec_db() as db:
            assert (
                db.execute(
                    "SELECT state FROM requests WHERE request_id=?", (claimed_id,)
                ).fetchone()[0]
                == "claimed"
            )
        kill_and_wait_for_restart(rig)
    finally:
        outbox.chmod(0o700)
    rc, out = rig.cli(home, "execute", claimed_id)
    assert rc == 0 and f"Draft created (not sent): local:{claimed_id}" in out
    assert len([p for p in rig.outbox() if p.stem == claimed_id]) == 1
    rc, status = rig.cli(home, "status", claimed_id)
    assert all(e in status for e in ("claimed", "write_failed", "executed"))

    # Stopped: every command says so, and nothing is decided.
    rig.systemctl("stop", rig.unit)
    try:
        rc, out = rig.cli(home, "pending")
        assert rc == 3 and "EXECUTOR UNAVAILABLE" in out
    finally:
        rig.systemctl("start", rig.unit)
        wait_until(rig.serving, timeout=60)
    assert "olo executor for agentturn serving" in rig.journal()


# ── The integrity limit (docs/olo/m4/ACTION_BOUNDARY.md §5): a reproduction, not a guarantee ───


def test_reproduction_a_business_process_can_present_a_stale_ledger_as_current(
    rig: Rig, home: Path
) -> None:
    """The executor cannot read the ledger: it compares the fingerprint the business side sends
    with the approved one, and the approved one is in every status reply.  The honest CLI reads
    the ledger and refuses (test_a_ledger_change_before_approval_is_refused); any process of the
    business's user that sends the approved fingerprint instead gets the approved draft written
    after the ledger moved.  What it cannot do is change the draft's recipient or text, approve
    it, or use the approval twice.  This is a blocker before Gmail writes are enabled."""
    rid = agent_proposes(rig, home)["request_id"]
    status = rig.raw(home, {"op": "status", "request_id": rid})
    assert rig.raw(
        home,
        {
            "op": "approve",
            "request_id": rid,
            "action_hash": status["action_hash"],
            "operator": OPERATOR,
            "passphrase": PASSPHRASE,
        },
    )["ok"]
    # The business user writes the ledger directly: no operator, no executor involved.
    assert rig.py(home, LEDGER, str(home), "confirm") in ("applied", "updated")
    assert rig.py(home, LEDGER, str(home), "basis") != status["action"]["basis"]
    done = rig.raw(
        home, {"op": "execute", "request_id": rid, "basis": status["action"]["basis"]}
    )
    assert done["ok"] and done["draft_id"] == f"local:{rid}"
    draft = json.loads((rig.root / "state" / "outbox" / f"{rid}.json").read_text())
    assert {k: draft[k] for k in status["action"]} == status[
        "action"
    ]  # still exactly as approved
