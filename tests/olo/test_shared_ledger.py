"""The ledger shared read-only with the business agent and the executor (M4 batch 4): what Olo's
own code keeps, and how the business agent's profile finds the ledger.  Runs under any uid;
the OS boundary itself (another user reading, never writing) is shown under real identities in
test_executor_isolation.py.
"""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from olo.store import connect

pytestmark = pytest.mark.platforms("linux")


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def test_a_shared_ledger_keeps_group_read_and_its_journal_files(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o2770)  # setgid: shared; the group-write bit must not survive
    conn = connect(shared / "olo.db")
    conn.execute("CREATE TABLE t (v)")
    conn.close()
    assert _mode(shared) == 0o2750
    assert _mode(shared / "olo.db") == 0o640
    # A reader in the group cannot create the -wal and -shm files: closing keeps them.
    assert (shared / "olo.db-wal").exists() and (shared / "olo.db-shm").exists()

    private = tmp_path / "private"
    private.mkdir(mode=0o755)
    conn = connect(private / "olo.db")
    conn.execute("CREATE TABLE t (v)")
    conn.close()
    assert _mode(private) == 0o700 and _mode(private / "olo.db") == 0o600
    assert not (private / "olo.db-wal").exists()


def test_a_business_agent_profile_reads_the_ledger_it_is_linked_to(
    tmp_path: Path, monkeypatch
) -> None:
    from olo.paths import business_ledger

    home = tmp_path / "agent"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    assert business_ledger() is None
    assert not (home / "olo").exists()  # looking creates nothing
    (home / "olo").mkdir()
    (home / "olo" / "ledger.json").write_text(
        json.dumps({"ledger": "/srv/owner/olo/olo.db"})
    )
    assert business_ledger() == Path("/srv/owner/olo/olo.db")
    (home / "olo" / "olo.db").touch()  # a profile owning a ledger reads its own
    assert business_ledger() == home / "olo" / "olo.db"


def test_a_linked_profile_is_a_business_profile_and_refuses_a_ledger_it_can_write(
    tmp_path: Path, monkeypatch
) -> None:
    from hermes_cli import plugins
    from olo.agent_profile import business_agent_guard
    from olo.hermes_plugin.cli_agent import link_ledger
    from tests.olo.live_agent import turn

    owner = tmp_path / "owner"
    owner.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(owner))
    plugins._reset_plugin_managers_for_tests()
    with turn.business(owner):
        pass
    agent = tmp_path / "agent"
    agent.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(agent))
    plugins._reset_plugin_managers_for_tests()
    # Same uid: the ledger is writable here, so this profile cannot be the business agent's.
    with pytest.raises(SystemExit, match="writable by this OS user"):
        link_ledger(owner / "olo" / "olo.db")
    assert (
        business_agent_guard("read_file") is None
    )  # not linked: not a business profile
    (agent / "olo" / "ledger.json").write_text(
        json.dumps({"ledger": str(owner / "olo" / "olo.db")})
    )
    blocked = business_agent_guard("read_file", {"path": str(owner / "olo" / "olo.db")})
    assert blocked and blocked["action"] == "block"
    assert business_agent_guard("olo_customer_context") is None
