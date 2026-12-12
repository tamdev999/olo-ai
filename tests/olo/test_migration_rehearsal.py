"""The protected-host migration (docs/olo/m4/MIGRATION_RUNBOOK.md), rehearsed in order on a
home shaped like the M3 host's, under real Linux users and systemd.

The M3 ledger owner's home as the read-only inventory found it (runbook §1): the ledger inside
the home, not shared; the empty legacy operator tables an older Olo created, so the scrub is
still due; Google read credentials and a Gmail checkpoint in ``olo/``; the Olo plugin linked
into the checkout every WSL user can write (``/mnt/c``); ingestion shims written from that
checkout.  Built from sanitized fixtures (``tests.olo.live_agent.turn``: Alice's ord-2 Calendar event
awaits the business's response, and her email about it is in a Gmail thread of the business
mailbox), with a loopback Google fake
serving that mailbox and its calendar.

The runbook's steps run in order, each as the identity that runs it in production: backup,
install, the plugin link re-pointed, the owner's scrub, sharing, the executor provisioned with
the business mailbox on the local outbox, operator enrolment, the agent linked, a draft
approved and its duplicate refused across a crash, the shims rescheduled onto the trusted
interpreter and run by the systemd timer, and rollback to the backup.  What other modules
prove in general (the isolation matrix, cross-business and cross-operator refusal, the scrub's
crash points, the scheduler under a hostile environment, the backup tool's own contract) is not
repeated: this module proves the migration composes them on M3's shape, and covers what only
the migration has: the plugin link, the old shims, the preserved checkpoint and credentials,
and the backup as the rollback boundary.

Each test is one phase and depends on the ones before it.  Needs root, Linux and a running
systemd (the WSL test host); skipped elsewhere, and none of it is evidence there.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
from contextlib import ExitStack, closing
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

import pytest

from tests.olo.identities import (
    MAILBOX,
    PROBE,
    REPO,
    TAMPER,
    Business,
    as_user,
    chown_tree,
    identities,
    py,
    roles,
    run,
    stage_source,
)
from tests.olo.operator_rig import (
    BIZ,
    NEEDS_SYSTEMD,
    OPERATOR,
    PASSPHRASE,
    SUBJECT,
    Rig,
    agent_proposes,
    kill_and_wait_for_restart,
)
from tests.olo.test_trusted_runtime import DUE, PAYLOAD
from tests.waiting import wait_until

pytestmark = [pytest.mark.platforms("linux"), NEEDS_SYSTEMD]

TOOL = REPO / "scripts" / "olo" / "m4" / "migration_backup.py"
ALIAS = "biz"  # the Google credential alias: ingestion source gmail_biz, the mailbox's
GMAIL, GCAL = f"gmail_{ALIAS}", f"gcal_{ALIAS}"
assert GMAIL == MAILBOX[1]

#: The ledger's authoritative content: what the migration must carry over unchanged.
AUTHORITATIVE = (
    "contacts",
    "contact_identifiers",
    "provider_records",
    "provider_record_versions",
    "signals",
    "sync_checkpoints",
    "gmail_message_state",
    "hindsight_projection",
    "olo_bindings",
)

#: As the ledger owner, stdlib only: each table's row count and content digest, and which
#: legacy operator tables exist (argv: olo.db, tables...).
DIGEST = """
import hashlib, json, sqlite3, sys
c = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True)
names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
out = {}
for t in sys.argv[2:]:
    if t in names:
        rows = sorted(repr(r) for r in c.execute(f'SELECT * FROM "{t}"'))
        out[t] = [len(rows), hashlib.sha256("\\n".join(rows).encode()).hexdigest()]
out["legacy"] = sorted(names & {"operator_credentials", "operator_grants"})
print(json.dumps(out))
"""

#: As the ledger owner: signals per ingestion source (argv: olo.db).
SOURCES = """
import json, sqlite3, sys
c = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True)
print(json.dumps(dict(c.execute("SELECT source, COUNT(*) FROM signals GROUP BY source"))))
"""

#: As the ledger owner: the legacy operator tables an older Olo created, empty as on the M3
#: host (argv: olo.db).
LEGACY = """
import json, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.executescript('''
CREATE TABLE operator_credentials (actor TEXT PRIMARY KEY, salt BLOB NOT NULL,
  key_hash BLOB NOT NULL, iterations INTEGER NOT NULL, enrolled_at TEXT NOT NULL,
  enrolled_by TEXT NOT NULL, revoked_at TEXT);
CREATE TABLE operator_grants (grant_id TEXT PRIMARY KEY, actor TEXT NOT NULL,
  secret_hash TEXT NOT NULL, issued_at TEXT NOT NULL, expires_at TEXT NOT NULL);''')
c.close()
print(json.dumps(True))
"""

JOBS = (
    "import json; from cron.jobs import list_jobs;"
    " print(json.dumps(list_jobs(include_disabled=True)))"
)


@dataclass
class Host:
    """The rehearsal host: one business's identities, its M3-shaped home, the install."""

    base: Path
    biz: Business
    fake: object  # the loopback Google mailbox and calendar
    checkout: Path  # world-writable, as /mnt/c is in WSL
    marks: Path  # where planted checkout code leaves a marker if it ever runs
    before: dict  # the ledger's digests as M3 left it
    install: Path
    backup: Path
    rig: Optional[Rig] = None

    @property
    def hermes(self) -> Path:
        return self.install / "bin" / "hermes"

    @property
    def trusted_python(self) -> Path:
        from olo.executor import install

        return install.trusted_python(self.install)

    def owner(self, *argv: str) -> subprocess.CompletedProcess:
        return as_user(self.biz.owner, [*argv], self.biz.owner_home)

    def digests(self, db: Path) -> dict:
        return py(self.biz.owner, DIGEST, self.biz.owner_home, str(db), *AUTHORITATIVE)  # type: ignore[return-value]

    def sources(self) -> dict:
        return py(self.biz.owner, SOURCES, self.biz.owner_home, str(self.biz.ledger))  # type: ignore[return-value]

    def ran(self) -> dict[str, str]:
        return {p.name: p.read_text() for p in self.marks.iterdir()}


def _tool(*args: object) -> tuple[int, dict]:
    r = run([sys.executable, "-I", "-S", str(TOOL), *map(str, args)], timeout=300)
    return r.returncode, json.loads(r.stdout.strip().splitlines()[-1])


def _m3_home(biz: Business, fake, checkout: Path) -> None:
    """What M3 left in the ledger owner's home, beyond the business itself (built by the
    caller): credentials, a caught-up Gmail checkpoint, the plugin linked into the writable
    checkout and ingestion shims written from it; then owned by the owner, private."""
    from olo.google.credentials import credential_lock, save_credentials
    from olo.hermes_plugin.schedule import shim_source, write_shim

    home = biz.owner_home
    with credential_lock(ALIAS):
        save_credentials(fake.make_credentials(ALIAS, gmail_readonly=True))
    # Closed here, not when collected: a writer's last close removes -wal and -shm, which
    # would lock the ledger's readers out at whatever later moment that happened.
    with closing(sqlite3.connect(home / "olo" / "olo.db")) as db, db:
        caught_up = db.execute(
            "UPDATE sync_checkpoints SET cursor=? WHERE source=?",
            (fake.gmail.current_history_id, GMAIL),
        )
        assert caught_up.rowcount == 1
    shutil.rmtree(home / "plugins" / "olo")
    (home / "plugins" / "olo").symlink_to(checkout / "olo" / "hermes_plugin")
    (home / "scripts").mkdir(mode=0o700)
    for source, extra in (("gmail", ""), ("gcal", ", '--option', 'lookback_days=7'")):
        argv = f"['--source', '{source}', '--option', 'account={ALIAS}'{extra}]"
        write_shim(
            home / "scripts" / f"olo_monitor_{source}_{ALIAS}.py",
            shim_source(
                str(checkout),
                f"import olo.runner as _r\n\nraise SystemExit(_r.main({argv}))\n",
            ),
        )
    chown_tree(home, biz.owner.pw_uid, biz.owner.pw_gid)
    for p in home.rglob("*"):
        if not p.is_symlink():
            p.chmod(p.stat().st_mode & 0o700)
    home.chmod(0o700)
    py(biz.owner, LEGACY, home, str(home / "olo" / "olo.db"))
    assert not (home / "olo_private").exists()  # as on the host: no scrub has run


def _writable_checkout(base: Path, marks: Path, anyone) -> Path:
    """The checkout as WSL exposes /mnt/c: anyone's, writable by all, with code in the Olo
    plugin and the ingestion runner that leaves a marker if it ever runs."""
    checkout = stage_source(base / "checkout")
    for p in [checkout, *checkout.rglob("*")]:
        os.lchown(p, anyone.pw_uid, anyone.pw_gid)
        p.chmod(0o777 if p.is_dir() else 0o666)
    return checkout


def _plant(checkout: Path, marks: Path) -> None:
    plugin = checkout / "olo" / "hermes_plugin" / "__init__.py"
    plugin.write_text(
        plugin.read_text() + PAYLOAD.format(marks=str(marks), name="checkout_plugin")
    )
    runner = checkout / "olo" / "runner.py"
    runner.write_text(
        PAYLOAD.format(marks=str(marks), name="checkout_runner") + runner.read_text()
    )


@pytest.fixture(scope="module")
def host() -> Iterator[Host]:
    from hermes_cli import plugins
    from tests.olo.fake_google import FakeGoogleServer
    from tests.olo.live_agent import turn

    # Not under /tmp: the executor unit's PrivateTmp would hide it from the service.
    base = Path("/var/lib") / f"olo-migr-test-{secrets.token_hex(3)}"
    base.mkdir(mode=0o755)
    h: Optional[Host] = None
    try:
        users, groups = roles("m")
        with identities(users, groups) as ids, ExitStack() as stack:
            biz = Business(base, ids, "m", BIZ)
            marks = base / "marks"
            marks.mkdir()
            marks.chmod(0o1777)
            checkout = _writable_checkout(base, marks, biz.agent)
            fake = stack.enter_context(FakeGoogleServer(email=MAILBOX[0]))
            mp = stack.enter_context(pytest.MonkeyPatch.context())
            biz.owner_home.mkdir()
            mp.setenv("HERMES_HOME", str(biz.owner_home))
            plugins._reset_plugin_managers_for_tests()
            stack.enter_context(
                turn.business(biz.owner_home)
            )  # its Hindsight serves on
            plugins._reset_plugin_managers_for_tests()
            _m3_home(biz, fake, checkout)
            _plant(checkout, marks)
            h = Host(
                base=base,
                biz=biz,
                fake=fake,
                checkout=checkout,
                marks=marks,
                before={},
                install=base / "install",
                backup=base / "backup",
            )
            h.before = h.digests(biz.owner_home / "olo" / "olo.db")
            assert h.before["legacy"] == ["operator_credentials", "operator_grants"]
            try:
                yield h
            finally:
                if h.rig is not None:  # the service stops before its users are deleted
                    h.rig.close()
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ── Runbook §5 staging ────────────────────────────────────────────────────────────────────


def test_the_backup_is_taken_before_anything_changes(host: Host) -> None:
    rc, out = _tool("backup", host.biz.owner_home, host.backup)
    assert rc == 0 and out["ok"], out  # 3 would mean a process held a database open
    assert out["databases"]["olo/olo.db"] == "ok"
    assert _tool("verify", host.backup) == (0, {"ok": True, "problems": []})


def test_the_trusted_launcher_refuses_the_m3_plugin_link_into_the_checkout(
    host: Host,
) -> None:
    """Hermes loads the profile's plugins from the home, and M3's link points into the
    writable checkout.  Installed, the trusted launcher refuses to read the plugin there (until
    the boot judged plugins, it ran the checkout's plugin as the ledger owner): nothing of the
    checkout runs, and the refusal names it, until the link is re-pointed."""
    from olo.executor import install

    assert (
        install.install_app(host.install, source=stage_source(host.biz.source))
        == host.hermes
    )
    r = host.owner(str(host.hermes), "olo", "--help")
    assert host.ran() == {}
    assert r.returncode != 0, r.stdout
    assert "refusing to run untrusted code" in r.stderr, r.stderr[-3000:]
    assert str(host.checkout / "olo" / "hermes_plugin") in r.stderr


# ── Runbook §6 cutover ────────────────────────────────────────────────────────────────────


def test_re_pointed_the_owner_scrubs_the_ledger_and_shares_it_unchanged(
    host: Host,
) -> None:
    from olo.executor import install

    biz = host.biz
    with pytest.raises(RuntimeError, match="may still be in its files"):
        install.share_ledger(
            biz.owner_home,
            biz.ledger_dir,
            owner=biz.owner.pw_name,
            group=biz.ledger_group,
        )
    assert not (biz.owner_home / "olo").is_symlink() and not biz.ledger_dir.exists()

    link = biz.owner_home / "plugins" / "olo"
    link.unlink()
    link.symlink_to(host.install / "app" / "olo" / "hermes_plugin")
    os.lchown(link, biz.owner.pw_uid, biz.owner.pw_gid)
    status = host.owner(str(host.hermes), "olo", "status")
    assert status.returncode == 0, status.stdout + status.stderr
    assert host.ran() == {}

    assert (
        install.share_ledger(
            biz.owner_home,
            biz.ledger_dir,
            owner=biz.owner.pw_name,
            group=biz.ledger_group,
        )
        == biz.ledger
    )
    after = host.digests(biz.ledger)
    assert after["legacy"] == []
    assert {t: after[t] for t in AUTHORITATIVE if t in host.before} == {
        t: host.before[t] for t in AUTHORITATIVE if t in host.before
    }
    private = biz.owner_home / "olo_private"
    assert (
        private.stat().st_mode & 0o777,
        (private / "operators.db").stat().st_mode & 0o777,
    ) == (
        0o700,
        0o600,
    )
    assert biz.ledger_dir.stat().st_mode & 0o7777 == 0o2750
    for f in (biz.ledger, Path(f"{biz.ledger}-wal"), Path(f"{biz.ledger}-shm")):
        assert f.stat().st_mode & 0o777 == 0o640, f
    # The Google read grant moved with the ledger and stays the owner's alone.
    creds = biz.ledger_dir / "credentials"
    assert py(biz.agent, PROBE, host.base, str(creds)) == {
        str(creds): "PermissionError"
    }


def test_the_executor_starts_on_the_local_outbox_with_the_ingested_mailbox(
    host: Host,
) -> None:
    from olo.executor import install

    biz = host.biz
    [cred] = (biz.ledger_dir / "credentials" / "google").glob(f"{ALIAS}*.json")
    assert json.loads(cred.read_text())["email_address"] == MAILBOX[0]
    assert {s for s in host.sources() if s.startswith("gmail_")} == {MAILBOX[1]}
    install.provision(
        biz.root,
        biz.business_id,
        exec_user=biz.exe.pw_name,
        agent_user=biz.agent.pw_name,
        operator_users=[biz.operator.pw_name],
        operator_group=biz.operator.pw_name,
        ledger=biz.ledger,
        outbox=True,
        source=stage_source(biz.source),
        mailbox=MAILBOX,
    )
    cfg = json.loads(biz.cfg.read_text())
    assert cfg["gmail"] == {"account": MAILBOX[0], "source": MAILBOX[1]}
    assert cfg.get("draft_writer", "local") == "local"
    assert not (biz.root / "credentials" / "gmail_compose.json").exists()
    biz.enroll(OPERATOR, PASSPHRASE)
    host.rig = Rig(host.base, biz)
    host.rig.start()
    biz.link_agent()


# ── Runbook §7 validation ─────────────────────────────────────────────────────────────────


def test_one_draft_per_ledger_state_survives_an_executor_crash(host: Host) -> None:
    rig, biz = host.rig, host.biz
    assert rig is not None
    rid = agent_proposes(rig)["request_id"]
    rc, out = rig.operator("approve", rid, "--operator", OPERATOR, answer=PASSPHRASE)
    assert rc == 0 and f"local:{rid}" in out, out
    [draft] = biz.outbox()
    assert draft.stem == rid
    again = {
        "op": "fixture_propose",
        "commitment_id": biz.ord2(),
        "subject": SUBJECT,
        "body": "A second reply to the same request.",
    }
    assert biz.agent_call(again)["code"] == "draft_exists"
    kill_and_wait_for_restart(rig)
    assert biz.agent_call(again)["code"] == "draft_exists"
    assert biz.outbox() == [draft]
    rc, status = rig.operator("status", rid)
    assert rc == 0 and "executed" in status, status


def test_each_identity_stays_inside_its_boundary(host: Host) -> None:
    biz = host.biz
    refused = {
        "sql_write": "OperationalError",  # attempt to write a readonly database
        "db_write": "PermissionError",
        "wal_write": "PermissionError",
        "shm_write": "PermissionError",
        "replace": "PermissionError",
        "plant": "PermissionError",
        "read": "ok",
    }
    assert py(biz.agent, TAMPER, biz.agent_home, str(biz.ledger)) == refused
    assert py(biz.exe, TAMPER, biz.agent_home, str(biz.ledger)) == refused
    closed = [
        biz.root / "state",
        biz.root / "op",
        biz.cfg,
        biz.owner_home,
        biz.ledger_dir / "credentials",
    ]
    assert py(biz.agent, PROBE, biz.agent_home, *map(str, closed)) == {
        str(p): "PermissionError" for p in closed
    }
    answer = biz.agent_call({"op": "pending"}, sock=biz.op_sock)
    assert "Permission denied" in answer["unavailable"], answer


def test_the_rescheduled_jobs_run_on_the_trusted_interpreter_from_the_timer(
    host: Host,
) -> None:
    from olo.executor import install

    biz = host.biz
    setup = [
        str(host.hermes),
        "olo",
        "setup",
        "--option",
        f"account={ALIAS}",
        "--schedule",
    ]
    kept = host.owner(*setup, "--source", "gmail")
    assert (
        kept.returncode == 1 and "already exists" in kept.stderr
    )  # M3's shim is not reused
    for extra in (
        ["--source", "gmail"],
        ["--source", "gcal", "--option", "lookback_days=7"],
    ):
        made = host.owner(*setup, *extra, "--force")
        assert made.returncode == 0, made.stdout + made.stderr
    listed = host.owner(str(host.trusted_python), "-c", JOBS)
    assert listed.returncode == 0, listed.stderr
    jobs = {
        j["name"]: j
        for j in json.loads(listed.stdout.strip().splitlines()[-1])
        if j["name"] in (f"olo-gmail-{ALIAS}", f"olo-gcal-{ALIAS}")
    }
    assert {j["interpreter"] for j in jobs.values()} == {str(host.trusted_python)}
    assert len(jobs) == 2

    host.fake.gmail.add_message("after-cutover", subject="New order", to=MAILBOX[0])
    host.fake.calendar.add_event("ev-after-cutover", summary="Delivery ORD-5")
    before = host.sources()
    units = install.scheduler_units(
        host.install, biz.owner.pw_name, biz.owner_home, every="2s"
    )
    unit_dir = Path("/etc/systemd/system")
    service, timer = sorted(units)
    # The loopback fake serves in this process's network namespace (the runner may give the
    # suite its own); the tick joins it, and nothing else about the unit changes.
    units[service] += f"NetworkNamespacePath=/proc/{os.getpid()}/ns/net\n"
    try:
        for name, text in units.items():
            (unit_dir / name).write_text(text)
        assert run(["systemctl", "daemon-reload"]).returncode == 0
        assert run(["systemctl", "start", timer]).returncode == 0
        for job in jobs.values():
            due = host.owner(str(host.trusted_python), "-c", DUE, job["id"])
            assert due.returncode == 0, due.stderr
        wait_until(
            lambda: (
                (now := host.sources()).get(GMAIL, 0) > before[GMAIL]
                and now.get(GCAL, 0) > before.get(GCAL, 0)
            ),
            timeout=120,
            what="the timer's ticks ingest the new mail and calendar entry",
        )
    finally:
        run(["systemctl", "stop", timer, service])
        for name in units:
            (unit_dir / name).unlink(missing_ok=True)
        run(["systemctl", "daemon-reload"])
        run(["systemctl", "reset-failed", service])
    assert host.ran() == {}  # neither the checkout's plugin nor its runner ran


# ── Runbook §8 rollback ───────────────────────────────────────────────────────────────────


def test_rollback_restores_the_home_as_the_backup_holds_it(host: Host) -> None:
    """The backup is the rollback boundary: it restores M3's ledger exactly, and what the
    ledger recorded after the cutover is not in it (the runbook reconciles that by hand)."""
    biz, rig = host.biz, host.rig
    assert rig is not None
    biz.customer_asks_again("2026-12-21")  # recorded after the cutover
    rig.close()
    restored = host.base / "restored"
    assert _tool("restore", host.backup, restored) == (0, {"ok": True, "problems": []})
    assert host.digests(restored / "olo" / "olo.db") == host.before
    live = host.digests(biz.ledger)
    assert live["provider_record_versions"][0] == host.before["provider_record_versions"][0] + 1
    assert (restored / "olo").is_dir() and not (restored / "olo").is_symlink()
    assert os.readlink(restored / "plugins" / "olo") == str(
        host.checkout / "olo" / "hermes_plugin"
    )  # M3's link, as it was: re-pointing is the first step of any retry
    assert (restored / "olo" / "olo.db").stat().st_uid == biz.owner.pw_uid
