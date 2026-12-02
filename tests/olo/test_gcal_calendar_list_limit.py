"""More calendar-list changes than one batch may hold (independent audit V10).

Before the fix, an incremental ``calendarList`` page became one signal per change, all returned
at once with a comment that "the runner handles batches larger than limit": the runner refuses
them (``AdapterContractError``), so a business that added or removed more calendars than the
batch limit between two runs failed every run from then on.  Now at most *limit* changes are
emitted per batch and the rest wait in the committed cursor, their calendars registered only
with the signal that announces them.

The real ``GcalAdapter`` runs through ``run_source`` against the fake Google API, one batch per
run with a fresh adapter each time (a restart between every batch).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from olo.adapters.gcal import GcalAdapter
from olo.runner import run_source
from tests.olo.fake_google import FakeGoogleServer

pytestmark = pytest.mark.not_integration

LIMIT = 3
CALS = [f"team{i}@group.calendar.google.com" for i in range(8)]


class Account:
    def __init__(self, fake: FakeGoogleServer, db: Path) -> None:
        self.fake, self.db = fake, db
        self.failures: list[str] = []

    def adapter(self) -> GcalAdapter:
        from olo.google.http import GoogleClient

        client = GoogleClient(self.fake.make_credentials("biz", gmail_readonly=True))
        client._access_token = self.fake.tokens.access_token
        return GcalAdapter({"account": "biz", "lookback_days": "30"}, client=client)

    def sync(self, runs: int = 40) -> None:
        """One batch per run until a run finishes the cycle."""
        for _ in range(runs):
            try:
                r = run_source(
                    self.adapter(), db_path=self.db, limit=LIMIT, max_batches=1
                )
            except Exception as exc:  # the runner records the failure and re-raises it
                self.failures.append(f"{type(exc).__name__}: {exc}")
                return
            if r.status == "succeeded":
                return
        pytest.fail("the calendar list never finished")

    def signals(self, kind: str) -> list[str]:
        with sqlite3.connect(self.db) as conn:
            return [
                r[0]
                for r in conn.execute(
                    "SELECT external_id FROM signals WHERE kind=? ORDER BY external_id",
                    (kind,),
                )
            ]

    def registered(self) -> set[str]:
        with sqlite3.connect(self.db) as conn:
            cursor = conn.execute("SELECT cursor FROM sync_checkpoints").fetchone()[0]
        return set(json.loads(cursor)["cals"])

    def max_batch(self) -> int:
        with sqlite3.connect(self.db) as conn:
            return conn.execute("SELECT MAX(fetched) FROM ingest_runs").fetchone()[0]


@pytest.fixture()
def account(tmp_path):
    with FakeGoogleServer(email="owner@biz.example") as fake:
        a = Account(fake, tmp_path / "olo.db")
        a.sync()  # bootstrap: the full calendar list
        assert not a.failures, a.failures
        yield a


def test_more_added_calendars_than_a_batch_holds_are_all_announced_once(
    account,
) -> None:
    for cal in CALS:
        account.fake.add_secondary_calendar(cal, summary=f"Team {cal[4]}")
    account.sync()
    assert account.failures == []  # before: AdapterContractError, 8 signals, limit=3
    added = account.signals("calendar.calendar.added")
    assert len(added) == len(set(added)) == len(CALS)
    assert set(CALS) <= account.registered()
    assert account.max_batch() <= LIMIT


def test_more_removed_calendars_than_a_batch_holds_are_all_announced_once(
    account,
) -> None:
    for cal in CALS:
        account.fake.add_secondary_calendar(cal)
    account.sync()
    for cal in CALS[:5]:
        account.fake.calendar.remove_secondary_calendar(cal)
    account.sync()
    assert account.failures == []
    removed = account.signals("calendar.calendar.removed")
    assert len(removed) == len(set(removed)) == 5
    assert account.registered() & set(CALS) == set(CALS[5:])
