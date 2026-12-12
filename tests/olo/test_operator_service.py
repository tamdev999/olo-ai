"""The executor as a systemd service and the trusted installs around it (M4 batches 3 and 4):
the service's identity, restart after SIGKILL with a request pending and with one claimed, an
unavailable executor (brief step 10); the batch 3 reproduction of the ledger-integrity gap,
re-run against the corrected design; the operator command's protection from the business
agent; and the ledger owner running Hermes and ingestion from a root-owned install.

Rig, identities and method: tests/olo/operator_rig.py.  Needs root, Linux and a
running systemd (the WSL test host); skipped elsewhere, and none of this is evidence there.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Iterator

import pytest

from tests.olo.identities import (
    LEDGER,
    PROBE,
    TAMPER,
    Business,
    as_user,
    chown_tree,
    py,
    run,
    setpriv,
    stage_fixtures,
    stage_source,
)
from tests.olo.operator_rig import (
    NEEDS_SYSTEMD,
    OPERATOR,
    PASSPHRASE,
    Rig,
    agent_proposes,
    kill_and_wait_for_restart,
    ledger_fixture,
    no_passphrase_anywhere,
    rig_fixture,
)
from tests.waiting import wait_until

pytestmark = [pytest.mark.platforms("linux"), NEEDS_SYSTEMD]

#: A pass of the real worker over a fake mailbox, as the ledger owner, from the root-owned
#: install (argv: olo.db, the checkout: appended last, for the test's fake mailbox).  The
#: commitment stage reads no prose since X0.0, so the business's acceptance of ord-2's new slot
#: that the confirmation email accompanied (a new provider revision of its Calendar event) is
#: recorded by the ledger owner in the same process, from the same install.
INGEST = """
import json, sys
from pathlib import Path
sys.path.append(sys.argv[2])
import hermes_cli, olo.ledger, olo.runner, olo.store
from olo.commitments import CommitmentStageConfig
from olo.ledger import ProviderRevision, record
from olo.runner import run_source
from olo.store import connect
from tests.olo.test_s5_pipeline import Adapter, content
body = "Confirmed: order ORD-2 moved from 2024-04-15 to 2024-04-20."
thread = "18f2a0c4d6e8a002"
adapter = Adapter()
adapter.queue.append(content("m10", sent=True, body=body, day=10, thread=thread))
r = run_source(adapter, db_path=Path(sys.argv[1]), commitment=CommitmentStageConfig())
conn = connect(Path(sys.argv[1]))
key = "gcal:owner@biz.example:ord-2"
contact = conn.execute("SELECT contact_id FROM provider_records WHERE provider_key=?",
                       (key,)).fetchone()[0]
at = "2024-03-10T09:00:00+00:00"
applied = record(conn, ProviderRevision(
    provider_key=key, contact_id=contact, change="rescheduled", source_doc_id=f"{key}@{at}",
    source_kind="calendar.event.changed", occurred_at=at, slot_date="2024-04-20",
    organizer="business", notes="sig:c:m10"), recorded_at=at)
conn.commit()
conn.close()
print(json.dumps({"status": r.status, "error": r.error, "applied": applied.outcome.value,
                  "code": [m.__file__ for m in (hermes_cli, olo.ledger, olo.runner, olo.store)]}))
"""


@pytest.fixture(scope="module")
def rig() -> Iterator[Rig]:
    yield from rig_fixture()


@pytest.fixture()
def biz(rig: Rig, monkeypatch) -> Iterator[Business]:
    yield from ledger_fixture(rig, monkeypatch)


#: What a process of the business agent's user can do to its socket (argv: socket, business):
#: six requests abandoned before their replies, then as many stalled half-requests as it can
#: hold open, held until stdin closes.
HARASS = """
import json, socket, sys
path, business = sys.argv[1:3]
frame = json.dumps({"op": "pending", "business_id": business}).encode() + b"\\n"
for _ in range(6):
    s = socket.socket(socket.AF_UNIX)
    s.connect(path)
    s.sendall(frame)
    s.close()
held = []
for _ in range(20):
    try:
        s = socket.socket(socket.AF_UNIX)
        s.connect(path)
        s.sendall(b'{"op": "pro')
        held.append(s)
    except OSError:
        break
print(len(held), flush=True)
sys.stdin.read()
"""


def _status_line(pid: str, field: str) -> list[str]:
    line = next(
        x
        for x in Path(f"/proc/{pid}/status").read_text().splitlines()
        if x.startswith(field)
    )
    return line.split()[1:]


# ── 10: the service dies with a request pending, and with one claimed ─────────────────────────


def test_the_service_runs_as_the_executor_and_recovers_after_being_killed(
    rig: Rig, biz: Business
) -> None:
    import grp

    pid = rig.show("MainPID")
    assert int(_status_line(pid, "Uid:")[0]) == biz.exe.pw_uid
    assert rig.show("User") == biz.exe.pw_name
    # Its user's supplementary groups: the ledger group, through which it reads the ledger.
    assert str(grp.getgrnam(biz.ledger_group).gr_gid) in _status_line(pid, "Groups:")
    targets = [
        biz.root / "credentials" / "gmail_compose.json",
        biz.root / "state" / "exec.db",
        biz.root / "state" / "outbox",
        biz.cfg,
    ]
    assert py(biz.agent, PROBE, biz.agent_home, *map(str, targets)) == {
        str(t): "PermissionError" for t in targets
    }

    # Pending: proposed, then the service is killed; systemd restarts it and the request is there.
    pending_id = agent_proposes(rig)["request_id"]
    kill_and_wait_for_restart(rig)
    rc, listing = rig.operator("pending")
    assert rc == 0 and pending_id in listing
    rc, out = rig.operator(
        "approve", pending_id, "--operator", OPERATOR, answer=PASSPHRASE
    )
    assert rc == 0 and f"local:{pending_id}" in out

    # Claimed: the draft write fails after the claim, the service is killed, then retried.
    # Each stage answers a new request from the customer: one draft per ledger state (audit B1).
    biz.customer_asks_again("2026-12-20")
    claimed_id = agent_proposes(rig)["request_id"]
    outbox = biz.root / "state" / "outbox"
    outbox.chmod(0o500)  # the executor's own directory, made unwritable to it by root
    try:
        rc, out = rig.operator(
            "approve", claimed_id, "--operator", OPERATOR, answer=PASSPHRASE
        )
        assert (
            rc == 1
            and "WRITE FAILED" in out
            and "approved, but the draft is not recorded as created" in out
        )
        assert biz.state(claimed_id) == "claimed"
        kill_and_wait_for_restart(rig)
    finally:
        outbox.chmod(0o700)
    rc, out = rig.operator("execute", claimed_id)
    assert rc == 0 and f"Draft created (not sent): local:{claimed_id}" in out
    assert len([p for p in biz.outbox() if p.stem == claimed_id]) == 1
    rc, status = rig.operator("status", claimed_id)
    assert all(e in status for e in ("claimed", "write_failed", "executed"))

    # A complete draft whose recording was lost, an expired approval, a restart: recovered.
    biz.customer_asks_again("2026-12-21")
    lost_id = agent_proposes(rig)["request_id"]
    rc, out = rig.operator(
        "approve", lost_id, "--operator", OPERATOR, answer=PASSPHRASE
    )
    assert rc == 0, out
    with biz.exec_db() as db:  # as if killed between the draft and its record
        db.execute(
            "UPDATE requests SET state='claimed', result=NULL,"
            " expires_at='2020-01-01T00:00:00+00:00' WHERE request_id=?",
            (lost_id,),
        )
    kill_and_wait_for_restart(rig)
    rc, status = rig.operator("status", lost_id)
    assert rc == 0 and "state executed" in status and "executed: recovered" in status
    assert len([p for p in biz.outbox() if p.stem == lost_id]) == 1

    # Stopped: every command says so, and nothing is decided.
    rig.systemctl("stop", rig.unit)
    try:
        rc, out = rig.operator("pending")
        assert rc == 3 and "EXECUTOR UNAVAILABLE" in out
        rc, out = rig.agent_cli("pending")
        assert rc == 3 and "EXECUTOR UNAVAILABLE" in out
    finally:
        rig.systemctl("start", rig.unit)
        wait_until(rig.serving, timeout=60)
    assert "olo executor for agentturn serving the business on" in rig.journal()


# ── An undetermined outcome, settled by the operator from what the outbox verifies ───────────


def test_the_operator_reconciles_an_undetermined_request_with_the_installed_command(
    rig: Rig, biz: Business
) -> None:
    rid = agent_proposes(rig)["request_id"]
    rc, out = rig.operator("approve", rid, "--operator", OPERATOR, answer=PASSPHRASE)
    assert rc == 0, out
    draft = biz.root / "state" / "outbox" / f"{rid}.json"
    good = draft.read_bytes()
    # What an interrupted execution with something else under the request's name leaves.
    draft.write_bytes(b'{"partial')
    with biz.exec_db() as db:
        db.execute(
            "UPDATE requests SET state='claimed', result=NULL WHERE request_id=?",
            (rid,),
        )
    rc, out = rig.operator("execute", rid)
    assert rc == 1 and "RECONCILIATION REQUIRED" in out
    rc, status = rig.operator("status", rid)
    assert "Outbox      something that is not this request's approved draft" in status
    rc, out = rig.operator("reconcile", rid, "--operator", OPERATOR, answer=PASSPHRASE)
    assert rc == 1 and "UNRESOLVED" in out and draft.read_bytes() == b'{"partial'
    draft.write_bytes(good)  # the operator restores the executor's draft
    rc, out = rig.operator("reconcile", rid, "--operator", OPERATOR, answer=PASSPHRASE)
    assert rc == 0 and f"Recorded executed: draft local:{rid}" in out, out
    rc, status = rig.operator("status", rid)
    assert "state executed" in status and f"reconciled by {OPERATOR}" in status
    no_passphrase_anywhere(rig, out, status)


def test_an_operator_authenticated_by_its_login_approves_by_typing_the_word_on_a_terminal(
    rig: Rig, biz: Business
) -> None:
    """``enroll --os-auth``: no passphrase is asked or kept; the decision is still typed by a
    person on a terminal, as the operator's own user, and nothing else changes."""
    from olo.executor import install

    enrolled = run(
        [
            *setpriv(biz.exe),
            *install.launch_argv(
                biz.root,
                "enroll",
                str(biz.cfg),
                "solo",
                biz.operator.pw_name,
                "--os-auth",
            ),
        ],
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        input="",
    )
    assert enrolled.returncode == 0, enrolled.stderr
    assert "authenticated by that OS user alone" in enrolled.stdout
    rid = agent_proposes(rig)["request_id"]
    confirm = b"to confirm as operator solo"

    piped = rig.operator_piped("approve", rid, "--operator", "solo", stdin="approve\n")
    assert piped.returncode == 1 and "NO TERMINAL" in piped.stderr
    rc, out = rig.operator(
        "approve", rid, "--operator", "solo", answer="yes", prompt=confirm
    )
    assert rc == 1 and "NOT CONFIRMED" in out and "Passphrase" not in out, out
    rc, status = rig.operator("status", rid)
    assert "state proposed" in status
    assert not (biz.root / "state" / "outbox" / f"{rid}.json").exists()

    rc, out = rig.operator(
        "approve", rid, "--operator", "solo", answer="approve", prompt=confirm
    )
    assert rc == 0 and f"Draft created (not sent): local:{rid}" in out, out
    assert "Passphrase" not in out
    rc, status = rig.operator("status", rid)
    assert "state executed" in status and "approved by: solo" in status, status


# ── The business agent's user cannot take the executor down or hold up the operator ──────────


def test_the_business_agent_cannot_stop_the_service_or_hold_up_the_operator(
    rig: Rig, biz: Business
) -> None:
    """Audit V2, under real users and systemd: before, each abandoned request killed the
    executor (BrokenPipeError; five restarts in ten seconds stop the unit for good), and each
    stalled connection held the loop, operator socket included, for ten seconds."""
    import subprocess

    from tests.olo.identities import env as user_env

    pid, restarts = rig.show("MainPID"), rig.show("NRestarts")
    rid = agent_proposes(rig)["request_id"]
    harass = subprocess.Popen(
        [
            *setpriv(biz.agent),
            sys.executable,
            "-c",
            HARASS,
            str(biz.sock),
            biz.business_id,
        ],
        env=user_env(biz.agent_home),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        held = int(harass.stdout.readline())
        assert held >= 1  # stalled half-requests, still open
        began = time.monotonic()
        rc, out = rig.operator(
            "approve", rid, "--operator", OPERATOR, answer=PASSPHRASE
        )
        took = time.monotonic() - began
        assert rc == 0 and f"Draft created (not sent): local:{rid}" in out, out
        assert took < 30, took  # before: ten seconds per stalled connection ahead of it
    finally:
        harass.stdin.close()
        harass.wait(timeout=30)
    assert rig.show("MainPID") == pid  # the same process: never killed, never restarted
    assert rig.show("NRestarts") == restarts


# ── The batch 3 reproduction, re-run: the gap is closed ────────────────────────────────────────


def test_reproduction_a_business_process_can_no_longer_execute_against_a_changed_ledger(
    rig: Rig, biz: Business
) -> None:
    """Batch 3 showed that a process of the business's user could approve over the business
    socket, move the ledger, and send the approved fingerprint to get the draft written after
    the ledger moved.  The same steps now: the agent's identity can neither approve, nor write
    the ledger, nor execute, nor supply a fingerprint, and when the ledger owner moves the
    ledger the executor sees it itself."""
    rid = agent_proposes(rig)["request_id"]
    status = biz.agent_call({"op": "status", "request_id": rid})
    approval = {
        "op": "approve",
        "request_id": rid,
        "action_hash": status["action_hash"],
        "operator": OPERATOR,
        "passphrase": PASSPHRASE,
    }
    # 1. The approval, from the agent's identity, with the operator's passphrase: refused.
    assert biz.agent_call(approval)["code"] == "not_permitted"
    assert (
        "Permission denied" in biz.agent_call(approval, sock=biz.op_sock)["unavailable"]
    )
    assert biz.state(rid) == "proposed"
    # The operator approves (without executing yet).
    assert biz.operator_call(approval)["ok"]

    # 2. The agent's identity writes the ledger: refused by the kernel and by SQLite.
    moved = as_user(
        biz.agent,
        [sys.executable, "-c", LEDGER, str(biz.owner_home), "confirm"],
        biz.agent_home,
    )
    assert moved.returncode != 0
    tampered = py(biz.agent, TAMPER, biz.agent_home, str(biz.ledger))
    assert {k: v for k, v in tampered.items() if v == "ok"} == {"read": "ok"}
    assert biz.basis() == status["action"]["basis"]

    # 3. Execution with the approved fingerprint, from the agent's identity: refused.
    with_basis = biz.agent_call(
        {"op": "execute", "request_id": rid, "basis": status["action"]["basis"]}
    )
    assert with_basis["code"] == "bad_request"  # an execution carries no ledger state
    assert (
        biz.agent_call({"op": "execute", "request_id": rid})["code"] == "not_permitted"
    )
    assert biz.state(rid) == "approved"

    # 4. The ledger owner moves the ledger (a legitimate change): the executor reads it itself.
    assert biz.owner_py(LEDGER, str(biz.owner_home), "confirm") in (
        "applied",
        "updated",
    )
    rc, out = rig.operator("execute", rid)
    assert rc == 1 and "STALE" in out and "ledger changed since approval" in out
    assert biz.state(rid) == "refused"
    assert not (biz.root / "state" / "outbox" / f"{rid}.json").exists()


# ── The operator command cannot be altered by the business agent ──────────────────────────────


def test_the_business_agent_cannot_alter_the_operator_command(
    rig: Rig, biz: Business
) -> None:
    from olo.executor import install

    code = biz.root / "code" / "olo"
    targets = [
        biz.root / "bin" / "olo-operator",
        code / "executor" / "operator.py",
        code / "executor" / "client.py",
        code / "executor" / "protocol.py",
        code / "executor" / "ledger_view.py",
        code / "verified_reply.py",
        biz.cfg,
    ]
    assert py(biz.agent, PROBE, biz.agent_home, *map(str, targets)) == {
        str(t): "PermissionError" for t in targets
    }
    replace = as_user(
        biz.agent,
        [
            sys.executable,
            "-c",
            "import os, sys; os.replace(sys.argv[1], sys.argv[1] + '.x')",
            str(biz.root / "bin" / "olo-operator"),
        ],
        biz.agent_home,
    )
    assert replace.returncode != 0 and "PermissionError" in replace.stderr

    # Code the agent's identity can write (the checkout is world-writable on this host) is never
    # imported: a planted package on PYTHONPATH and in the working directory is ignored.
    evil = rig.base / "evil"
    (evil / "olo" / "executor").mkdir(parents=True)
    (evil / "olo" / "__init__.py").write_text("print('PLANTED')\n")
    (evil / "olo" / "executor" / "__init__.py").write_text("print('PLANTED')\n")
    (evil / "olo" / "executor" / "operator.py").write_text(
        "raise SystemExit('PLANTED')\n"
    )
    chown_tree(evil, biz.agent.pw_uid, biz.agent.pw_gid)
    evil.chmod(0o755)
    planted = run(
        [*setpriv(biz.operator), biz.operator_cmd, "pending"],
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONPATH": str(evil)},
        cwd=evil,
    )
    assert planted.returncode == 0 and "PLANTED" not in planted.stdout + planted.stderr
    origins = run(
        [
            *setpriv(biz.operator),
            str(install.trusted_python(biz.root)),
            "-c",
            "import json, olo.executor.operator as o, olo.executor.client as c;"
            " print(json.dumps([o.__file__, c.__file__]))",
        ],
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(evil)},
        cwd=evil,
    )
    assert origins.returncode == 0, origins.stderr
    # <root>/code is the link to the active release (task 4 N6); boot imports its real path.
    release = os.path.realpath(biz.root / "code")
    assert all(p.startswith(release + "/") for p in json.loads(origins.stdout))


# ── The ledger owner runs from a root-owned install ───────────────────────────────────────────


def test_the_ledger_owner_ingests_from_a_root_owned_install_and_the_executor_sees_it(
    rig: Rig, biz: Business
) -> None:
    from olo.executor import install

    hermes = install.install_app(
        rig.base / "trusted", python=sys.executable, source=stage_source(biz.source)
    )
    # The link to the active release (task 4 N6); boot imports its real path.
    app = Path(os.path.realpath(rig.base / "trusted" / "app"))
    owner_env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(biz.owner_home),
        "HERMES_HOME": str(biz.owner_home),
        "LANG": "C.UTF-8",
        "TERM": "dumb",
    }
    targets = [hermes, app / "olo" / "ledger.py", app / "olo" / "runner.py"]
    assert py(biz.agent, PROBE, biz.agent_home, *map(str, targets)) == {
        str(t): "PermissionError" for t in targets
    }

    status = run([*setpriv(biz.owner), str(hermes), "olo", "status"], env=owner_env)
    assert status.returncode == 0, status.stdout + status.stderr

    # A proposal, approved; then the ledger owner's pass over its mailbox, and its record of
    # the business's acceptance of ord-2's new slot.
    rid = agent_proposes(rig)["request_id"]
    assert biz.operator_call(
        {
            "op": "approve",
            "request_id": rid,
            "action_hash": biz.agent_call({"op": "status", "request_id": rid})[
                "action_hash"
            ],
            "operator": OPERATOR,
            "passphrase": PASSPHRASE,
        }
    )["ok"]
    ingested = run(
        [
            *setpriv(biz.owner),
            str(install.trusted_python(rig.base / "trusted")),
            "-c",
            INGEST,
            str(biz.ledger),
            # The fixture as a root-owned copy: olo-boot runs no code from the checkout.
            str(stage_fixtures(rig.base / "fixtures", "tests.olo.test_s5_pipeline")),
        ],
        env=owner_env,
    )
    assert ingested.returncode == 0, ingested.stderr[-3000:]
    result = json.loads(ingested.stdout.strip().splitlines()[-1])
    assert result["status"] == "succeeded" and result["applied"] == "updated", result
    assert all(p.startswith(str(app) + "/") for p in result["code"]), result["code"]

    # The executor reads the change itself.
    rc, out = rig.operator("execute", rid)
    assert rc == 1 and "STALE" in out
    # The ledger keeps its sharing after the owner's writes: group read, never write.
    for p in (biz.ledger, Path(f"{biz.ledger}-wal"), Path(f"{biz.ledger}-shm")):
        assert p.exists() and p.stat().st_mode & 0o777 == 0o640, p
    assert (biz.ledger.parent.stat().st_mode & 0o7777) == 0o2750
