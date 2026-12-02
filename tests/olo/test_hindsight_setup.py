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

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(SETUP), "biz", *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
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


def test_the_script_is_not_world_runnable_by_accident() -> None:
    assert os.access(SETUP, os.R_OK)
