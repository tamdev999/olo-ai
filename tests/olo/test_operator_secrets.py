"""Moving operator secrets out of the ledger survives a busy reader and a crash (independent
audit N1), with real SQLite connections.

Before the fix, ``attach_secrets`` dropped the legacy tables, then raised when a reader kept
the write-ahead log from being truncated, and the next call saw no legacy table and returned:
every verifier and grant stayed in ``olo.db-wal``, which the ledger group reads (Neon's
reverify_task4 V9, reproduced on c5ed2b21: 3 of 3 values after the retry).  A store written by
that code has its ledger scrubbed once more.

The files under real identities (closed to the group while the move is pending, the share
refused): test_ledger_secrets.py.
"""

from __future__ import annotations

import os
import secrets
import sqlite3
import stat
from pathlib import Path

import pytest

from olo.operator import _SECRET_DDL, attach_secrets, authorize, operators
from olo.paths import ledger_files, secrets_pending_marker
from olo.store import connect
from olo.store import migrate as migrate_store

PASS = "operator-passphrase-for-tests"
NOW = "2026-12-02T12:00:00.000000Z"

_LEGACY = """
CREATE TABLE operator_credentials (actor TEXT PRIMARY KEY, salt BLOB NOT NULL,
  key_hash BLOB NOT NULL, iterations INTEGER NOT NULL, enrolled_at TEXT NOT NULL,
  enrolled_by TEXT NOT NULL, revoked_at TEXT);
CREATE TABLE operator_grants (grant_id TEXT PRIMARY KEY, actor TEXT NOT NULL,
  secret_hash TEXT NOT NULL, issued_at TEXT NOT NULL, expires_at TEXT NOT NULL);
"""


def _ledger(tmp_path: Path) -> tuple[Path, list[bytes]]:
    """A ledger as Olo wrote it before the move: one operator's verifier and a grant hash in
    olo.db, in frames of its write-ahead log (as a shared ledger keeps it); returns the
    values to look for."""
    from olo.operator import _hash

    db = tmp_path / "olo" / "olo.db"
    conn = connect(db)
    conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
    migrate_store(conn)
    conn.executescript(_LEGACY)
    salt, grant = secrets.token_bytes(16), secrets.token_hex(32)
    key = _hash(PASS, salt, 1000)
    conn.execute(
        "INSERT INTO operator_credentials VALUES ('ops', ?, ?, 1000, 't', 'boot', NULL)",
        (salt, key),
    )
    conn.execute(
        "INSERT INTO operator_grants VALUES ('g1', 'ops', ?, 't', 't')", (grant,)
    )
    conn.close()
    return db, [salt, key, grant.encode()]


def _found(db: Path, needles: list[bytes]) -> int:
    """How many of *needles* any of the ledger's files still holds (counts, never values)."""
    data = b"".join(p.read_bytes() for p in ledger_files(db) if p.exists())
    return sum(n in data for n in needles)


def _attach(db: Path, store: Path) -> sqlite3.Connection:
    conn = connect(db)
    attach_secrets(conn, path=store)
    return conn


def test_a_busy_reader_leaves_the_move_pending_until_a_later_call_empties_the_log(
    tmp_path: Path,
) -> None:
    db, needles = _ledger(tmp_path)
    store = tmp_path / "operators.db"
    assert _found(db, needles) == 3  # the control: the values are in the ledger's files

    reader = sqlite3.connect(f"file:{db}?mode=ro", uri=True, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    for _ in range(
        2
    ):  # the retry while the reader still holds the log stays pending too
        with pytest.raises(RuntimeError):
            _attach(db, store)
    assert secrets_pending_marker(db).exists()
    if os.name != "nt":
        modes = {
            p.name: stat.S_IMODE(p.stat().st_mode)
            for p in ledger_files(db)
            if p.exists()
        }
        assert all(m & 0o077 == 0 for m in modes.values()), modes
    reader.execute("COMMIT")
    reader.close()

    conn = _attach(db, store)
    assert not secrets_pending_marker(db).exists()
    assert _found(db, needles) == 0
    assert not Path(f"{db}-wal").exists() or Path(f"{db}-wal").stat().st_size == 0
    assert operators(conn) == ["ops"]
    assert authorize(conn, "ops", PASS, now=NOW).actor == "ops"
    conn.close()
    _attach(db, store).close()  # done: later calls change nothing
    assert _found(db, needles) == 0


def test_a_move_stopped_after_the_copy_resumes_with_every_credential(
    tmp_path: Path,
) -> None:
    db, needles = _ledger(tmp_path)
    store = tmp_path / "operators.db"
    # The state a crash between the two transactions leaves: the copy committed in the
    # store, the legacy tables still in olo.db, the marker present.
    s = sqlite3.connect(store)
    s.executescript(_SECRET_DDL.format(schema=""))
    s.execute("ATTACH DATABASE ? AS led", (str(db),))
    for t in ("operator_credentials", "operator_grants"):
        s.execute(f"INSERT INTO {t} SELECT * FROM led.{t}")
    s.commit()
    s.close()
    secrets_pending_marker(db).touch()

    conn = _attach(db, store)
    assert operators(conn) == ["ops"]
    assert conn.execute("SELECT COUNT(*) FROM opsec.operator_grants").fetchone()[0] == 1
    assert not conn.execute(
        "SELECT 1 FROM main.sqlite_master WHERE name LIKE 'operator_c%'"
    ).fetchone()
    assert authorize(conn, "ops", PASS, now=NOW).actor == "ops"
    conn.close()
    assert _found(db, needles) == 0 and not secrets_pending_marker(db).exists()


def test_a_store_written_before_the_completion_record_scrubs_its_ledger_once(
    tmp_path: Path,
) -> None:
    db, needles = _ledger(tmp_path)
    store = tmp_path / "operators.db"
    # What the audit task 3 code left after its retry: the rows in the store, the tables
    # dropped from olo.db, the values still in its files, and no completion record.
    s = sqlite3.connect(store)
    s.executescript(
        _SECRET_DDL.format(schema="").split("CREATE TABLE IF NOT EXISTS ledger")[0]
    )
    s.execute("ATTACH DATABASE ? AS led", (str(db),))
    for t in ("operator_credentials", "operator_grants"):
        s.execute(f"INSERT INTO {t} SELECT * FROM led.{t}")
    s.commit()
    s.close()
    c = sqlite3.connect(db)
    c.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
    c.executescript("DROP TABLE operator_credentials; DROP TABLE operator_grants;")
    c.close()
    assert _found(db, needles) == 3

    conn = _attach(db, store)
    assert _found(db, needles) == 0
    assert authorize(conn, "ops", PASS, now=NOW).actor == "ops"
    conn.close()


def test_a_new_ledger_records_completion_without_a_rewrite(tmp_path: Path) -> None:
    db = tmp_path / "olo" / "olo.db"
    conn = connect(db)
    migrate_store(conn)
    attach_secrets(conn, path=tmp_path / "operators.db")
    assert conn.execute("SELECT COUNT(*) FROM opsec.ledger_scrub").fetchone()[0] == 1
    assert not secrets_pending_marker(db).exists()
    conn.close()
