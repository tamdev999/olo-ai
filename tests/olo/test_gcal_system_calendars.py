"""Google's generated calendars are never synced (EXTRACTION_ACTIVATION.md §7.5).

The rule meant to skip Google's holiday and birthday calendars matched only
ids starting with ``#``.  Real ids look like
``en.usa#holiday@group.v.calendar.google.com``, so a business that
subscribed to "Holidays in United States" had that calendar synced.  Google
expires its sync token on use, so every other run re-synced it in full: 100
duplicate events and a ``partial`` run each time, live.

The real ``GcalAdapter`` runs through ``run_source`` against the fake Google
API.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from olo.adapters import gcal
from olo.adapters.gcal import GcalAdapter
from olo.runner import run_source
from tests.olo.fake_google import FakeGoogleServer

pytestmark = pytest.mark.not_integration

HOLIDAYS = "en.usa#holiday@group.v.calendar.google.com"
BIRTHDAYS = "addressbook#contacts@group.v.calendar.google.com"
WEEK_NUMBERS = "e_2_en#weeknum@group.v.calendar.google.com"
SYSTEM = (HOLIDAYS, BIRTHDAYS, WEEK_NUMBERS)
TEAM = "team@group.calendar.google.com"          # a shared calendar: synced


class Account:
    def __init__(self, fake: FakeGoogleServer, db: Path) -> None:
        self.fake, self.db = fake, db

    def sync(self, runs: int = 10) -> None:
        from olo.google.http import GoogleClient
        for _ in range(runs):
            client = GoogleClient(self.fake.make_credentials("biz", gmail_readonly=True))
            client._access_token = self.fake.tokens.access_token
            adapter = GcalAdapter({"account": "biz", "lookback_days": "30"}, client=client)
            if run_source(adapter, db_path=self.db).status == "succeeded":
                return
        pytest.fail("the calendar sync never completed")

    def query(self, sql: str, params: tuple = ()) -> list[tuple]:
        with sqlite3.connect(self.db) as conn:
            return [tuple(r) for r in conn.execute(sql, params)]

    def cursor(self) -> dict:
        return json.loads(self.query("SELECT cursor FROM sync_checkpoints")[0][0])

    def calendar_signals(self, cal_id: str) -> int:
        return self.query("SELECT COUNT(*) FROM signals WHERE kind LIKE 'calendar.event.%'"
                          " AND json_extract(payload, '$.calendar_id')=?", (cal_id,))[0][0]

    def last_run(self) -> tuple:
        return self.query("SELECT status, fetched, duplicates FROM ingest_runs"
                          " ORDER BY started_at DESC, rowid DESC LIMIT 1")[0]


@pytest.fixture()
def fake():
    with FakeGoogleServer(email="owner@biz.example") as f:
        yield f


def _calendars(fake: FakeGoogleServer) -> None:
    for cal in (*SYSTEM, TEAM):
        fake.add_secondary_calendar_with_events(cal, event_ids=[f"{cal[:4]}-1", f"{cal[:4]}-2"])


def test_initial_discovery_registers_shared_calendars_but_no_system_calendar(fake, tmp_path):
    _calendars(fake)
    account = Account(fake, tmp_path / "olo.db")
    account.sync()
    cals = set(account.cursor()["cals"])
    assert TEAM in cals and not cals & set(SYSTEM)
    assert account.calendar_signals(TEAM) == 2
    assert all(account.calendar_signals(c) == 0 for c in SYSTEM)


def test_a_system_calendar_added_later_is_never_announced_or_synced(fake, tmp_path):
    account = Account(fake, tmp_path / "olo.db")
    account.sync()
    _calendars(fake)
    account.sync()
    added = [r[0] for r in account.query(
        "SELECT json_extract(payload, '$.calendar_id') FROM signals"
        " WHERE kind='calendar.calendar.added'")]
    assert added == [TEAM]
    assert set(account.cursor()["cals"]) & set(SYSTEM) == set()
    assert all(account.calendar_signals(c) == 0 for c in SYSTEM)
    assert account.calendar_signals(TEAM) == 2


def test_a_holiday_calendar_synced_before_the_fix_stops_resyncing_and_keeps_its_evidence(
        fake, tmp_path, monkeypatch):
    """The live state: the holiday calendar registered by the old rule, and
    Google expiring its sync token on every use."""
    account = Account(fake, tmp_path / "olo.db")
    account.sync()
    holidays = fake.add_secondary_calendar_with_events(HOLIDAYS, event_ids=["h1", "h2", "h3"])
    with monkeypatch.context() as old:
        old.setattr(gcal, "_is_system_calendar", lambda cal_id: cal_id.startswith("#"))
        account.sync()
        assert account.calendar_signals(HOLIDAYS) == 3
        holidays.expire_next_sync = True
        account.sync()
        assert account.last_run()[2] == 3          # before: a full re-sync of duplicates
    tokens = {c: s.get("sync_token") for c, s in account.cursor()["cals"].items()
              if c != HOLIDAYS}

    holidays.expire_next_sync = True
    account.sync()
    assert account.last_run() == ("succeeded", 0, 0)   # nothing re-fetched
    cursor = account.cursor()
    assert HOLIDAYS not in cursor["cals"] and HOLIDAYS not in (cursor.get("cycle") or [])
    # The other calendars keep their sync state; the holiday evidence stays.
    assert {c: s.get("sync_token") for c, s in cursor["cals"].items()} == tokens
    assert account.calendar_signals(HOLIDAYS) == 3
    account.sync()
    assert account.last_run() == ("succeeded", 0, 0)
