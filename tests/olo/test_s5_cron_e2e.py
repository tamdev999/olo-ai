"""The installed S5 pipeline end to end: `hermes olo setup` writes the shim,
`hermes cron` runs it, and Gmail → SQLite → Rolodex → ledger → Hindsight
projection happens with no test-only launcher.  An email records no
provider record: the ledger is seeded where a test needs one.

Real Hermes CLI subprocesses against a temporary HERMES_HOME; Google and
Hindsight are loopback fakes (tests/olo/fake_google.py,
tests/olo/fake_s5_services.py).  No network, no paid calls.

Also proves the post-audit operational contract on that same installed path:
* disabled by default — a plain `setup` writes no S5 argument;
* a degraded run (Google or Hindsight down) is not reported as a success,
  and `hermes olo status` shows why.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from tests.olo.fake_google import FakeGoogleServer
from tests.olo.fake_s5_services import FakeHindsight
from tests.olo.test_google_cron_e2e import (
    _cron_run_and_wait,
    _enable_plugin,
    _install_plugin,
    _parse_job_id,
    _repo_root,
    _run,
    _save_creds,
)

pytestmark = pytest.mark.not_integration

BIZ, BANK, TENANT_KEY = "biz", "olo-biz", "tenant-key-for-tests-only"
OWNER = "test@example.com"                 # the connected account (FakeGoogleServer email)
PASSAGE = "ORD-501 delivery confirmed for 2026-06-10"


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    h = tmp_path / "hermes_home"
    h.mkdir()
    _install_plugin(h, _repo_root())
    _enable_plugin(h)
    return h


def _business(home: Path, hindsight: FakeHindsight) -> Path:
    """What setup.sh leaves for a business: port registry and tenant key."""
    registry = home / "hindsight_port_registry.json"
    registry.write_text(json.dumps({BIZ: {"port": hindsight.port, "bank_id": BANK}}), encoding="utf-8")
    env = home / "businesses" / BIZ / ".env"
    env.parent.mkdir(parents=True)
    env.write_text(f"HINDSIGHT_API_TENANT_API_KEY={TENANT_KEY}\n", encoding="utf-8")
    return registry


def _setup_s5(home: Path, registry: Path, *extra: str):
    return _run(["olo", "setup", "--source", "gmail", "--option", "account=acme",
                 "--enable-commitments", "--enable-projection", "--business-id", BIZ,
                 "--bank-id", BANK, "--projection-max-docs", "20", "--projection-max-prose-docs", "8",
                 "--projection-budget-usd", "1.0", "--own-email", OWNER,
                 "--hindsight-registry", str(registry), *extra], home)


def _cron(home: Path) -> str:
    r = _run(["cron", "create", "every 5m", "--name", "olo-gmail-acme",
              "--script", "olo_monitor_gmail_acme.py", "--no-agent", "--deliver", "local"], home)
    assert r.returncode == 0, r.stderr
    job = _parse_job_id(r.stdout)
    assert job
    return job


def _db(home: Path):
    old = os.environ.get("HERMES_HOME")
    os.environ["HERMES_HOME"] = str(home)
    try:
        from olo.paths import db_path
        from olo.store import connect
        return connect(db_path())
    finally:
        if old is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = old


def _health(home: Path) -> dict[str, str]:
    conn = _db(home)
    rows = conn.execute("SELECT stage, status FROM pipeline_health WHERE source='gmail_acme'").fetchall()
    conn.close()
    return {r[0]: r[1] for r in rows}


#: The provider key of the Calendar event the business's sent message stands beside.
EVENT_KEY = f"gcal:{OWNER}:ord-501"


def _commit(home: Path, msg_id: str) -> None:
    """The Calendar event the business's sent message *msg_id* announced, recorded as the
    Calendar stage records a provider revision (``olo.ledger.record``)."""
    from olo.ledger import OutcomeKind, ProviderRevision, record
    conn = _db(home)
    [(contact,)] = conn.execute("SELECT contact_id FROM signal_resolution WHERE signal_id=?",
                                (f"c:{msg_id}",)).fetchall()
    at = "2026-06-01T09:00:00+00:00"
    done = record(conn, ProviderRevision(
        provider_key=EVENT_KEY, contact_id=contact, change="scheduled",
        source_doc_id=f"{EVENT_KEY}@{at}", source_kind="calendar.event.changed",
        occurred_at=at, slot_date="2026-06-10", organizer="business",
        notes=f"sig:gmail_acme:c:{msg_id}"))
    assert done.outcome == OutcomeKind.CREATED, done.message
    conn.commit()
    conn.close()


def _sent(fake: FakeGoogleServer, msg_id: str, subject: str) -> None:
    fake.gmail.add_message(msg_id, labels=["SENT"], subject=subject, from_=OWNER,
                           to="Alice Customer <alice@customer.test>")


def test_installed_scheduler_runs_the_whole_pipeline(home: Path, tmp_path: Path) -> None:
    with FakeGoogleServer(email=OWNER) as google, FakeHindsight(TENANT_KEY) as hindsight:
        _save_creds(google, "acme", home)
        registry = _business(home, hindsight)
        r = _setup_s5(home, registry)
        assert r.returncode == 0, r.stderr

        shim = (home / "scripts" / "olo_monitor_gmail_acme.py").read_text(encoding="utf-8")
        for flag in ("--enable-commitments", "--enable-projection", "--business-id", BANK):
            assert repr(flag) in shim                     # argv literals are repr()-quoted
        assert TENANT_KEY not in shim

        job = _cron(home)
        _cron_run_and_wait(home, job, expect_status="completed")          # bootstrap
        _sent(google, "m1", PASSAGE)
        _cron_run_and_wait(home, job, expect_status="completed")
        _commit(home, "m1")
        _cron_run_and_wait(home, job, expect_status="completed")

        conn = _db(home)
        [(cid, key_, contact)] = conn.execute(
            "SELECT id, provider_key, contact_id FROM provider_records").fetchall()
        version = conn.execute(
            "SELECT change, organizer, slot_date, in_force FROM provider_record_versions"
            " WHERE record_id=?", (cid,)).fetchone()
        conn.close()
        assert key_ == EVENT_KEY and tuple(version) == ("scheduled", "business", "2026-06-10", 1)
        assert {"sig:gmail_acme:c:m1", f"ledger:{cid}:v1"} <= set(hindsight.docs)
        assert "ledger:current" in hindsight.docs[f"ledger:{cid}:v1"]["tags"]
        assert hindsight.docs["sig:gmail_acme:c:m1"]["tags"].count(f"ent:{contact}") == 1
        assert hindsight.unknown_strategies == []
        assert _health(home) == {"ingest": "ok", "identity": "ok", "commitment": "ok",
                                 "projection": "ok", "operator": "ok",
                                 # the steps before the stages (X2 Stage 2), each recorded
                                 "participants": "ok", "resettlement": "ok",
                                 "canonical": "ok"}

        status = _run(["olo", "status"], home)
        assert status.returncode == 0, status.stderr
        assert "Pipeline health:" in status.stdout and "Attention: none" in status.stdout
        assert hindsight.errors == [], hindsight.errors


def test_degradation_is_not_success(home: Path, tmp_path: Path) -> None:
    with FakeGoogleServer(email=OWNER) as google, FakeHindsight(TENANT_KEY) as hindsight:
        _save_creds(google, "acme", home)
        registry = _business(home, hindsight)
        assert _setup_s5(home, registry).returncode == 0
        job = _cron(home)
        _cron_run_and_wait(home, job, expect_status="completed")          # bootstrap

        # 1. Google fails: the run is recorded as failed.
        google.inject_500()
        _cron_run_and_wait(home, job, expect_status="failed")
        assert _health(home)["ingest"] == "failed"
        assert _health(home)["commitment"] == "ok"

        # 2. Hindsight is down: projection is degraded, the run fails, status says so.
        hindsight.down = True
        _cron_run_and_wait(home, job, expect_status="failed")
        assert _health(home)["projection"] == "degraded"
        status = _run(["olo", "status"], home)
        assert "[DEGRADED] gmail_acme/projection" in status.stdout
        assert "bank_unprepared" in status.stdout

        # 3. Everything back: success again, nothing waiting.
        hindsight.down = False
        _cron_run_and_wait(home, job, expect_status="completed")
        assert set(_health(home).values()) == {"ok"}
        assert "Attention: none" in _run(["olo", "status"], home).stdout
        assert hindsight.errors == [], hindsight.errors



def test_unattended_no_model_runs_stay_healthy(home: Path, tmp_path: Path) -> None:
    """E2 (live acceptance, 2026-11-27): the installed worker, with no model
    key, ran unattended for two hours and health read "commitment degraded (85
    consecutive): budget_exhausted".  Every scheduled run completes and status
    shows nothing degraded."""
    with FakeGoogleServer(email=OWNER) as google, FakeHindsight(TENANT_KEY) as hindsight:
        _save_creds(google, "acme", home)
        registry = _business(home, hindsight)
        r = _run(["olo", "setup", "--source", "gmail", "--option", "account=acme",
                  "--enable-commitments", "--enable-projection", "--business-id", BIZ,
                  "--bank-id", BANK,
                  "--projection-max-docs", "20", "--projection-max-prose-docs", "0",
                  "--projection-budget-usd", "1.0", "--own-email", OWNER,
                  "--hindsight-registry", str(registry)], home)
        assert r.returncode == 0, r.stderr
        job = _cron(home)
        _cron_run_and_wait(home, job, expect_status="completed")          # bootstrap
        for n in range(4):                                                 # scheduled runs
            _sent(google, f"m{n}", f"{PASSAGE} (note {n})")
            _cron_run_and_wait(home, job, expect_status="completed")
            assert _health(home)["commitment"] == "ok"
        conn = _db(home)
        failures = conn.execute("SELECT consecutive_failures FROM pipeline_health"
                                " WHERE source='gmail_acme' AND stage='commitment'").fetchone()[0]
        conn.close()
        assert failures == 0
        status = _run(["olo", "status"], home)
        assert status.returncode == 0 and "[DEGRADED]" not in status.stdout, status.stdout
        assert hindsight.errors == [], hindsight.errors

def test_setup_keeps_s5_disabled_by_default(home: Path, tmp_path: Path) -> None:
    with FakeGoogleServer(email=OWNER) as google, FakeHindsight(TENANT_KEY) as hindsight:
        _save_creds(google, "acme", home)
        registry = _business(home, hindsight)

        r = _run(["olo", "setup", "--source", "gmail", "--option", "account=acme",
                  "--business-id", BIZ], home)
        assert r.returncode == 1 and "without --enable-commitments" in r.stderr

        r = _setup_s5(home, registry, "--force")
        assert r.returncode == 0

        r = _run(["olo", "setup", "--source", "gmail", "--option", "account=acme", "--force"], home)
        assert r.returncode == 0
        shim = (home / "scripts" / "olo_monitor_gmail_acme.py").read_text(encoding="utf-8")
        assert "--enable" not in shim and "--business-id" not in shim


REQUEST = "Could we move the ORD-501 delivery from 2026-06-10 to 2026-06-15"


def test_spam_rescue_reaches_sqlite_and_hindsight_through_the_shim(home: Path, tmp_path: Path) -> None:
    """Source → persistence → processing through the generated cron shim: the
    customer's change request lands in spam, is captured with its full
    content once the owner marks it "Not spam", and reaches Hindsight."""
    with FakeGoogleServer(email=OWNER) as google, FakeHindsight(TENANT_KEY) as hindsight:
        _save_creds(google, "acme", home)
        registry = _business(home, hindsight)
        assert _setup_s5(home, registry).returncode == 0
        job = _cron(home)
        _cron_run_and_wait(home, job, expect_status="completed")          # bootstrap
        _sent(google, "m1", PASSAGE)
        google.gmail.add_message("m2", labels=["SPAM"], subject=REQUEST + "?",
                                 from_="Alice Customer <alice@customer.test>", to=OWNER)
        _cron_run_and_wait(home, job, expect_status="completed")
        conn = _db(home)
        assert conn.execute("SELECT COUNT(*) FROM signals WHERE external_id='c:m2'").fetchone()[0] == 0
        conn.close()

        google.gmail.move_labels("m2", add=["INBOX"], remove=["SPAM"])      # "Not spam"
        _cron_run_and_wait(home, job, expect_status="completed")
        conn = _db(home)
        kinds = {r[0] for r in conn.execute(
            "SELECT kind FROM signals WHERE json_extract(payload,'$.message_id')='m2'")}
        state = conn.execute("SELECT state FROM gmail_message_state WHERE message_id='m2'").fetchone()[0]
        conn.close()
        assert {"email.received", "email.content", "email.labels_removed"} <= kinds
        assert state == "active"
        assert "sig:gmail_acme:c:m2" in hindsight.docs and hindsight.errors == []


def test_subprocesses_import_this_repository(tmp_path: Path) -> None:
    """A script run by path, the way cron runs a shim, resolves `olo` and
    `hermes_cli` to the code under test with the environment every Olo test
    inherits (the WSL test venv's editable install points at a stale copy)."""
    import subprocess
    repo = _repo_root().resolve()
    script = tmp_path / "which_code.py"
    script.write_text("import olo.runner, hermes_cli\n"
                      "print(olo.runner.__file__)\nprint(hermes_cli.__file__)\n", encoding="utf-8")
    out = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                         env={**os.environ, "HERMES_HOME": str(tmp_path)},
                         cwd=str(tmp_path), check=True)
    lines = out.stdout.splitlines()
    assert len(lines) == 2, out.stdout
    for line in lines:
        assert Path(line).resolve().is_relative_to(repo), line
