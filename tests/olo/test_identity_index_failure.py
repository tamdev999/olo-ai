"""A Rolodex that cannot be read is a failure, never an empty Rolodex (independent audit V10).

Before the fix, ``run_source`` loaded the contact index and the business's own addresses with
``except Exception: identifier_map = {}``, and ``load_contact_index`` returned what it had when
the identifier-dispute table could not be read: a database read that failed became evidence
that no customer was known and no identifier was disputed.  On the baseline, a known
customer's next mail was then left ``failed`` while the run reported ``succeeded`` (its own
reads failed too, so no second contact was made here; an index that fails while the stage's
reads succeed would lose the known customer).  An exception escaping the identity stage was
dropped too.

The real runner, over Gmail-shaped signals (tests/olo/test_s5_pipeline.py); a read failure is
made the way SQLite reports a denied or failed read (``sqlite3.DatabaseError``), on one table.
"""

from __future__ import annotations

import sqlite3

import pytest

from olo.runner import run_source
from olo.store import connect
from tests.olo.test_s5_pipeline import Adapter, content

pytestmark = pytest.mark.not_integration

ASK = "Could you move ORD-1 to 2024-04-15?"


def _deny_reads_of(table: str):
    real = connect

    def connect_denying(path=None):
        conn = real(path)

        def authorizer(action, arg1, arg2, db, source):
            if action == sqlite3.SQLITE_READ and arg1 == table:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn.set_authorizer(authorizer)
        return conn

    return connect_denying


def _contacts(db) -> int:
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]


def _identity(db, signal: str) -> str:
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "SELECT identity_status FROM signal_resolution WHERE signal_id=?", (signal,)
        ).fetchone()[0]


@pytest.fixture()
def known(tmp_path):
    """A ledger where the customer is already known."""
    db = tmp_path / "olo.db"
    a = Adapter()
    a.queue.append(content("m1", sent=False, body=ASK, day=1))
    assert run_source(a, db_path=db).status == "succeeded"
    assert _contacts(db) == 1 and _identity(db, "c:m1") == "resolved"
    return db, a


@pytest.mark.parametrize(
    "table", ["contact_identifiers", "identifier_conflicts", "contacts"]
)
def test_an_unreadable_identity_index_fails_the_run_and_creates_no_contact(
    known, monkeypatch, table: str
) -> None:
    db, a = known
    a.queue.append(content("m2", sent=False, body="Thanks, any news?", day=2))
    monkeypatch.setattr("olo.runner.connect", _deny_reads_of(table))
    with pytest.raises(sqlite3.DatabaseError):
        run_source(a, db_path=db)
    monkeypatch.undo()
    with sqlite3.connect(db) as conn:
        status, error = conn.execute(
            "SELECT status, error FROM ingest_runs ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
    assert status == "failed" and f"access to {table}." in error
    assert _contacts(db) == 1  # before: a second contact for the same customer
    # Recoverable: the next run, able to read, attributes the mail to the known customer.
    a.queue.append(content("m2", sent=False, body="Thanks, any news?", day=2))
    assert run_source(a, db_path=db).status == "succeeded"
    assert _identity(db, "c:m2") == "resolved" and _contacts(db) == 1


def test_an_error_escaping_the_identity_stage_is_reported_and_recovered(
    known, monkeypatch
) -> None:
    db, a = known
    a.queue.append(content("m3", sent=False, body="Still there?", day=3))

    def broken(*args, **kwargs):
        raise RuntimeError("identity stage broke")

    monkeypatch.setattr("olo.runner._run_identity_stage", broken)
    r = run_source(a, db_path=db)
    monkeypatch.undo()
    assert any("identity failed" in d for d in r.degraded), r.degraded
    with sqlite3.connect(db) as conn:
        health = conn.execute(
            "SELECT status FROM pipeline_health WHERE stage='identity'"
        ).fetchone()[0]
    assert health == "failed" and _identity(db, "c:m3") == "pending"
    assert run_source(a, db_path=db).status == "succeeded"  # recovery resumes it
    assert _identity(db, "c:m3") == "resolved"
