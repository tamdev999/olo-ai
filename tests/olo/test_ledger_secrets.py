"""The business agent's identity cannot read operator secrets, and the shared ledger keeps modes
its readers can use (independent audit V9), under real Linux users.

Before the fix, ``hermes olo operator`` kept its operators' salted PBKDF2 verifiers and grant
hashes in ``olo.db``, which the ledger group (the business agent's and the executor's users)
reads, and the Google credential directory's intermediate level was created group-listable
inside the shared ledger directory before being tightened.  The audit's concern that ``-wal``
and ``-shm`` recreated under a strict umask would lock the readers out did not reproduce:
SQLite gives them the database's own mode; the test stays as a guard.

One business laid out as in production (``tests/olo/identities.py``): the ledger owner owns
``olo.db`` and shares it read-only with the ledger group.  Needs root; skipped elsewhere.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterator

import pytest

from tests.olo.identities import (
    Business,
    chown_tree,
    env,
    identities,
    py,
    roles,
    setpriv,
)

pytestmark = [
    pytest.mark.platforms("linux"),
    pytest.mark.skipif(
        os.name != "posix" or os.geteuid() != 0,
        reason="creates OS users and switches identity: needs root (the WSL test host)",
    ),
]

PASSPHRASE = "operator-passphrase-for-tests"

#: As the ledger owner, an operator enrolled as Olo did before the fix: verifier and grant in
#: olo.db itself (argv: hermes home; prints the verifier's salt and hash, hex).
OLD_ENROLMENT = """
import json, os, secrets, sys
from pathlib import Path
from olo.operator import _hash, _sha
from olo.store import connect
conn = connect(Path(sys.argv[1]) / "olo" / "olo.db")
conn.executescript('''
CREATE TABLE IF NOT EXISTS operator_credentials (actor TEXT PRIMARY KEY, salt BLOB NOT NULL,
  key_hash BLOB NOT NULL, iterations INTEGER NOT NULL, enrolled_at TEXT NOT NULL,
  enrolled_by TEXT NOT NULL, revoked_at TEXT);
CREATE TABLE IF NOT EXISTS operator_grants (grant_id TEXT PRIMARY KEY, actor TEXT NOT NULL,
  secret_hash TEXT NOT NULL, issued_at TEXT NOT NULL, expires_at TEXT NOT NULL);''')
salt = secrets.token_bytes(16)
key = _hash(sys.argv[2], salt, 600_000)
grant = _sha(secrets.token_hex(16))
conn.execute("INSERT INTO operator_credentials VALUES ('ops', ?, ?, 600000, 't', 'bootstrap', NULL)",
             (salt, key))
conn.execute("INSERT INTO operator_grants VALUES ('g1', 'ops', ?, 't', 't')", (grant,))
conn.close()
print(json.dumps([salt.hex(), key.hex(), grant]))
"""

#: As the ledger owner: open the ledger the way every owner command does (argv: home, pass).
MIGRATE = """
import json, sys
from datetime import UTC, datetime
from pathlib import Path
from olo.operator import authorize, migrate, operators
from olo.signals import format_utc
from olo.store import connect
conn = connect(Path(sys.argv[1]) / "olo" / "olo.db")
migrate(conn)
grant = authorize(conn, "ops", sys.argv[2], now=format_utc(datetime.now(UTC)))
print(json.dumps({"operators": operators(conn), "grant": bool(grant.grant_id)}))
"""

#: As any user: which of the needles appear in which files, and what opening them does.
SEARCH = """
import json, sqlite3, sys
needles = [bytes.fromhex(h) for h in json.loads(sys.argv[1])[:2]] + [json.loads(sys.argv[1])[2].encode()]
out = {}
for path in sys.argv[2:]:
    try:
        data = open(path, "rb").read()
        out[path] = sum(n in data for n in needles)
    except OSError as exc:
        out[path] = type(exc).__name__
print(json.dumps(out))
"""

#: As the agent: read the ledger as its tool does.
READ = """
import json, sqlite3, sys
try:
    c = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True)
    print(json.dumps(c.execute("SELECT COUNT(*) FROM provider_records").fetchone()[0]))
except sqlite3.Error as exc:
    print(json.dumps(f"{type(exc).__name__}: {exc}"))
"""

#: As the agent: hold a read transaction on the ledger (argv: ledger) until stdin closes.
HOLD = """
import sqlite3, sys
c = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True, isolation_level=None)
c.execute("BEGIN")
c.execute("SELECT COUNT(*) FROM provider_records").fetchone()
print("held", flush=True)
sys.stdin.read()
c.execute("COMMIT")
"""

#: As the ledger owner: one owner command's opening of the ledger (argv: home).
TRY = """
import json, sys
from pathlib import Path
from olo.operator import migrate
from olo.store import connect
try:
    migrate(connect(Path(sys.argv[1]) / "olo" / "olo.db"))
    print(json.dumps("done"))
except RuntimeError:
    print(json.dumps("pending"))
"""

#: As the ledger owner: a new ledger in its own home (argv: home).
NEW_LEDGER = """
import json, sys
from pathlib import Path
from olo.store import connect, migrate
migrate(connect(Path(sys.argv[1]) / "olo" / "olo.db"))
print(json.dumps(True))
"""

#: As the owner: the journal files gone, then reopened under *umask* (argv: home, umask).
REOPEN = """
import json, os, sys
from pathlib import Path
db = Path(sys.argv[1]) / "olo" / "olo.db"
for suffix in ("-wal", "-shm"):
    Path(f"{db}{suffix}").unlink(missing_ok=True)
os.umask(int(sys.argv[2], 8))
from olo.store import connect
conn = connect(db)
conn.execute("SELECT COUNT(*) FROM provider_records").fetchone()
print(json.dumps({s: oct(os.stat(f"{db}{s}").st_mode & 0o777) for s in ("", "-wal", "-shm")}))
"""

#: As the owner: the Google credential directory, created under a permissive umask.
CRED_DIR = """
import json, os, sys
os.umask(0o022)
from olo.google.credentials import _cred_dir
d = _cred_dir()
print(json.dumps([oct(os.stat(d.parent).st_mode & 0o7777), oct(os.stat(d).st_mode & 0o7777)]))
"""


@pytest.fixture(scope="module")
def biz() -> Iterator[Business]:
    base = Path(tempfile.mkdtemp(prefix="olo-secrets-", dir="/tmp"))
    base.chmod(0o755)
    users, groups = roles("s")
    try:
        with identities(users, groups) as ids:
            b = Business(base, ids, "s", "bizsec")
            b.agent_home.mkdir()
            os.chown(b.agent_home, b.agent.pw_uid, b.agent.pw_gid)
            with pytest.MonkeyPatch.context() as mp:
                with b.fresh_ledger(mp):
                    pass
            yield b
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _files(b: Business) -> list[str]:
    return [str(b.ledger), f"{b.ledger}-wal", f"{b.ledger}-shm"]


def test_operator_secrets_move_out_of_the_ledger_and_still_authorize(
    biz: Business,
) -> None:
    needles = py(
        biz.owner, OLD_ENROLMENT, biz.owner_home, str(biz.owner_home), PASSPHRASE
    )
    # The control: in the old layout the agent's user reads the verifier from olo.db.
    before = py(biz.agent, SEARCH, biz.agent_home, json.dumps(needles), *_files(biz))
    assert sum(v for v in before.values() if isinstance(v, int)) >= 2, before

    migrated = biz.owner_py(MIGRATE, str(biz.owner_home), PASSPHRASE)
    assert migrated == {"operators": ["ops"], "grant": True}

    private = biz.owner_home / "olo_private" / "operators.db"
    after = py(
        biz.agent,
        SEARCH,
        biz.agent_home,
        json.dumps(needles),
        *_files(biz),
        str(private),
    )
    assert {p: after[p] for p in _files(biz)} == dict.fromkeys(_files(biz), 0), after
    assert after[str(private)] == "PermissionError"
    assert (
        py(biz.agent, READ, biz.agent_home, str(biz.ledger)) >= 1
    )  # the ledger still reads
    st = private.stat()
    assert (st.st_uid, st.st_mode & 0o777) == (biz.owner.pw_uid, 0o600)
    assert (private.parent.stat().st_mode & 0o777) == 0o700


def _modes(b: Business) -> dict[str, int]:
    return {p: os.stat(p).st_mode & 0o777 for p in _files(b)}


def test_a_busy_reader_keeps_the_ledger_closed_until_the_move_completes(
    biz: Business,
) -> None:
    """Independent audit N1: the move stopped by a reader in the ledger group no longer
    reports success on the next run while the values stay in olo.db-wal."""
    with pytest.MonkeyPatch.context() as mp:
        with biz.fresh_ledger(mp):
            pass
    needles = py(
        biz.owner, OLD_ENROLMENT, biz.owner_home, str(biz.owner_home), PASSPHRASE
    )
    hold = subprocess.Popen(
        [*setpriv(biz.agent), sys.executable, "-c", HOLD, str(biz.ledger)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=env(biz.agent_home),
    )
    try:
        assert hold.stdout.readline().strip() == "held"
        assert biz.owner_py(TRY, str(biz.owner_home)) == "pending"
        assert (
            biz.owner_py(TRY, str(biz.owner_home)) == "pending"
        )  # still held: no success
        # Pending: nothing the group did not already hold open is readable by it.
        assert _modes(biz) == dict.fromkeys(_files(biz), 0o600)
        assert (biz.ledger_dir / "olo.db-secrets-pending").exists()
        closed = py(
            biz.agent, SEARCH, biz.agent_home, json.dumps(needles), *_files(biz)
        )
        assert set(closed.values()) == {"PermissionError"}, closed
        assert not isinstance(py(biz.agent, READ, biz.agent_home, str(biz.ledger)), int)
    finally:
        hold.stdin.close()
        hold.wait(timeout=60)

    migrated = biz.owner_py(MIGRATE, str(biz.owner_home), PASSPHRASE)
    assert migrated == {"operators": ["ops"], "grant": True}
    after = py(biz.agent, SEARCH, biz.agent_home, json.dumps(needles), *_files(biz))
    assert after == dict.fromkeys(_files(biz), 0), after
    assert _modes(biz) == dict.fromkeys(_files(biz), 0o640)
    assert not (biz.ledger_dir / "olo.db-secrets-pending").exists()
    assert isinstance(py(biz.agent, READ, biz.agent_home, str(biz.ledger)), int)


def test_sharing_is_refused_while_the_ledger_may_hold_operator_secrets(
    biz: Business,
) -> None:
    from olo.executor import install

    home = biz.owner_home.parent / "owner_unshared"
    ledger_dir = biz.owner_home.parent / "ledger_unshared"
    home.mkdir(mode=0o700)
    (home / "olo").mkdir(mode=0o700)
    chown_tree(home, biz.owner.pw_uid, biz.owner.pw_gid)
    py(biz.owner, NEW_LEDGER, home, str(home))
    needles = py(biz.owner, OLD_ENROLMENT, home, str(home), PASSPHRASE)

    with pytest.raises(RuntimeError, match="may still be in its files"):
        install.share_ledger(
            home, ledger_dir, owner=biz.owner.pw_name, group=biz.ledger_group
        )
    assert (home / "olo").is_dir() and not (home / "olo").is_symlink()
    assert not ledger_dir.exists()  # nothing moved, nothing opened to the group

    assert py(biz.owner, MIGRATE, home, str(home), PASSPHRASE)["operators"] == ["ops"]
    ledger = install.share_ledger(
        home, ledger_dir, owner=biz.owner.pw_name, group=biz.ledger_group
    )
    files = [str(ledger), f"{ledger}-wal", f"{ledger}-shm"]
    found = py(biz.agent, SEARCH, biz.agent_home, json.dumps(needles), *files)
    assert found == dict.fromkeys(files, 0), found


@pytest.mark.parametrize("umask", ["077", "022"])
def test_journal_files_recreated_under_any_umask_keep_the_ledgers_modes(
    biz: Business, umask: str
) -> None:
    modes = biz.owner_py(REOPEN, str(biz.owner_home), umask)
    assert modes == {"": "0o640", "-wal": "0o640", "-shm": "0o640"}, modes
    assert isinstance(py(biz.agent, READ, biz.agent_home, str(biz.ledger)), int)


def test_the_credential_directory_is_never_open_to_the_ledger_group(
    biz: Business,
) -> None:
    modes = biz.owner_py(CRED_DIR, str(biz.owner_home))
    assert modes == ["0o700", "0o700"]
    listing = py(
        biz.agent,
        SEARCH,
        biz.agent_home,
        json.dumps(["00", "00", ""]),
        str(biz.ledger_dir / "credentials" / "google" / "nothing"),
    )
    assert set(listing.values()) == {"PermissionError"}
