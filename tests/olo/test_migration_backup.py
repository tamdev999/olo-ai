"""The protected-host migration's backup tool (``scripts/olo/m4/migration_backup.py``), run as the
runbook runs it: ``python3 -I -S`` in a child process, against real files.

A ledger in WAL mode with its writer still attached keeps committed transactions in ``-wal``
until a checkpoint, so a copy of ``olo.db`` alone loses them (the control below): the tool copies
databases with SQLite's backup API.  A restore rebuilds the tree in a new place with each entry's
owner and mode, and is checked against the manifest; a changed backup, a running PostgreSQL data
directory and an existing target are refused.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

TOOL = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "olo"
    / "m4"
    / "migration_backup.py"
)

pytestmark = pytest.mark.platforms("linux")


def _tool(*args: object) -> tuple[int, dict]:
    r = subprocess.run(
        [sys.executable, "-I", "-S", str(TOOL), *map(str, args)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,  # the exit status is part of each test's result
    )
    return r.returncode, json.loads(r.stdout.strip().splitlines()[-1])


def _wal_db(path: Path, rows: int) -> sqlite3.Connection:
    """A WAL database whose writer stays attached with every row committed and none checkpointed."""
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.execute("CREATE TABLE signals (id INTEGER PRIMARY KEY, body TEXT)")
    for i in range(rows):
        conn.execute("INSERT INTO signals (body) VALUES (?)", (f"signal {i}",))
    return conn


def _rows(path: Path) -> int:
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    try:
        return conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
    finally:
        conn.close()


def _home(tmp: Path) -> Path:
    """A small Hermes home: nested private directories, files of several modes, a link, the
    ledger in WAL mode and a second database."""
    home = tmp / "home"
    (home / "olo" / "credentials" / "google").mkdir(parents=True)
    (home / "cron").mkdir()
    (home / "config.yaml").write_text("plugins:\n  enabled: [olo]\n")
    (home / "olo" / "credentials" / "google" / "placeholder.json").write_text("{}")
    os.chmod(home / "olo" / "credentials" / "google" / "placeholder.json", 0o600)
    os.chmod(home / "olo" / "credentials", 0o700)
    os.symlink("/nonexistent/checkout/olo/hermes_plugin", home / "plugin_link")
    (home / "pg_tblspc").mkdir(mode=0o750)  # empty, as PostgreSQL keeps several
    _wal_db(home / "olo" / "olo.db", 25).close()
    other = sqlite3.connect(home / "cron" / "executions.db")
    other.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY)")
    other.commit()
    other.close()
    os.chmod(home / "olo" / "olo.db", 0o640)
    return home


def test_a_live_writers_committed_transactions_are_in_the_backup(tmp_path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    writer = _wal_db(src / "olo.db", 40)
    try:
        assert Path(f"{src}/olo.db-wal").stat().st_size > 0
        naive = tmp_path / "naive.db"
        shutil.copyfile(src / "olo.db", naive)  # the copy the runbook forbids
        with pytest.raises(sqlite3.OperationalError):
            _rows(naive)  # the table itself is still only in the log
        rc, out = _tool("backup", src, tmp_path / "bk")
        assert rc == 3, out  # written, and flagged: a process held the ledger open
        assert out["databases"] == {"olo.db": "ok"}
        assert os.getpid() in next(iter(out["held_open_during_backup"].values()))
    finally:
        writer.close()
    assert _rows(tmp_path / "bk" / "data" / "olo.db") == 40
    assert _tool("verify", tmp_path / "bk") == (0, {"ok": True, "problems": []})
    assert not (tmp_path / "bk" / "data" / "olo.db-wal").exists()


def test_a_restore_rebuilds_the_tree_exactly_and_never_overwrites(tmp_path) -> None:
    home = _home(tmp_path)
    rc, out = _tool("backup", home, tmp_path / "bk")
    assert rc == 0 and out["ok"], out
    assert (tmp_path / "bk").stat().st_mode & 0o777 == 0o700
    rc, out = _tool("restore", tmp_path / "bk", tmp_path / "restored")
    assert (rc, out) == (0, {"ok": True, "problems": []})
    r = tmp_path / "restored"
    assert os.readlink(r / "plugin_link") == "/nonexistent/checkout/olo/hermes_plugin"
    assert (r / "pg_tblspc").is_dir() and not any((r / "pg_tblspc").iterdir())
    for rel in (
        "olo/olo.db",
        "olo/credentials",
        "olo/credentials/google/placeholder.json",
        "pg_tblspc",
    ):
        assert (r / rel).stat().st_mode & 0o7777 == (
            home / rel
        ).stat().st_mode & 0o7777, rel
    assert _rows(r / "olo" / "olo.db") == 25
    assert (r / "config.yaml").read_text() == (home / "config.yaml").read_text()
    # Never over anything that exists.
    assert _tool("restore", tmp_path / "bk", r)[0] == 1
    assert _tool("backup", home, tmp_path / "bk")[0] == 1
    assert _rows(r / "olo" / "olo.db") == 25


def test_a_changed_backup_is_reported_and_not_restored(tmp_path) -> None:
    home = _home(tmp_path)
    assert _tool("backup", home, tmp_path / "bk")[0] == 0
    (tmp_path / "bk" / "data" / "config.yaml").write_text("plugins: {}\n")
    db = sqlite3.connect(tmp_path / "bk" / "data" / "olo" / "olo.db")
    db.execute("DELETE FROM signals WHERE id = 3")
    db.commit()
    db.close()
    rc, out = _tool("verify", tmp_path / "bk")
    assert rc == 1 and sorted(out["problems"]) == [
        "config.yaml: content differs",
        "olo/olo.db: database differs (ok)",
    ], out
    rc, out = _tool("restore", tmp_path / "bk", tmp_path / "restored")
    assert rc == 1 and "does not match its manifest" in out["error"]
    assert not (tmp_path / "restored").exists()


def test_a_running_postgres_data_directory_is_refused(tmp_path) -> None:
    """Hindsight's embedded PostgreSQL: copied only while stopped."""
    home = _home(tmp_path)
    data = home / "businesses" / "biz" / ".pg0" / "instances" / "olo-biz"
    data.mkdir(parents=True)
    (data / "PG_VERSION").write_text("18\n")
    (data / "postmaster.pid").write_text(f"{os.getpid()}\n{data}\n")
    rc, out = _tool("backup", home, tmp_path / "bk")
    assert rc == 1 and "PostgreSQL server is running" in out["error"]
    assert not (tmp_path / "bk").exists()
    (data / "postmaster.pid").unlink()  # stopped (a stale pid file would do as well)
    assert _tool("backup", home, tmp_path / "bk")[0] == 0
    assert _tool("restore", tmp_path / "bk", tmp_path / "restored") == (
        0,
        {"ok": True, "problems": []},
    )
    assert (
        tmp_path / "restored" / data.relative_to(home) / "PG_VERSION"
    ).read_text() == "18\n"
