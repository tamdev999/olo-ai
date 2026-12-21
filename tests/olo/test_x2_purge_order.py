"""Whether the owner's purge came after a stored copy is read from the audit log's own order.

Regression for the intermittent failure of ``test_content_the_owner_purged_is_never_fetched_back``
at ``6ee0e57430``.  It asked the source again for ``own0`` and ``m1`` and not ``m2``.  That happens
when the wall clock steps back between storing ``m1`` and storing ``m2``.  The purge then reads as
earlier than copies it deleted.

Every instant here is fixed: the stored copies' (``ingested_at``) and the purges' (``at``).  The
wall clock is never read, and nothing sleeps or is retried.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from olo.store import purge_content
from olo.waits import Found
from olo.waits.missing import content_missing
from olo.waits.retrieval import store
from tests.olo.activation import DAY, use_policy
from tests.olo.promise_doubles import Business, Says
from tests.olo.test_x2_discovery import content
from tests.olo.test_x2_neon_remediation import drop_blobs
from tests.olo.test_x2_participants import ALICE, OWNER, SOURCE
from tests.olo.test_x2_waits import GONE, LIST, QUOTE, Mailbox, move, wait

pytestmark = pytest.mark.not_integration

W = datetime(2026, 12, 21, 12, 0, 0, 500_000, tzinfo=UTC)
PURGED = "purged by the owner"
BODY = "A message."


def us(n: int) -> datetime:
    """*n* microseconds from W: the stamps' own resolution."""
    return W + timedelta(microseconds=n)


def stored(b: Business, msg: str, day: int, moment: datetime, says: str = LIST) -> None:
    """The business sends *msg*, stored by a run whose clock reads *moment*, and decided."""
    b.writer.says[msg] = (Says(says),)
    b.p.run(content(msg, sent=True, to=(ALICE,), day=day, body=BODY), projection=False,
            clock=lambda: moment)
    b.decide(msg, "promise")


def purge(b: Business, moment: datetime) -> None:
    b.ask(lambda c: purge_content(SOURCE, c, clock=lambda: moment))


@pytest.fixture
def b(tmp_path):
    business = Business(tmp_path)
    business.ask(use_policy)
    business.p.run(content("own0", sent=True, to=(OWNER,), thread="own"), projection=False,
                   clock=lambda: W)
    yield business                                  # the mailbox provides content (R3)
    business.recomputed()


def ticks(b: Business, box) -> None:
    for n in range(3):
        move(b, n * DAY, box)


# ── Intentionally purged: never fetched back ─────────────────────────────────

def test_the_observed_failure_a_clock_step_back_before_the_purge(b) -> None:
    """own0 and m1 are stored at W.  The clock steps back 400 µs before m2, then the owner
    purges.  Wall-clock order puts the purge after m2 and before own0 and m1."""
    stored(b, "m1", 2, W)
    stored(b, "m2", 3, us(-400), QUOTE)
    purge(b, us(-200))
    box = Mailbox(GONE)
    ticks(b, box)
    assert box.asked == []
    assert {m: wait(b, m).ended_by for m in ("own0", "m1", "m2")} == dict.fromkeys(
        ("own0", "m1", "m2"), PURGED)


@pytest.mark.parametrize("step", [timedelta(microseconds=1), timedelta(days=1)])
def test_a_purge_stamped_before_the_copies_it_deleted_still_purges_them(b, step) -> None:
    stored(b, "m1", 2, W)
    purge(b, W - step)
    box = Mailbox(GONE)
    ticks(b, box)
    assert box.asked == [] and wait(b, "m1").ended_by == PURGED


def test_the_owners_command_is_ordered_the_same_way(b, monkeypatch) -> None:
    import argparse

    from olo.hermes_plugin import cli
    stored(b, "m1", 2, W)
    monkeypatch.setattr("olo.paths.db_path", lambda: b.p.db)
    monkeypatch.setattr("olo.store.utc_now", lambda: W - timedelta(days=1))
    cli._cmd_purge_content(argparse.Namespace(source=SOURCE, confirm=True))
    box = Mailbox(GONE)
    ticks(b, box)
    assert box.asked == [] and wait(b, "m1").ended_by == PURGED


def test_a_copy_fetched_back_before_the_purge_is_purged_with_the_rest(b) -> None:
    """Retrieval's own run (stamped T0, in 2024) put the copy back; the owner then purged."""
    ct = content("m1", sent=True, to=(ALICE,), day=2, body=BODY)
    stored(b, "m1", 2, W)
    drop_blobs(b, "m1")
    move(b, 0, Mailbox(Found((ct,))))
    assert not b.ask(content_missing, SOURCE, "m1")
    purge(b, us(-1))
    box = Mailbox(Found((ct,)))
    for n in range(1, 4):
        move(b, n * DAY, box)
    assert box.asked == [] and wait(b, "m1").ended_by == PURGED
    assert b.ask(content_missing, SOURCE, "m1")


def test_a_purge_recorded_while_the_source_is_asked_is_not_undone_by_its_answer(b) -> None:
    """m1's copy was lost by accident and its source is asked; the owner purges before it
    answers.  What it returns is not kept, and the wait ends as the owner's doing."""
    ct = content("m1", sent=True, to=(ALICE,), day=2, body=BODY)
    stored(b, "m1", 2, W)
    drop_blobs(b, "m1")

    class Purging(Mailbox):
        def content(self, message_id: str):
            if not self.asked:
                purge(b, us(1))
            return super().content(message_id)
    box = Purging(Found((ct,)))
    ticks(b, box)
    assert box.asked == ["m1"] and b.ask(content_missing, SOURCE, "m1")
    assert wait(b, "m1").ended_by == PURGED


# ── Accidentally missing: asked for again and recovered ──────────────────────

def test_a_copy_stored_after_the_purge_with_an_earlier_stamp_is_recoverable(b) -> None:
    """The purge is recorded at W; the clock steps back and m1 is stored at W - 1 µs.  Its copy is
    then lost with no purge after it."""
    ct = content("m1", sent=True, to=(ALICE,), day=2, body=BODY)
    purge(b, W)
    stored(b, "m1", 2, us(-1))
    drop_blobs(b, "m1")
    box = Mailbox(Found((ct,)))
    move(b, 0, box)
    assert box.asked == ["m1"] and not b.ask(content_missing, SOURCE, "m1")
    assert wait(b, "m1").ended_by == ""


def test_a_purge_that_commits_while_a_run_is_storing_does_not_count_for_its_copy(b) -> None:
    """With a clock that only moves forward: the run reads its clock (W) and the owner's purge
    (W + 1 µs) commits before the run's transaction begins.  The copy is stored after the purge,
    so a later loss is an accident."""
    ct = content("m1", sent=True, to=(ALICE,), day=2, body=BODY)
    calls = []

    def clock() -> datetime:                      # acquire_run, then ingest_batch's first read
        calls.append(len(calls))
        if len(calls) == 2:
            purge(b, us(1))
        return W
    b.ask(lambda c: store(c, SOURCE, (ct,), clock))
    assert not b.ask(content_missing, SOURCE, "m1")              # stored after the purge
    assert b.sql("SELECT COUNT(*) FROM audit_events WHERE action='content.purged'") == [(1,)]
    drop_blobs(b, "m1")
    box = Mailbox(Found((ct,)))
    move(b, 0, box)
    assert box.asked == ["m1"] and not b.ask(content_missing, SOURCE, "m1")


def test_a_copy_lost_with_no_purge_at_all_is_recoverable(b) -> None:
    ct = content("m1", sent=True, to=(ALICE,), day=2, body=BODY)
    stored(b, "m1", 2, W)
    drop_blobs(b, "m1")
    box = Mailbox(Found((ct,)))
    move(b, 0, box)
    assert box.asked == ["m1"] and not b.ask(content_missing, SOURCE, "m1")
