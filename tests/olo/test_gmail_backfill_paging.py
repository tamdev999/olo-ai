"""Gmail backfill pagination against a fake that, like Gmail, refuses page tokens it did not issue
(independent audit V5).

A batch that stops part-way through a ``messages.list`` page used to resume by sending its own
``skip:N:TOKEN`` marker to Google as ``pageToken``.  Gmail answers that with a 400, so a backfill
or a history-gap recovery longer than one batch could never finish; the old fake treated any
token it did not understand as page 1, which hid it.  Every test here runs the real
``GmailAdapter`` through ``run_source`` and restarts the adapter between batches, as the
scheduled job does.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from olo.adapters.gmail import GmailAdapter
from olo.runner import run_source
from olo.store import utc_now
from tests.olo import gmail_fixtures as gf
from tests.olo.fake_google import FakeGoogleServer

pytestmark = pytest.mark.not_integration

SOURCE = "gmail_biz"
OWNER = "owner@biz.example"


class Mailbox:
    def __init__(self, fake: FakeGoogleServer, db: Path) -> None:
        self.fake, self.db = fake, db
        self.runs: list = []
        self.clock = utc_now

    def adapter(self) -> GmailAdapter:
        """A fresh client and adapter for every run: nothing survives a restart but the cursor."""
        from olo.google.http import GoogleClient

        client = GoogleClient(self.fake.make_credentials("biz", gmail_readonly=True))
        client._access_token = self.fake.tokens.access_token
        return GmailAdapter({"account": "biz"}, client=client)

    def run(self, **kw):
        r = run_source(self.adapter(), db_path=self.db, clock=self.clock, **kw)
        self.runs.append(r)
        return r

    def mail(self, msg_id: str, *, invitation: bool = False) -> None:
        body = (
            gf.google_invitation(
                f"Invitation {msg_id}", gf.google_ics(f"{msg_id}@google.com")
            )
            if invitation
            else gf.text_part(f"Message {msg_id}: see you on the 4th.")
        )
        payload = gf.with_headers(
            body,
            gf.message_headers(
                frm="Alice <alice@x.example>",
                to=f"Owner <{OWNER}>",
                subject=f"About {msg_id}",
                msg_id=msg_id,
            ),
        )
        self.fake.gmail.add_message(
            msg_id, labels=["INBOX"], payload=payload, subject=f"About {msg_id}"
        )
        if invitation:
            ics = gf.google_ics(f"{msg_id}@google.com")
            self.fake.gmail.attachments[(msg_id, "att-cal")] = ics
            self.fake.gmail.attachments[(msg_id, "att-ics")] = ics

    def cursor(self) -> str | None:
        with sqlite3.connect(self.db) as db:
            row = db.execute(
                "SELECT cursor FROM sync_checkpoints WHERE source=?", (SOURCE,)
            ).fetchone()
        return row[0] if row else None

    def start_backfill(self) -> str:
        """As ``hermes olo backfill``: a bootstrap-mode cursor resuming at today's history id."""
        resume = self.cursor()
        cursor = json.dumps(
            {
                "phase": "backfill",
                "mode": "bootstrap",
                "after": 0,
                "page_token": None,
                "resume_history_id": resume,
            }
        )
        with sqlite3.connect(self.db) as db:
            db.execute(
                "UPDATE sync_checkpoints SET cursor=? WHERE source=?", (cursor, SOURCE)
            )
        return resume

    def in_backfill(self) -> bool:
        cursor = self.cursor()
        return cursor is not None and cursor.startswith("{")

    def content_ids(self) -> list[str]:
        with sqlite3.connect(self.db) as db:
            return sorted(
                r[0]
                for r in db.execute(
                    "SELECT external_id FROM signals WHERE source=? AND kind='email.content'",
                    (SOURCE,),
                )
            )

    def backfill_one_batch_per_run(self, *, limit: int, cap: int = 40) -> None:
        """Run until the backfill finishes, one batch per run: a restart between every batch."""
        for _ in range(cap):
            if not self.in_backfill():
                return
            r = self.run(limit=limit, max_batches=1)
            assert r.status in ("succeeded", "partial"), r.error
        pytest.fail("the backfill did not finish")

    def tokens_sent(self) -> list:
        return list(self.fake.gmail.list_page_tokens)

    def every_token_was_issued_by_google(self) -> None:
        issued = self.fake.gmail.issued_list_tokens
        for token in self.tokens_sent():
            assert token is None or token in issued, (
                f"sent a token Google never issued: {token!r}"
            )


@pytest.fixture()
def box(tmp_path):
    with FakeGoogleServer(email=OWNER) as fake:
        b = Mailbox(fake, tmp_path / "olo.db")
        assert b.run().status == "succeeded"  # bootstrap: the history cursor
        yield b


def _expected(*ids: str) -> list[str]:
    return sorted(f"c:{i}" for i in ids)


def test_a_backfill_stopped_mid_page_by_the_byte_budget_resumes_without_an_invented_token(
    box: Mailbox, monkeypatch
) -> None:
    ids = [f"m{i}" for i in range(7)]
    for i in ids:
        box.mail(i)
    resume = box.start_backfill()
    # One message per batch: every batch stops part-way through its three-message page.
    monkeypatch.setattr("olo.adapters.gmail_full._BATCH_BLOB_BUDGET_BYTES", 1)

    box.backfill_one_batch_per_run(limit=3)

    assert box.content_ids() == _expected(*ids)
    # Nothing ingested twice.  (A message's size is known only once fetched, so the one that
    # overflows a batch is fetched again by the next: that is the budget, not a replay.)
    assert sum(r.duplicates for r in box.runs) == 0
    box.every_token_was_issued_by_google()
    assert box.cursor() == resume  # back to incremental sync where the backfill began


def test_a_history_gap_recovery_stopped_mid_page_by_the_signal_limit_finishes(
    box: Mailbox,
) -> None:
    # An invitation gives two signals (email.content and email.calendar), so a batch of three
    # fills up before its page of three messages ends.
    for i in ("g0", "g1", "g2", "g3", "g4"):
        box.mail(i, invitation=i == "g1")
    box.fake.set_min_history_id(
        box.fake.gmail.current_history_id
    )  # the old cursor has expired
    gap = box.run(limit=3)
    assert gap.status == "succeeded" and json.loads(box.cursor())["mode"] == "gap"

    box.backfill_one_batch_per_run(limit=3)

    assert box.content_ids() == _expected("g0", "g1", "g2", "g3", "g4")
    box.every_token_was_issued_by_google()
    with sqlite3.connect(box.db) as db:
        completed = db.execute(
            "SELECT detail FROM audit_events WHERE action='backfill.completed'"
        ).fetchall()
        calendar = db.execute(
            "SELECT COUNT(*) FROM signals WHERE external_id='ics:g1'"
        ).fetchone()[0]
    assert len(completed) == 1 and json.loads(completed[0][0])["mode"] == "gap"
    assert calendar == 1


def test_messages_removed_from_a_page_between_batches_skip_nothing(
    box: Mailbox, monkeypatch
) -> None:
    ids = [f"d{i}" for i in range(6)]
    for i in ids:
        box.mail(i)
    box.start_backfill()
    monkeypatch.setattr("olo.adapters.gmail_full._BATCH_BLOB_BUDGET_BYTES", 1)
    box.run(limit=3, max_batches=2)  # d0 and d1 ingested; the batch stopped before d2
    assert box.content_ids() == _expected("d0", "d1")
    # Between runs, d0 is deleted: the first page now starts at d1.  Counting two ingested
    # messages from the top of the page would pass over d2.
    box.fake.gmail.delete_message("d0")

    box.backfill_one_batch_per_run(limit=3)

    assert box.content_ids() == _expected(*ids)
    box.every_token_was_issued_by_google()


@pytest.mark.parametrize("step", [60, -60], ids=["clock-forward", "clock-back"])
def test_a_page_token_google_refuses_fails_the_run_visibly_and_keeps_the_cursor(
    box: Mailbox, step: int
) -> None:
    for i in ("r0", "r1"):
        box.mail(i)
    box.start_backfill()
    # The host's clock may step back between two runs: the later one then looks the earlier.
    box.clock = lambda: utc_now() + timedelta(seconds=step)
    with sqlite3.connect(box.db) as db:
        cursor = json.loads(box.cursor())
        cursor["page_token"] = (
            "09999999999999999999"  # looks genuine; Google never issued it
        )
        db.execute(
            "UPDATE sync_checkpoints SET cursor=? WHERE source=?",
            (json.dumps(cursor), SOURCE),
        )
    stuck = box.cursor()

    from olo.google.http import GoogleRequestRefused

    with pytest.raises(GoogleRequestRefused, match="400: Invalid pageToken"):
        box.run(limit=3)  # the cron job fails

    with sqlite3.connect(box.db) as db:
        status, error = db.execute(
            "SELECT status, error FROM ingest_runs WHERE source=? ORDER BY rowid DESC"
            " LIMIT 1",
            (SOURCE,),
        ).fetchone()
    assert status == "failed" and "Invalid pageToken" in error
    assert box.cursor() == stuck
    assert box.tokens_sent() == ["09999999999999999999"]  # not retried from page 1
    assert box.content_ids() == []


def test_a_resume_marker_saved_by_the_old_code_is_never_sent_to_google(
    box: Mailbox,
) -> None:
    ids = ("o0", "o1", "o2", "o3")
    for i in ids:
        box.mail(i)
    box.start_backfill()
    box.run(limit=3, max_batches=1)  # o0..o2: the first page
    with sqlite3.connect(
        box.db
    ) as db:  # what the old code saved after one message of page 1
        cursor = json.loads(box.cursor())
        cursor["page_token"] = "skip:1:"
        db.execute(
            "UPDATE sync_checkpoints SET cursor=? WHERE source=?",
            (json.dumps(cursor), SOURCE),
        )

    box.backfill_one_batch_per_run(limit=3)

    assert box.content_ids() == _expected(*ids)  # a page read again is deduplicated
    assert not [t for t in box.tokens_sent() if t and t.startswith("skip:")]
    box.every_token_was_issued_by_google()
