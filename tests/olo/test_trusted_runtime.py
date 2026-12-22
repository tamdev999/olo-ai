"""The ledger owner's trusted runtime cannot be made to run the business agent's code (independent
audit V1), under real Linux users.

Two throwaway users: the ledger owner (trusted) and the business agent (the attacker, who can
write a checkout as every WSL user can write ``/mnt/c``, and a directory of its own).  The
interpreter's environment holds what an administrator's tooling can leave in a site-packages:

- a path ``.pth`` entry pointing at the writable checkout (a legacy or path-based editable
  install), and one pointing at the attacker's directory;
- an import-hook ``.pth`` whose finder resolves a module from the writable checkout (named
  without ``__editable__``, which the old isolation filtered on).

The attacker plants ``sitecustomize.py``, ``usercustomize.py``, a ``json.py`` and a plugin
helper in its directory, a module the import hook serves from the checkout, and code in the
checkout's own ``olo`` package and Olo plugin (which a Hermes home can link to, as M3's did).  Each payload, if it ever runs, writes a marker naming itself and the uid that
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
import socket
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterator, Optional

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
        plugin = self.checkout / "olo" / "hermes_plugin" / "__init__.py"
        plugin.write_text(plugin.read_text() + self.payload("checkout_plugin"))
        self.evil = base / "evil"
        self.evil.mkdir()
        for name in ("sitecustomize", "usercustomize", "json", "helper"):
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

    def env(self, home: Optional[Path] = None) -> dict[str, str]:
        """The ledger owner's environment, with PYTHONPATH pointing at the attacker."""
        return {
            "PATH": "/usr/bin:/bin",
            "HOME": str(home or self.home),
            "HERMES_HOME": str(home or self.home),
            "LANG": "C.UTF-8",
            "TERM": "dumb",
            "PYTHONPATH": f"{self.evil}:{self.checkout}",
        }

    def as_owner(
        self, *argv: str, home: Optional[Path] = None
    ) -> subprocess.CompletedProcess:
        return run(
            [*setpriv(self.owner), *argv], env=self.env(home), cwd=str(self.evil)
        )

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


def _owner_home(box: Box, name: str, links: dict[str, Path], enabled: str) -> Path:
    """Another Hermes home of the ledger owner's, private, with *links* (relative path ->
    target) and the plugins *enabled*."""
    home = box.base / name
    (home / "plugins").mkdir(parents=True)
    for rel, target in links.items():
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).symlink_to(target)
    (home / "config.yaml").write_text(f"plugins:\n  enabled: [{enabled}]\n")
    for p in [home, *home.rglob("*")]:
        os.lchown(p, box.owner.pw_uid, box.owner.pw_gid)
    home.chmod(0o700)
    return home


@pytest.mark.parametrize("hops", ["direct", "chained"])
def test_the_installed_hermes_refuses_a_plugin_linked_into_the_writable_checkout(
    clean: Box, hops: str
) -> None:
    """M3's home linked ``plugins/olo`` into the checkout, which every WSL user can write
    (``/mnt/c``), directly or through a link of the owner's own: the launcher's boot refuses to
    read the plugin there, so none of it runs, and says why."""
    target = clean.checkout / "olo" / "hermes_plugin"
    links = (
        {"plugins/olo": target}
        if hops == "direct"
        else {"links/olo": target, "plugins/olo": clean.base / f"home-{hops}/links/olo"}
    )
    home = _owner_home(clean, f"home-{hops}", links, "olo")
    r = clean.as_owner(str(clean.hermes), "olo", "status", home=home)
    assert clean.ran() == {}
    assert r.returncode != 0, r.stdout
    assert "refusing to run untrusted code" in r.stderr, r.stderr[-3000:]
    assert f"{target} belongs to uid {clean.agent.pw_uid}" in r.stderr


def test_the_installed_hermes_refuses_code_linked_below_a_plugin_it_trusts(
    clean: Box,
) -> None:
    """A plugin of the owner's own loads beside the install's Olo plugin; a module linked from
    inside it into the attacker's directory is refused where it is imported."""
    home = _owner_home(
        clean,
        "home-nested",
        {
            "plugins/olo": clean.install / "app" / "olo" / "hermes_plugin",
            "plugins/mine/helper.py": clean.evil / "helper.py",
        },
        "olo, mine",
    )
    mine = home / "plugins" / "mine"
    (mine / "plugin.yaml").write_text("name: mine\nversion: 0.1.0\n")
    (mine / "__init__.py").write_text(
        clean.payload("owner_plugin")
        + "from . import helper  # noqa: F401\n\n\ndef register(ctx):\n    pass\n"
    )
    for p in (mine / "plugin.yaml", mine / "__init__.py"):
        os.lchown(p, clean.owner.pw_uid, clean.owner.pw_gid)
    r = clean.as_owner(str(clean.hermes), "olo", "status", home=home)
    assert clean.ran() == {"owner_plugin": str(clean.owner.pw_uid)}
    assert r.returncode == 0, r.stdout + r.stderr  # the install's plugin still serves
    assert "refusing to run untrusted code" in r.stderr, r.stderr[-3000:]
    assert f"{clean.evil}/helper.py belongs to uid {clean.agent.pw_uid}" in r.stderr


def test_the_installed_hermes_refuses_an_extension_module_linked_below_a_plugin(
    clean: Box,
) -> None:
    """Extension modules load without an audit event; their loader is judged instead.  A
    standard-library extension, copied into the attacker's directory and linked below a
    plugin of the owner's, is refused before it is loaded (the plugin records an import that
    got through)."""
    dynload = Path(os.__file__).parent / "lib-dynload"
    ext = min(dynload.glob("*.so"))
    shutil.copy(ext, clean.evil / ext.name)
    os.chown(clean.evil / ext.name, clean.agent.pw_uid, clean.agent.pw_gid)
    (clean.evil / ext.name).chmod(0o666)
    home = _owner_home(
        clean,
        "home-extension",
        {
            "plugins/olo": clean.install / "app" / "olo" / "hermes_plugin",
            f"plugins/ext/{ext.name}": clean.evil / ext.name,
        },
        "olo, ext",
    )
    plugin = home / "plugins" / "ext"
    (plugin / "plugin.yaml").write_text("name: ext\nversion: 0.1.0\n")
    (plugin / "__init__.py").write_text(
        "import importlib\n\n"
        "try:\n"
        f"    importlib.import_module('.{ext.name.split('.')[0]}', __name__)\n"
        "except PermissionError:\n"
        "    pass\n"
        "else:\n"
        f"    open({str(clean.marks / 'extension')!r}, 'w').write('loaded')\n\n\n"
        "def register(ctx):\n    pass\n"
    )
    for p in (plugin / "plugin.yaml", plugin / "__init__.py"):
        os.lchown(p, clean.owner.pw_uid, clean.owner.pw_gid)
    r = clean.as_owner(str(clean.hermes), "olo", "status", home=home)
    assert clean.ran() == {}
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"{clean.evil}/{ext.name} belongs to uid {clean.agent.pw_uid}" in r.stderr


def test_the_business_agents_own_hermes_is_not_held_to_the_owners_policy(
    clean: Box,
) -> None:
    """The policy is the trusted boot's.  The agent runs its own Hermes from the checkout, as
    the operator rig runs it (not the install's), and that still loads a plugin from a
    directory anyone can write."""
    from tests.olo.identities import HERMES, as_user

    home = clean.base / "agent_home"
    (home / "plugins").mkdir(parents=True)
    (home / "plugins" / "olo").symlink_to(clean.checkout / "olo" / "hermes_plugin")
    (home / "config.yaml").write_text("plugins:\n  enabled: [olo]\n")
    for p in [home, *home.rglob("*")]:
        os.lchown(p, clean.agent.pw_uid, clean.agent.pw_gid)
    r = as_user(clean.agent, [HERMES, "olo", "--help"], home)
    assert clean.ran().get("checkout_plugin") == str(clean.agent.pw_uid), r.stderr[
        -3000:
    ]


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


def _last_finished(box: Box, job_id: str) -> Optional[str]:
    """When the scheduler last recorded the job finished.  A job still running loses a time set
    for its next run, which its finish computes again; its run of a source ends before it does."""
    jobs = json.loads((box.home / "cron" / "jobs.json").read_text(encoding="utf-8"))["jobs"]
    return next(j for j in jobs if j["id"] == job_id).get("last_run_at")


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
            before, finished = _ingested(clean), _last_finished(clean, job["id"])
            due = clean.as_owner(str(clean.trusted_python), "-c", DUE, job["id"])
            assert due.returncode == 0, due.stderr
            wait_until(
                lambda: _ingested(clean) > before
                and _last_finished(clean, job["id"]) != finished,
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


# ── Live drain, 2026-12-04: Hindsight outlives the scheduler's ticks ─────────


def _hindsight_home(box: Box) -> tuple[Path, Path]:
    """An owner home configured for a business ``hs`` whose ``hindsight-api`` is the
    stand-in server (with a stand-in embedded database), root-owned and run by the system
    interpreter: the box's venv would load its hostile ``.pth`` files."""
    fakes = box.base / "hs-venv"
    (fakes / "bin").mkdir(parents=True)
    for name in ("fake_hindsight_api.py", "fake_pg0.py"):
        shutil.copy(Path(__file__).with_name(name), fakes / name)
    exe = fakes / "bin" / "hindsight-api"
    exe.write_text(
        f'#!/bin/sh\nexec /usr/bin/python3 -I {fakes / "fake_hindsight_api.py"} "$@"\n'
    )
    for p in [fakes, *fakes.rglob("*")]:
        p.chmod(0o755 if p.is_dir() or p == exe else 0o644)
    home = _owner_home(
        box,
        "home-hindsight",
        {"plugins/olo": box.install / "app" / "olo" / "hermes_plugin"},
        "olo",
    )
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    (home / "hindsight_port_registry.json").write_text(
        json.dumps({"hs": {"port": port, "bank_id": "olo-hs"}})
    )
    business = home / "businesses" / "hs"
    business.mkdir(parents=True)
    (business / ".env").write_text(
        "HINDSIGHT_API_TENANT_API_KEY=tenant-key\nFAKE_PG0=on\n"
    )
    for p in [home, *home.rglob("*")]:
        os.lchown(p, box.owner.pw_uid, box.owner.pw_gid)
    made = box.as_owner(
        str(box.trusted_python),
        "-c",
        "from olo.paths import db_path; from olo.store import connect, migrate;"
        " migrate(connect(db_path()))",
        home=home,
    )
    assert made.returncode == 0, made.stderr[-3000:]
    configured = box.as_owner(
        str(box.hermes),
        "olo",
        "hindsight",
        "configure",
        "--business-id",
        "hs",
        "--venv",
        str(fakes),
        home=home,
    )
    assert configured.returncode == 0, configured.stdout + configured.stderr
    return home, business


def _show(unit: str, prop: str) -> str:
    return run(["systemctl", "show", "-p", prop, "--value", unit]).stdout.strip()


def test_the_hindsight_service_outlives_scheduler_ticks_and_stops_cleanly(
    clean: Box,
) -> None:
    """As a cron job the supervisor started Hindsight inside a oneshot ``hermes cron tick``,
    and systemd stopped the tick's control group, server included, when the tick ended.
    ``install.hindsight_unit`` runs the same supervisor as its own service: the server keeps
    its pid across ticks, the unit restarts the supervisor if it dies, and ``systemctl stop``
    ends the server and its embedded database through the operator stop."""
    from olo.executor import install

    home, business = _hindsight_home(clean)
    owner = clean.owner.pw_name
    [(hs_name, hs_text)] = install.hindsight_unit(
        clean.install, owner, home, interval=1
    ).items()
    # The probe runs in this process's network namespace (the runner may give the suite its
    # own); the server joins it, and nothing else about the unit changes.
    units = {
        hs_name: hs_text.replace(
            "\n[Install]",
            f"NetworkNamespacePath=/proc/{os.getpid()}/ns/net\n\n[Install]",
        ),
        **install.scheduler_units(clean.install, owner, home, every="2s"),
    }
    tick = f"olo-cron-{owner}.service"
    pidfile = business / ".pg0" / "instances" / "fake" / "data" / "postmaster.pid"

    def status() -> dict:
        out = clean.as_owner(str(clean.hermes), "olo", "hindsight", "status", home=home)
        assert out.returncode == 0, out.stdout + out.stderr
        return json.loads(out.stdout[out.stdout.index("{") :])

    def serving() -> Optional[tuple[int, int]]:
        # Answering, and a pass of the supervisor has recorded it: stopped between the two, a
        # start is rightly left unconfirmed.
        st = status()
        if (st["probe"] != "healthy" or not st["alive"] or not pidfile.exists()
                or st["events"][0]["event"] != "confirmed"):
            return None
        return st["pid"], int(pidfile.read_text().partition("\n")[0])

    def gone(pid: int) -> bool:
        return (
            not Path(f"/proc/{pid}").exists()
            or "zombie" in Path(f"/proc/{pid}/status").read_text().lower()
        )

    unit_dir = Path("/etc/systemd/system")
    try:
        for name, text in units.items():
            (unit_dir / name).write_text(text)
        assert run(["systemctl", "daemon-reload"]).returncode == 0
        assert (
            run(["systemctl", "start", hs_name, f"olo-cron-{owner}.timer"]).returncode
            == 0
        )
        wait_until(serving, timeout=60, what="the unit's Hindsight serves")
        server, database = serving()
        assert hs_name in Path(f"/proc/{server}/cgroup").read_text()
        ticks = set()
        wait_until(
            lambda: (
                ticks.add(_show(tick, "ExecMainStartTimestampMonotonic"))
                or len(ticks) > 3
            ),
            timeout=60,
            what="several scheduler ticks end",
        )
        assert serving() == (server, database)

        killed = run(["systemctl", "kill", "-s", "KILL", "--kill-who=main", hs_name])
        assert killed.returncode == 0, killed.stderr
        wait_until(
            lambda: _show(hs_name, "NRestarts") == "1" and serving() is not None,
            timeout=90,
            what="systemd restarts the supervisor, and it starts the server",
        )
        assert gone(server) and gone(database)
        server, database = serving()

        assert run(["systemctl", "stop", hs_name]).returncode == 0
        assert gone(server) and gone(database)
        assert _show(hs_name, "ActiveState") == "inactive"
        st = status()
        assert (st["status"], st["probe"]) == ("stopped", "down")
        assert st["events"][0]["detail"].startswith(
            "systemd stop; embedded database stopped"
        )
        # Newest first: systemd skips ExecStop= when the supervisor dies, so its restart is
        # a plain start (the server it left was ended by KillSignal=).
        # Each start has its three steps: the server that answered was the process started.
        steps = ["confirmed", "started", "begun"]
        assert [e["event"] for e in st["events"]] == ["stopped", *steps, *steps]
    finally:
        run(["systemctl", "stop", f"olo-cron-{owner}.timer", tick, hs_name])
        for name in units:
            (unit_dir / name).unlink(missing_ok=True)
        run(["systemctl", "daemon-reload"])
        run(["systemctl", "reset-failed", tick, hs_name])
    assert clean.ran() == {}


# ── Neon F1: an interpreter is judged before the installer runs it ───────────

#: An interpreter that leaves a marker if anything runs it, then behaves as python.
INTERPRETER = '#!/bin/sh\necho "$(id -u)" > {mark}\nexec {python} "$@"\n'


def _interpreters(box: Box) -> dict[str, str]:
    """Interpreters the installer must refuse without running, by case."""
    base = box.base / "f1"
    if base.exists():
        shutil.rmtree(base)
    (base / "bin").mkdir(parents=True)
    base.chmod(0o755)

    def script(path: Path, case: str) -> Path:
        mark = box.marks / f"interpreter-{case}"
        path.write_text(INTERPRETER.format(mark=mark, python=sys.executable))
        path.chmod(0o755)
        return path

    attacker = script(box.evil / "python-f1", "attacker")
    os.chown(attacker, box.agent.pw_uid, box.agent.pw_gid)
    # A root-owned link in a root-owned directory, to the attacker's interpreter.
    (base / "bin" / "python-linked").symlink_to(attacker)
    # The attacker's link to a root-owned interpreter (which leaves a marker if run).
    rooted = script(base / "bin" / "python-root", "attacker-link")
    their_link = box.evil / "python-f1-link"
    their_link.unlink(missing_ok=True)
    their_link.symlink_to(rooted)
    os.lchown(their_link, box.agent.pw_uid, box.agent.pw_gid)
    # A root-owned venv whose pyvenv.cfg (read at startup) the attacker can rewrite.
    venv = base / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(f"home = {Path(sys.executable).parent}\n")
    os.chown(venv / "pyvenv.cfg", box.agent.pw_uid, box.agent.pw_gid)
    script(venv / "bin" / "python3", "pyvenv")
    return {
        "attacker": str(attacker),
        "root-link-to-attacker": str(base / "bin" / "python-linked"),
        "attacker-link-to-root": str(their_link),
        "attacker-pyvenv-cfg": str(venv / "bin" / "python3"),
        "missing-under-root": str(base / "bin" / "no-such-python"),
        "missing-under-attacker": str(box.evil / "no-such-python"),
    }


@pytest.fixture(scope="module")
def provision_ids(box: Box):
    with identities(["f1ex", "f1op"], {"f1ops": ["f1op"]}) as ids:
        ledger = box.base / "f1-ledger"
        ledger.mkdir(exist_ok=True)
        (ledger / "olo.db").touch()
        os.chown(ledger / "olo.db", box.owner.pw_uid, box.owner.pw_gid)
        yield ids, ledger / "olo.db"


def _install_kw(box: Box, provision_ids, entry: str) -> dict:
    """The production call of *entry*: no ``site_dirs`` (the interpreter is asked)."""
    if entry == "install_app":
        return {"source": box.base / "staged"}
    ids, ledger = provision_ids
    return {
        "business_id": "f1",
        "exec_user": ids.users["f1ex"].pw_name,
        "agent_user": box.agent.pw_name,
        "operator_users": [ids.users["f1op"].pw_name],
        "operator_group": ids.groups["f1ops"],
        "ledger": ledger,
        "outbox": True,
        "source": box.base / "staged",
    }


@pytest.mark.parametrize("entry", ["install_app", "provision"])
def test_the_installer_never_runs_an_interpreter_it_has_not_trusted(
    clean: Box, provision_ids, entry: str
) -> None:
    """Before the fix ``_trusted_site`` ran the interpreter, as root, to ask for its
    site-packages, then judged it: whenever ``site_dirs`` was not given (production)."""
    from olo.executor import install

    for case, python in _interpreters(clean).items():
        dest = clean.base / f"f1-{entry}-{case}"
        with pytest.raises(
            ValueError, match="refusing an interpreter|not an executable"
        ):
            getattr(install, entry)(
                dest, python=python, **_install_kw(clean, provision_ids, entry)
            )
        assert clean.ran() == {}, case  # never run, refusal included
        assert not dest.exists(), case  # refused before anything was laid out


@pytest.mark.parametrize("entry", ["install_app", "provision"])
def test_the_installer_asks_a_trusted_interpreter_for_its_site_packages(
    clean: Box, provision_ids, entry: str
) -> None:
    from olo.executor import install

    dest = clean.base / f"f1-{entry}-trusted"
    getattr(install, entry)(dest, **_install_kw(clean, provision_ids, entry))
    python3 = str(install.trusted_python(dest))
    r = clean.as_owner(python3, "-c", "import json, sys; print(json.dumps(sys.path))")
    assert r.returncode == 0, r.stderr[-2000:]
    path = json.loads(r.stdout.strip().splitlines()[-1])
    assert set(install.site_packages(sys.executable)) <= set(path)
    assert clean.ran() == {}


# ── Neon F2: a scheduled job keeps the release it started with ───────────────

#: The scheduled job's body (after the shim's preamble): records the modules it has loaded,
#: waits on a FIFO (the test switches the release meanwhile), imports more, records again.
F2_BODY = """
import json, os, sys
_dir = {dir!r}

def _seen(stage):
    files = sorted({{os.path.realpath(m.__file__) for m in list(sys.modules.values())
                    if isinstance(getattr(m, "__file__", None), str)}})
    with open(os.path.join(_dir, f"{{stage}}-{{os.getpid()}}.json"), "w") as f:
        json.dump({{"pin": os.path.realpath(sys.path[0]), "files": files}}, f)

_seen("started")
with open(os.path.join(_dir, "go")) as _fifo:
    _fifo.read()
import cron.jobs, hermes_cli.config, olo.adapters.gmail_full, olo.commitments
import olo.hindsight_service, olo.runner
_seen("done")
"""

#: Run as the ledger owner by the install's python3: the shim, as setup writes them, and its
#: no-agent job (argv: the shim's name, the results directory).
F2_JOB = """
import json, os, sys
from pathlib import Path
from olo.hermes_plugin import schedule
p = Path(os.environ["HERMES_HOME"]) / "scripts" / sys.argv[1]
p.parent.mkdir(exist_ok=True)
schedule.write_shim(p, schedule.shim_source(schedule.code_root(),
                                            {body}.format(dir=sys.argv[2])))
print(json.dumps(schedule.ensure_job("olo-f2-probe", "every 1h", p.name)[0]))
"""


def _release_of(path: str, releases: str) -> str:
    assert path.startswith(releases + "/"), path
    return path[len(releases) + 1 :].split("/", 1)[0]


def _stage(results: Path, stage: str, seen: set[str]) -> dict:
    def fresh() -> list[Path]:
        return [p for p in results.glob(f"{stage}-*.json") if p.name not in seen]

    wait_until(lambda: fresh(), timeout=120, what=f"the scheduled job's {stage} record")
    [p] = fresh()
    seen.add(p.name)
    return json.loads(p.read_text())


def test_a_scheduled_job_keeps_its_release_across_an_upgrade_and_a_restart(
    clean: Box,
) -> None:
    """The systemd timer's ``hermes cron tick`` runs a shim, which loads more of Olo and
    Hermes after the install switched to a new release.  Before the fix the shim put the
    install's ``app`` link first on ``sys.path``, so those imports came from the new release
    in a process started on the old one."""
    from olo.executor import install

    results = clean.base / "f2"
    results.mkdir()
    results.chmod(0o1777)
    os.mkfifo(results / "go")
    (results / "go").chmod(0o666)
    made = clean.as_owner(
        str(clean.trusted_python),
        "-c",
        F2_JOB.format(body=repr(F2_BODY)),
        "olo_f2_probe.py",
        str(results),
    )
    assert made.returncode == 0, made.stderr[-3000:]
    job = json.loads(made.stdout.strip().splitlines()[-1])
    releases = os.path.realpath(clean.install / "releases")
    units = install.scheduler_units(
        clean.install, clean.owner.pw_name, clean.home, every="2s"
    )
    unit_dir = Path("/etc/systemd/system")
    service, timer = sorted(units)
    seen: set[str] = set()
    try:
        for name, text in units.items():
            (unit_dir / name).write_text(text)
        assert run(["systemctl", "daemon-reload"]).returncode == 0
        assert run(["systemctl", "start", timer]).returncode == 0
        runs = []
        for restart in (False, True):
            if restart:
                assert run(["systemctl", "restart", timer]).returncode == 0
            due = clean.as_owner(str(clean.trusted_python), "-c", DUE, job)
            assert due.returncode == 0, due.stderr
            started = _stage(results, "started", seen)
            if not restart:  # an upgrade while the job runs
                install.install_app(
                    clean.install,
                    python=clean.python,
                    source=clean.base / "staged",
                    site_dirs=clean.site_dirs,
                )
            with open(results / "go", "w") as fifo:
                fifo.write("go")
            done = _stage(results, "done", seen)
            ours = [f for f in done["files"] if f.startswith(releases + "/")]
            assert {_release_of(f, releases) for f in ours} == {
                _release_of(started["pin"] + "/", releases)
            }, sorted(ours)
            assert any(f.endswith("/olo/adapters/gmail_full.py") for f in ours)
            runs.append(_release_of(started["pin"] + "/", releases))
        # The run after the upgrade, after the timer's restart, started on the new release.
        assert (
            runs[0]
            != runs[1]
            == _release_of(os.path.realpath(clean.install / "app") + "/", releases)
        )
    finally:
        run(["systemctl", "stop", timer, service])
        for name in units:
            (unit_dir / name).unlink(missing_ok=True)
        run(["systemctl", "daemon-reload"])
        run(["systemctl", "reset-failed", service])
        clean.as_owner(str(clean.hermes), "cron", "remove", "olo-f2-probe")
    assert clean.ran() == {}
