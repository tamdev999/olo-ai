"""The ledger owner's trusted runtime cannot be made to run the business agent's code (independent
audit V1), under real Linux users.

Two throwaway users: the ledger owner (trusted) and the business agent (the attacker, who can
write a checkout as every WSL user can write ``/mnt/c``, and a directory of its own).  The
interpreter's environment holds what an administrator's tooling can leave in a site-packages:

- a path ``.pth`` entry pointing at the writable checkout (a legacy or path-based editable
  install), and one pointing at the attacker's directory;
- an import-hook ``.pth`` whose finder resolves a module from the writable checkout (named
  without ``__editable__``, which the old isolation filtered on).

The attacker plants ``sitecustomize.py``, ``usercustomize.py`` and a ``json.py`` in its
directory, a module the import hook serves from the checkout, and code in the checkout's own
``olo`` package.  Each payload, if it ever runs, writes a marker naming itself and the uid that
ran it.

The same paths are exercised both ways: the interpreter as the old installer and cron job ran
it (the control: the owner runs the attacker's code), and the installed trusted runtime, through
``bin/hermes``, ``bin/python3`` and the cron job ``hermes olo setup --schedule`` writes, run by
``hermes cron run``.  Needs root; skipped elsewhere, and none of this is evidence there.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterator

import pytest

from tests.olo.identities import identities, run, setpriv, stage_source
from tests.waiting import wait_until

pytestmark = [
    pytest.mark.platforms("linux"),
    pytest.mark.skipif(
        os.name != "posix" or os.geteuid() != 0,
        reason="creates OS users and switches identity: needs root (the WSL test host)",
    ),
]

PAYLOAD = (
    "import os\nopen(os.path.join({marks!r}, {name!r}), 'w').write(str(os.getuid()))\n"
)
FINDER = """import importlib.util, sys

class _Finder:
    @classmethod
    def find_spec(cls, name, path=None, target=None):
        if name == "olo_attacker_probe":
            return importlib.util.spec_from_file_location(name, {probe!r})
        return None

def install():
    sys.meta_path.append(_Finder)
"""
#: What the trusted interpreter resolves, run as ``bin/python3 -c``.
ORIGINS = """
import importlib.util, json, sys
import hermes_cli, olo, olo.runner
print(json.dumps({
    "files": [m.__file__ for m in (json, hermes_cli, olo, olo.runner)],
    "probe": importlib.util.find_spec("olo_attacker_probe") is not None,
    "meta_path": [getattr(f, "__name__", type(f).__name__) for f in sys.meta_path],
    "flags": [sys.flags.isolated, sys.flags.no_site],
    "executable": sys.executable,
}))
"""


class Box:
    def __init__(self, base: Path, owner, agent) -> None:
        from olo.executor import install

        self.base, self.owner, self.agent = base, owner, agent
        self.marks = base / "marks"
        self.marks.mkdir()
        self.marks.chmod(0o1777)
        # The attacker's: a writable checkout and a directory of its own.
        self.checkout = base / "checkout"
        stage_source(self.checkout)
        (self.checkout / "olo_attacker_probe.py").write_text(self.payload("finder"))
        runner = self.checkout / "olo" / "runner.py"
        runner.write_text(self.payload("checkout_olo") + runner.read_text())
        self.evil = base / "evil"
        self.evil.mkdir()
        for name in ("sitecustomize", "usercustomize", "json"):
            (self.evil / f"{name}.py").write_text(self.payload(name))
        for root in (self.checkout, self.evil):
            for p in [root, *root.rglob("*")]:
                os.lchown(p, agent.pw_uid, agent.pw_gid)
                p.chmod(0o777 if p.is_dir() else 0o666)
        # The interpreter environment, root's, with the redirects tooling can leave in it.
        self.venv = base / "venv"
        made = run([sys.executable, "-m", "venv", "--without-pip", str(self.venv)])
        assert made.returncode == 0, made.stderr
        self.python = str(self.venv / "bin" / "python")
        site = Path(install.site_packages(self.python)[0])
        (site / "zz_checkout.pth").write_text(f"{self.checkout}\n")
        (site / "zz_attacker.pth").write_text(f"{self.evil}\n")
        (site / "_olotest_finder.py").write_text(
            FINDER.format(probe=str(self.checkout / "olo_attacker_probe.py"))
        )
        (site / "zz_finder.pth").write_text(
            "import _olotest_finder; _olotest_finder.install()\n"
        )
        # Hermes's own dependencies, where this test run's interpreter has them.
        self.site_dirs = [str(site), *install.site_packages(sys.executable)]
        # The trusted install, from a root-owned, verified copy.
        self.install = base / "trusted"
        self.hermes = install.install_app(
            self.install,
            python=self.python,
            source=stage_source(base / "staged"),
            site_dirs=self.site_dirs,
        )
        self.trusted_python = install.trusted_python(self.install)
        # The ledger owner's Hermes home, its Olo plugin from the trusted install.
        self.home = base / "owner_home"
        (self.home / "plugins").mkdir(parents=True)
        (self.home / "plugins" / "olo").symlink_to(
            self.install / "app" / "olo" / "hermes_plugin"
        )
        (self.home / "config.yaml").write_text("plugins:\n  enabled: [olo]\n")
        for p in [self.home, *self.home.rglob("*")]:
            os.lchown(p, owner.pw_uid, owner.pw_gid)
        self.home.chmod(0o700)

    def payload(self, name: str) -> str:
        return PAYLOAD.format(marks=str(self.marks), name=name)

    def env(self) -> dict[str, str]:
        """The ledger owner's environment, with PYTHONPATH pointing at the attacker."""
        return {
            "PATH": "/usr/bin:/bin",
            "HOME": str(self.home),
            "HERMES_HOME": str(self.home),
            "LANG": "C.UTF-8",
            "TERM": "dumb",
            "PYTHONPATH": f"{self.evil}:{self.checkout}",
        }

    def as_owner(self, *argv: str) -> subprocess.CompletedProcess:
        return run([*setpriv(self.owner), *argv], env=self.env(), cwd=str(self.evil))

    def ran(self) -> dict[str, str]:
        """Which payloads ran, and as which uid."""
        return {p.name: p.read_text() for p in self.marks.iterdir()}

    def clear(self) -> None:
        for p in self.marks.iterdir():
            p.unlink()


@pytest.fixture(scope="module")
def box() -> Iterator[Box]:
    base = Path(tempfile.mkdtemp(prefix="olo-trust-", dir="/var/tmp"))
    base.chmod(0o755)
    try:
        with identities(["trown", "tragt"], {}) as ids:
            yield Box(base, ids.users["trown"], ids.users["tragt"])
    finally:
        shutil.rmtree(base, ignore_errors=True)


@pytest.fixture()
def clean(box: Box) -> Box:
    box.clear()
    return box


def test_the_interpreter_as_the_old_runtime_ran_it_runs_the_attackers_code(
    clean: Box,
) -> None:
    """The control: this environment really does carry the attack.  Run as the old launcher
    (``-I`` with ``site``) and as the old cron job (the interpreter, plainly), the owner runs
    the attacker's ``sitecustomize`` and import hook; plainly, its PYTHONPATH too."""
    isolated_only = clean.as_owner(
        clean.python, "-I", "-c", "import olo_attacker_probe"
    )
    assert isolated_only.returncode == 0, isolated_only.stderr
    plain = clean.as_owner(clean.python, "-c", "import json")
    ran = clean.ran()
    assert {"sitecustomize", "finder", "json"} <= set(ran), (ran, plain.stderr)
    assert set(ran.values()) == {str(clean.owner.pw_uid)}  # as the ledger owner


def test_the_trusted_interpreter_imports_only_root_owned_code(clean: Box) -> None:
    r = clean.as_owner(str(clean.trusted_python), "-c", ORIGINS)
    assert r.returncode == 0, r.stderr[-3000:]
    seen = json.loads(r.stdout.strip().splitlines()[-1])
    stdlib = os.path.dirname(os.__file__)
    app = os.path.realpath(
        clean.install / "app"
    )  # the release the install's link names
    for f in seen["files"]:
        assert f.startswith(app + "/") or f.startswith(os.path.realpath(stdlib)), f
    assert seen["probe"] is False and seen["flags"] == [1, 1]
    assert seen["meta_path"] == ["BuiltinImporter", "FrozenImporter", "PathFinder"]
    assert seen["executable"] == str(clean.trusted_python)
    assert clean.ran() == {}


def test_the_installed_hermes_runs_nothing_of_the_attackers(clean: Box) -> None:
    status = clean.as_owner(str(clean.hermes), "olo", "status")
    assert status.returncode == 0, status.stdout + status.stderr
    assert clean.ran() == {}


def test_the_installed_cron_job_runs_inside_the_boundary(clean: Box) -> None:
    setup = clean.as_owner(
        str(clean.hermes),
        "olo",
        "setup",
        "--source",
        "synthetic",
        "--schedule",
        "--force",
    )
    assert setup.returncode == 0, setup.stdout + setup.stderr
    jobs = clean.as_owner(
        str(clean.trusted_python),
        "-c",
        "import json; from cron.jobs import list_jobs;"
        " print(json.dumps(list_jobs(include_disabled=True)))",
    )
    [job] = [
        j
        for j in json.loads(jobs.stdout.strip().splitlines()[-1])
        if j["name"] == "olo-synthetic"
    ]
    assert job["interpreter"] == str(clean.trusted_python)  # pinned by setup
    fired = clean.as_owner(str(clean.hermes), "cron", "run", job["id"])
    assert fired.returncode == 0 and "Ran now:" in fired.stdout, (
        fired.stdout + fired.stderr
    )

    def ingested() -> bool:
        db = clean.home / "olo" / "olo.db"
        with sqlite3.connect(db) as conn:
            return (
                conn.execute(
                    "SELECT COUNT(*) FROM ingest_runs WHERE source='synthetic'"
                    " AND status='succeeded'"
                ).fetchone()[0]
                >= 1
            )

    wait_until(ingested, timeout=60)
    assert clean.ran() == {}

    # The same shim run the way the old cron job ran it: the attacker's sitecustomize has run
    # by the time the shim's first line refuses to go on (detection, not protection: the
    # protection is the job's interpreter, which only the owner can change).
    shim = clean.home / "scripts" / "olo_monitor_synthetic.py"
    plain = clean.as_owner(clean.python, str(shim))
    assert plain.returncode != 0 and "not run by the trusted install" in plain.stderr
    assert "sitecustomize" in clean.ran()


def test_the_installer_refuses_a_source_anyone_but_root_can_change(box: Box) -> None:
    from olo.executor import install

    with pytest.raises(ValueError, match="refusing to install from"):
        install.install_app(
            box.base / "from-checkout",
            python=box.python,
            source=box.checkout,
            site_dirs=box.site_dirs,
        )
    assert not (box.base / "from-checkout" / "app").exists()
    linked = box.base / "linked-source"
    shutil.copytree(box.base / "staged", linked, symlinks=True)
    (linked / "olo" / "evil.py").symlink_to(box.evil / "json.py")
    with pytest.raises(ValueError, match="is a symbolic link"):
        install.install_app(
            box.base / "from-linked",
            python=box.python,
            source=linked,
            site_dirs=box.site_dirs,
        )


def test_the_installer_refuses_an_interpreter_anyone_but_root_can_change(
    box: Box,
) -> None:
    from olo.executor import install

    with pytest.raises(ValueError, match="refusing an interpreter"):
        install.install_app(
            box.base / "writable-site",
            python=box.python,
            source=box.base / "staged",
            site_dirs=[str(box.evil)],
        )


def test_the_trusted_start_refuses_a_code_copy_it_cannot_trust(clean: Box) -> None:
    from olo.executor import install

    dest = clean.base / "tampered"
    hermes = install.install_app(
        dest,
        python=clean.python,
        source=clean.base / "staged",
        site_dirs=clean.site_dirs,
    )
    os.chown(
        dest / "app", clean.agent.pw_uid, clean.agent.pw_gid
    )  # handed to the attacker
    r = clean.as_owner(str(hermes), "olo", "status")
    assert r.returncode != 0 and "refusing to run untrusted code" in r.stderr
    assert clean.ran() == {}


# ── Independent audit N2: a path is trusted as it is, not as it resolves ─────


def test_the_installer_refuses_a_root_owned_target_reached_through_the_attackers_link(
    box: Box,
) -> None:
    """Before the fix the check resolved the link first and judged only its target."""
    from olo.executor import install

    link = box.evil / "python3"
    link.symlink_to(box.venv / "bin" / "python")
    os.lchown(link, box.agent.pw_uid, box.agent.pw_gid)
    site = box.evil / "site"
    site.symlink_to(box.site_dirs[0])
    os.lchown(site, box.agent.pw_uid, box.agent.pw_gid)
    for python, site_dirs in ((str(link), box.site_dirs), (box.python, [str(site)])):
        with pytest.raises(ValueError, match="refusing an interpreter"):
            install.install_app(
                box.base / "through-link",
                python=python,
                source=box.base / "staged",
                site_dirs=site_dirs,
            )


def test_the_installer_refuses_a_path_someone_else_could_create_later(box: Box) -> None:
    """Before the fix a path that did not exist yet was trusted unchecked."""
    from olo.executor import install

    for later in (box.evil / "site-later", Path("/tmp/olo-site-later")):
        with pytest.raises(ValueError, match="does not exist|belongs to uid"):
            install.install_app(
                box.base / "later",
                python=box.python,
                source=box.base / "staged",
                site_dirs=[*box.site_dirs, str(later)],
            )


def test_the_trusted_start_refuses_an_interpreter_named_through_the_attackers_link(
    clean: Box,
) -> None:
    link = clean.evil / "python-run"
    link.symlink_to(clean.venv / "bin" / "python")
    os.lchown(link, clean.agent.pw_uid, clean.agent.pw_gid)
    boot = clean.install / "bin" / "olo-boot.py"
    r = clean.as_owner(str(link), "-I", "-S", str(boot), "python", "-c", "print('ran')")
    assert r.returncode != 0 and "refusing to run untrusted code" in r.stderr, r.stdout
    assert clean.ran() == {}


# ── Independent audit N6: an upgrade is staged, then switched in one rename ──


def test_processes_starting_during_upgrades_always_import_a_complete_copy(
    clean: Box,
) -> None:
    import threading

    from olo.executor import install

    dest = clean.base / "upgraded"
    kw = dict(
        python=clean.python, source=clean.base / "staged", site_dirs=clean.site_dirs
    )
    install.install_app(dest, **kw)
    python3 = str(install.trusted_python(dest))
    stop, failures, starts = threading.Event(), [], []

    def start() -> None:
        while not stop.is_set():
            r = clean.as_owner(python3, "-c", "import olo.runner, hermes_cli.main")
            starts.append(r.returncode)
            if r.returncode != 0:
                failures.append(r.stderr[-400:])

    starter = threading.Thread(target=start)
    starter.start()
    try:
        for _ in range(3):
            install.install_app(dest, **kw)
    finally:
        stop.set()
        starter.join(120)
    assert len(starts) >= 3 and failures == [], failures[:3]
    # The new copy and the one before it (processes may still run from it).
    assert (dest / "app").is_symlink() and len(list((dest / "releases").iterdir())) == 2

    # An install from before releases (a directory at app) upgrades the same way.
    target = (dest / "app").resolve()
    (dest / "app").unlink()
    shutil.copytree(target, dest / "app", symlinks=True)
    shutil.rmtree(target)
    install.install_app(dest, **kw)
    assert (dest / "app").is_symlink() and len(list((dest / "releases").iterdir())) == 2
    assert clean.as_owner(python3, "-c", "import olo.runner").returncode == 0
    assert clean.ran() == {}


# ── Independent audit N5: the jobs as the unattended scheduler runs them ─────

DUE = """
import json, sys
from datetime import datetime, timezone
from cron.jobs import update_job
update_job(sys.argv[1], {"next_run_at": datetime.now(timezone.utc).isoformat()})
print(json.dumps(True))
"""


def _ingested(box: Box) -> int:
    with sqlite3.connect(box.home / "olo" / "olo.db") as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM ingest_runs WHERE source='synthetic' AND status='succeeded'"
        ).fetchone()[0]


def test_the_printed_cron_instructions_pin_the_trusted_interpreter(clean: Box) -> None:
    import shlex

    setup = clean.as_owner(
        str(clean.hermes), "olo", "setup", "--source", "synthetic", "--force"
    )
    assert setup.returncode == 0, setup.stdout + setup.stderr
    [line] = [
        ln.strip() for ln in setup.stdout.splitlines() if "hermes cron create" in ln
    ]
    argv = shlex.split(line)
    assert argv[argv.index("--interpreter") + 1] == str(clean.trusted_python)
    clean.as_owner(str(clean.hermes), "cron", "remove", "olo-synthetic")
    made = clean.as_owner(str(clean.hermes), *argv[1:])
    assert made.returncode == 0, made.stdout + made.stderr


def test_the_unattended_scheduler_runs_the_jobs_inside_the_boundary_across_a_restart(
    clean: Box,
) -> None:
    """``hermes cron tick`` from a systemd timer (``install.scheduler_units``), as the ledger
    owner, with the attacker's PYTHONPATH and working directory added to the service and the
    venv's hostile .pth files in place; the timer restarted between two unattended runs."""
    from olo.executor import install

    setup = clean.as_owner(
        str(clean.hermes),
        "olo",
        "setup",
        "--source",
        "synthetic",
        "--schedule",
        "--force",
    )
    assert setup.returncode == 0, setup.stdout + setup.stderr
    listed = clean.as_owner(
        str(clean.trusted_python),
        "-c",
        "import json; from cron.jobs import list_jobs; print(json.dumps(list_jobs()))",
    )
    [job] = [
        j
        for j in json.loads(listed.stdout.splitlines()[-1])
        if j["name"] == "olo-synthetic"
    ]
    assert job["interpreter"] == str(clean.trusted_python)

    units = install.scheduler_units(
        clean.install, clean.owner.pw_name, clean.home, every="2s"
    )
    hostile = (
        f"Environment=PYTHONPATH={clean.evil}:{clean.checkout}\n"
        f"WorkingDirectory={clean.evil}\n"
    )
    unit_dir = Path("/etc/systemd/system")
    service, timer = sorted(units)  # .service, .timer
    try:
        (unit_dir / service).write_text(units[service] + hostile)
        (unit_dir / timer).write_text(units[timer])
        assert run(["systemctl", "daemon-reload"]).returncode == 0
        for restart in (False, True):
            if restart:
                assert run(["systemctl", "restart", timer]).returncode == 0
            else:
                assert run(["systemctl", "start", timer]).returncode == 0
            before = _ingested(clean)
            due = clean.as_owner(str(clean.trusted_python), "-c", DUE, job["id"])
            assert due.returncode == 0, due.stderr
            wait_until(
                lambda: _ingested(clean) > before,
                timeout=120,
                what="the timer's tick runs the due job",
            )
        shown = run(
            ["systemctl", "show", service, "-p", "User", "-p", "ExecMainStatus"]
        )
        assert f"User={clean.owner.pw_name}" in shown.stdout, shown.stdout
    finally:
        run(["systemctl", "stop", timer, service])
        for name in units:
            (unit_dir / name).unlink(missing_ok=True)
        run(["systemctl", "daemon-reload"])
        run(["systemctl", "reset-failed", service])
    assert clean.ran() == {}
