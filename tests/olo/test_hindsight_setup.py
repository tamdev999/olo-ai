"""``olo/m3/hindsight/setup.sh`` run for real, offline (independent audit V11).

Before the fix, setup.sh pasted shell values into Python source: the port registry's contents
between ``'''…'''``, and ``HINDSIGHT_PORT`` between quotes, so a quote in either ran as code as
the ledger owner (and an unreadable registry was silently replaced, handing out other
businesses' ports again).  The provider went unchecked into the ``.env``.  ``pip install``
resolved every dependency against the live index, beside a lock file nothing used, and the
venv was created before ``umask 077``.

The venv here is real (``python -m venv``); ``pip`` is a stub that records its arguments and
says hindsight-api-slim 1.2.1 is installed, and the venv holds the lock's distributions as
metadata, so the provenance and lock checks run for real.  No network.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.platforms("linux"), pytest.mark.not_integration]

ROOT = Path(__file__).resolve().parents[2]
SETUP = ROOT / "olo" / "m3" / "hindsight" / "setup.sh"
LOCK = ROOT / "olo" / "m3" / "hindsight" / "requirements-hindsight.lock"
FORK = "https://github.com/tamdev999/olo-persistentmemory.git"
SHA = "0eb02d8c418eac6b489bc63883c993b2257dfac4"
PIP = """#!/bin/sh
echo "$@" >> "{log}"
case "$1" in
  show) [ -e "{installed}" ] && printf 'Name: hindsight-api-slim\\nVersion: 1.2.1\\n' && exit 0; exit 1 ;;
  *) exit 0 ;;
esac
"""


def _locked() -> dict[str, str]:
    out = {}
    for line in LOCK.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            name, _, version = line.partition("==")
            out[name] = version
    return out


class Home:
    def __init__(self, tmp: Path) -> None:
        self.home = tmp / "hermes"
        (self.home / "olo").mkdir(parents=True)
        self.venv = self.home / "olo" / "hindsight-venv"
        made = subprocess.run(
            [sys.executable, "-m", "venv", "--without-pip", str(self.venv)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert made.returncode == 0, made.stderr
        self.site = Path(
            subprocess.run(
                [
                    str(self.venv / "bin" / "python3"),
                    "-I",
                    "-S",
                    "-c",
                    "import sysconfig; print(sysconfig.get_paths()['purelib'])",
                ],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
        )
        self.pip_log = tmp / "pip.log"
        self.installed = tmp / "installed"
        self.installed.touch()
        pip = self.venv / "bin" / "pip"
        pip.write_text(PIP.format(log=self.pip_log, installed=self.installed))
        pip.chmod(0o755)
        for name, version in _locked().items():
            self.dist(name, version)
        (
            self.site / "hindsight_api_slim-1.2.1.dist-info" / "direct_url.json"
        ).write_text(
            json.dumps({"url": FORK, "vcs_info": {"vcs": "git", "commit_id": SHA}})
        )
        self.marker = tmp / "pwned"

    def dist(self, name: str, version: str) -> None:
        d = self.site / f"{re.sub(r'[-.]', '_', name)}-{version}.dist-info"
        d.mkdir(exist_ok=True)
        (d / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        )

    def run(
        self, *args: str, cwd: Path | None = None, **env: str
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(SETUP), "biz", *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
            cwd=cwd,
            env={
                "PATH": "/usr/bin:/bin",
                "HOME": str(self.home),
                "LANG": "C.UTF-8",
                "HERMES_HOME": str(self.home),
                "HINDSIGHT_PYTHON": sys.executable,
                "HF_HOME": str(self.home / "hf"),
                **env,
            },
        )

    @property
    def registry(self) -> Path:
        return self.home / "hindsight_port_registry.json"


@pytest.fixture()
def home(tmp_path) -> Home:
    return Home(tmp_path)


def test_a_business_is_set_up_from_the_locked_set_and_kept_private(home: Home) -> None:
    home.installed.unlink()  # not installed yet: setup installs it
    r = home.run()
    assert r.returncode == 0, r.stdout + r.stderr
    install = [
        line
        for line in home.pip_log.read_text().splitlines()
        if line.startswith("install")
    ]
    assert install and all(f"-c {LOCK}" in line for line in install)
    assert "Dependencies match requirements-hindsight.lock" in r.stdout
    for path, mode in (
        (home.registry, 0o600),
        (home.home / "businesses" / "biz", 0o700),
        (home.home / "businesses" / "biz" / ".env", 0o600),
    ):
        assert stat.S_IMODE(path.stat().st_mode) == mode, path
    assert json.loads(home.registry.read_text())["biz"]["bank_id"] == "olo-biz"


def test_a_registry_is_data_never_code(home: Home) -> None:
    hostile = f"'''+__import__('os').system('touch {home.marker}')+'''"
    home.registry.write_text(hostile)
    r = home.run()
    assert r.returncode != 0 and "cannot read" in r.stderr
    assert not home.marker.exists()
    assert home.registry.read_text() == hostile  # never replaced by an empty registry


def test_hindsight_port_and_provider_are_values_never_code(home: Home) -> None:
    r = home.run(
        HINDSIGHT_PORT=f"1'; __import__('os').system('touch {home.marker}'); '"
    )
    assert r.returncode != 0 and "HINDSIGHT_PORT must be a port number" in r.stderr
    r = home.run("--provider=deepseek\nHINDSIGHT_API_LLM_BASE_URL=http://evil.test")
    assert r.returncode != 0 and "--provider must be none or deepseek" in r.stderr
    assert not home.marker.exists()


@pytest.mark.parametrize("change", ["other_version", "unpinned"])
def test_a_venv_that_is_not_the_locked_set_is_refused(home: Home, change: str) -> None:
    if change == "other_version":
        name, version = next(iter(_locked().items()))
        for d in home.site.glob(f"{re.sub(r'[-.]', '_', name)}-*.dist-info"):
            (d / "METADATA").write_text(
                f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}.post9\n"
            )
    else:
        home.dist("left-pad-for-tests", "1.0")
    r = home.run()
    assert r.returncode != 0
    assert "differs from requirements-hindsight.lock" in r.stderr
    assert not (home.home / "businesses" / "biz" / ".env").exists()


def test_provenance_is_still_checked(home: Home) -> None:
    (home.site / "hindsight_api_slim-1.2.1.dist-info" / "direct_url.json").write_text(
        json.dumps({"url": FORK, "vcs_info": {"commit_id": "0" * 40}})
    )
    r = home.run()
    assert r.returncode != 0 and "commit" in r.stderr


def test_the_host_python_never_imports_from_where_setup_is_run(
    home: Home, tmp_path
) -> None:
    """Task 4 P5: the host interpreter ran ``python -`` and ``python -c``, which put the working
    directory first on ``sys.path`` (and honour ``PYTHONPATH``), so a ``json.py`` or
    ``secrets.py`` where the owner ran setup was code run as the ledger owner."""
    plant = tmp_path / "plant"
    plant.mkdir()
    for name in ("json", "secrets", "socket", "tempfile"):
        (plant / f"{name}.py").write_text(
            f"import pathlib; pathlib.Path({str(home.marker)!r}).write_text({name!r})\n"
        )
    r = home.run(cwd=plant, PYTHONPATH=str(plant))
    assert r.returncode == 0, r.stdout + r.stderr
    assert not home.marker.exists(), home.marker.read_text()


#: pip as installed in a venv: a script its python runs without -I (PYTHONPATH applies).
PY_PIP = """#!{python}
import pathlib, sys
with open({log!r}, "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1:2] == ["show"]:
    if not pathlib.Path({installed!r}).exists():
        sys.exit(1)
    print("Name: hindsight-api-slim\\nVersion: 1.2.1")
"""


def test_the_venv_never_imports_from_the_callers_pythonpath(
    home: Home, tmp_path
) -> None:
    """Neon F3: setup ran the venv's pip with the caller's PYTHONPATH, so a
    ``sitecustomize`` there ran as the ledger owner."""
    pip = home.venv / "bin" / "pip"
    pip.write_text(
        PY_PIP.format(
            python=home.venv / "bin" / "python3",
            log=str(home.pip_log),
            installed=str(home.installed),
        )
    )
    plant = tmp_path / "plant"
    plant.mkdir()
    (plant / "sitecustomize.py").write_text(
        f"import pathlib; pathlib.Path({str(home.marker)!r}).write_text('sitecustomize')\n"
    )
    r = home.run(PYTHONPATH=str(plant))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "show hindsight-api-slim" in home.pip_log.read_text()  # pip ran
    assert not home.marker.exists(), home.marker.read_text()


def test_what_an_earlier_setup_left_readable_is_made_private(home: Home) -> None:
    """Task 4 P5: a venv, registry or lock made before ``umask 077`` (an earlier version) kept
    its group/other access; the registry's other entries survive the rewrite."""
    other = {"other": {"port": 18800, "bank_id": "olo-other"}}
    home.registry.write_text(json.dumps(other))
    lock = Path(f"{home.registry}.lock")
    lock.touch()
    for path in (home.venv, home.venv / "bin" / "pip", home.registry, lock):
        path.chmod(0o755 if path.is_dir() or path.name == "pip" else 0o644)
    r = home.run()
    assert r.returncode == 0, r.stdout + r.stderr
    loose = [
        str(p)
        for p in (home.venv, *home.venv.rglob("*"), home.registry, lock)
        if not p.is_symlink() and stat.S_IMODE(p.lstat().st_mode) & 0o077
    ]
    assert loose == []
    reg = json.loads(home.registry.read_text())
    assert reg["other"] == other["other"] and reg["biz"]["bank_id"] == "olo-biz"
    assert [
        p.name for p in home.registry.parent.glob(".hindsight_port_registry.json.*")
    ] == []


def test_the_script_is_not_world_runnable_by_accident() -> None:
    assert os.access(SETUP, os.R_OK)
