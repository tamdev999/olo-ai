"""Fable's A23 (a purge is a standing fact about a message) and A24 (content returned across a
purge is never committed): verification cases 122–130.

Synchronisation, backfill and the replay of invitations go through the real Gmail adapter and the
worker, against a mailbox double; retries go through ``olo.waits.tend``.  Every test runs with a
clock that moves forward and with one that steps back a second at every use (case 129).

"No committed state" is read, not inferred: ``Reader`` is a second connection that looks before
every statement the storing connection runs, and so at every state it ever commits.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from olo.adapters.gmail import GmailAdapter
from olo.adapters.gmail_calendar import replay
from olo.canonical import direction
from olo.discovery import gather
from olo.memory.business_commitments import due_commitments, unsettled_counterparties
from olo.message_state import state_of
from olo.participants import participants_of
from olo.promises import settle_by_rule
from olo.runner import run_source
from olo.signal_content import load_prepared_signal
from olo.store import acquire_run, connect, finish_run, get_checkpoint, ingest_batch, purge_content
from olo.waits import Absent, Found, tend
from olo.waits.health import escalated
from olo.waits.missing import content_missing
from olo.waits.retrieval import store
from tests.olo.activation import DAY, MINUTE, use_policy
from tests.olo.promise_doubles import Business, Decider, Says, dumped
from tests.olo.test_x2_canonical import A_ID, B_ID, _b64, lose_blob, raw
from tests.olo.test_x2_discovery import at, content, email
from tests.olo.test_x2_neon_remediation import drop_blobs
from tests.olo.test_x2_participants import ALICE, BOB, OWNER, SOURCE
from tests.olo.test_x2_waits import GONE, Mailbox, gaps, wait, when

pytestmark = pytest.mark.not_integration

W = datetime(2026, 12, 21, 12, tzinfo=UTC)
PURGED = "purged by the owner"
LIST = "Send the price list."
#: Words only the purged message holds.
SECRET = "The vault combination is seventeen."
ICS = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//t//EN\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\n"
       "UID:meeting-1@google.com\r\nDTSTAMP:20240301T000000Z\r\nDTSTART:20240310T100000Z\r\n"
       "SUMMARY:Handover\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


class Steps:
    """A wall clock read once for each run or purge, moving *step* each time."""

    def __init__(self, step: timedelta) -> None:
        self.step, self.now = step, W

    def __call__(self):
        self.now += self.step
        moment = self.now
        return lambda: moment


@pytest.fixture(params=[1, -1], ids=["clock-forward", "clock-back"])
def b(tmp_path, request):
    business = Business(tmp_path)
    business.ask(use_policy)
    business.clock = Steps(timedelta(seconds=request.param))
    receive(business, content("own0", sent=True, to=(OWNER,), thread="own"))
    yield business                                  # the mailbox provides content (R3)
    business.recomputed()


def receive(b: Business, *signals) -> None:
    b.p.run(*signals, projection=False, clock=b.clock())


def purge(b: Business) -> None:
    b.ask(lambda c: purge_content(SOURCE, c, clock=b.clock()))


def tick(b: Business, seconds: float, box) -> None:
    b.ask(lambda c: tend(c, when(seconds), {SOURCE: box}, clock=b.clock()))


def blobs(b: Business, msg: str) -> int:
    """How many of the message's content copies are stored: its own, and its calendar parts."""
    def count(c) -> int:
        shas = [ref["sha256"] for (payload,) in c.execute(
            "SELECT payload FROM signals WHERE source=? AND external_id IN (?,?)",
            (SOURCE, f"c:{msg}", f"ics:{msg}")) for ref in json.loads(payload)["content_refs"]]
        return sum(c.execute("SELECT COUNT(*) FROM content_blobs WHERE source=? AND sha256=?",
                             (SOURCE, sha)).fetchone()[0] for sha in shas)
    return b.ask(count)


# ── A mailbox, through the real adapter ──────────────────────────────────────

class Gmail:
    """What the adapter asks of Google, over the messages given (``format=full`` replies)."""

    class _creds:
        @staticmethod
        def has_gmail_readonly_scope() -> bool:
            return True

    def __init__(self, *messages: dict, metadata: dict | None = None, history=None) -> None:
        self.messages = {m["id"]: m for m in messages}
        self.metadata = metadata or {}               # id → a reply for format=metadata alone
        self.history = history
        self.during = None                           # run once, while a message is being asked for

    def get_json(self, base: str, path: str, params: list) -> dict:
        if path.endswith("/profile"):
            return {"historyId": "200"}
        assert path.endswith("/history")
        added = [{"message": {"id": i, "threadId": "t1"}} for i in self.messages]
        return {"historyId": "200", "history": self.history or [
            {"id": "150", "messagesAdded": added}]}

    def list_messages(self, params: list) -> dict:
        return {"messages": [{"id": i} for i in self.messages]}

    def get_message_or_none(self, msg_id: str, headers) -> dict:
        return self.metadata.get(msg_id, self.messages[msg_id])

    def get_message_full(self, msg_id: str) -> dict:
        if self.during:
            hook, self.during = self.during, None
            hook()
        return self.messages[msg_id]

    def get_attachment(self, msg_id: str, attachment_id: str) -> dict:
        return {"data": _b64(ICS)}


def invitation(msg: str, **kw) -> dict:
    """A message with a calendar part Gmail returns only as an attachment."""
    r = raw(msg, **kw)
    r["payload"]["parts"].append({
        "partId": "1", "mimeType": "text/calendar", "filename": "invite.ics",
        "body": {"attachmentId": "a1", "size": len(ICS)}})
    return r


def _collect(b: Business, client: Gmail, cursor: str) -> None:
    b.ask(lambda c: c.execute("UPDATE sync_checkpoints SET cursor=? WHERE source=?",
                              (cursor, SOURCE)))
    out = run_source(GmailAdapter({"account": "biz"}, client=client), db_path=b.p.db,
                     clock=b.clock())
    assert out.status == "succeeded" and not out.degraded, out


def sync(b: Business, client: Gmail) -> None:
    _collect(b, client, "100")


def backfill(b: Business, client: Gmail) -> None:
    _collect(b, client, json.dumps({"phase": "backfill", "mode": "gap", "after": 0,
                                    "page_token": None, "resume_history_id": "200"}))


# ── A23: no path restores it, and its metadata still syncs ───────────────────

def test_122_a_normal_sync_stores_no_content_and_updates_the_metadata(b) -> None:
    full = invitation("m1", sent=True, to=(ALICE,), day=2, body=SECRET)
    backfill(b, Gmail(full))                                  # its content alone, no metadata
    assert blobs(b, "m1") == 2
    purge(b)
    seen = raw("m1", sent=True, to=(ALICE,), cc=(BOB,), day=2, body=SECRET)
    sync(b, Gmail(full, metadata={"m1": seen}))
    assert blobs(b, "m1") == 0 and b.ask(content_missing, SOURCE, "m1")
    # its metadata record, addresses and participants are new since the purge
    assert b.sql("SELECT kind FROM signals WHERE external_id='m1'") == [("email.sent",)]
    assert set(b.ask(participants_of, SOURCE, "c:m1")) == {A_ID, B_ID}
    trashed = {"message": {"id": "m1", "threadId": "t1", "labelIds": ["TRASH"]},
               "labelIds": ["TRASH"]}
    sync(b, Gmail(full, history=[{"id": "160", "labelsAdded": [trashed]}]))
    assert b.ask(state_of, SOURCE, "m1") == "trash" and blobs(b, "m1") == 0


def test_123_neither_does_backfill(b) -> None:
    full = invitation("m1", sent=True, to=(ALICE,), day=2, body=SECRET)
    backfill(b, Gmail(full))
    purge(b)
    backfill(b, Gmail(full))
    assert blobs(b, "m1") == 0 and b.ask(content_missing, SOURCE, "m1")


def test_123_nor_a_calendar_part_first_read_after_the_purge(b) -> None:
    """The purge covers the message, not one record of it."""
    receive(b, content("m1", sent=True, to=(ALICE,), day=2, body=SECRET))
    purge(b)
    backfill(b, Gmail(invitation("m1", sent=True, to=(ALICE,), day=2, body=SECRET)))
    assert b.sql("SELECT COUNT(*) FROM signals WHERE external_id='ics:m1'") == [(1,)]
    assert blobs(b, "m1") == 0


def test_123_nor_a_scheduled_retry(b) -> None:
    ct = content("m1", sent=True, to=(ALICE,), day=2, body=SECRET)
    receive(b, ct)
    purge(b)
    box = Mailbox(Found((ct,)))
    for n in range(3):
        tick(b, n * DAY, box)
    b.ask(lambda c: store(c, SOURCE, (ct,), b.clock()))       # what a retry stores through
    assert box.asked == [] and blobs(b, "m1") == 0
    assert wait(b, "m1").ended_by == PURGED and len(gaps(b)) == 1


def test_123_nor_the_replay_of_stored_invitations(b) -> None:
    full = invitation("m1", sent=True, to=(ALICE,), day=2, body=SECRET)
    from olo.adapters.gmail_full import build_email_content_signal
    receive(b, build_email_content_signal(SOURCE, full, "1"))  # stored before parts were read
    client = Gmail(full)
    client.during = lambda: purge(b)
    b.ask(lambda c: replay(c, SOURCE, client, owner="test", clock=b.clock(), max_messages=5))
    assert blobs(b, "m1") == 0


def test_123_nor_a_calendar_event_seen_again_but_its_new_revision_is_stored(b) -> None:
    """The rule is every canonical signal's: a revision stored before the purge stays purged."""
    from olo.adapters.gcal_full import build_event_blob, event_content_ref
    from olo.signals import NormalizedSignal

    def revision(n: int) -> NormalizedSignal:
        blob = build_event_blob({"id": "ev1", "summary": SECRET, "updated": f"r{n}"}, "primary")
        return NormalizedSignal(
            source="gcal_biz", external_id=f"ev1:r{n}", kind="calendar.event.changed",
            occurred_at=W, subject=None, payload={"content_refs": [event_content_ref(blob)]},
            blobs=(blob,))

    def collect(c, *signals) -> int:
        moment = b.clock()
        run = acquire_run("gcal_biz", "test", c, clock=moment)
        ingest_batch("gcal_biz", run, signals, None, None, c, moment)
        finish_run("gcal_biz", run, "succeeded", c, clock=moment)
        return c.execute("SELECT COUNT(*) FROM content_blobs WHERE source='gcal_biz'").fetchone()[0]
    assert b.ask(collect, revision(1)) == 1
    b.ask(lambda c: purge_content("gcal_biz", c, clock=b.clock()))
    assert b.ask(collect, revision(1)) == 0
    assert b.ask(collect, revision(1), revision(2)) == 1


def test_124_one_sources_purge_leaves_another_sources_messages_alone(b) -> None:
    ct = content("m1", sent=True, to=(ALICE,), day=2, body="A message.")
    receive(b, ct)
    b.ask(lambda c: purge_content("gcal_biz", c, clock=b.clock()))
    drop_blobs(b, "m1")
    receive(b, ct)
    assert blobs(b, "m1") == 1


# ── A23: genuine new content is stored, and an accident recovered ────────────

def test_124_a_message_first_seen_after_the_purge_is_stored_and_recoverable(b) -> None:
    receive(b, content("m1", sent=True, to=(ALICE,), day=2, body=SECRET))
    purge(b)
    ct = content("m2", sent=True, to=(ALICE,), day=3, body="A message.")
    sync(b, Gmail(raw("m2", sent=True, to=(ALICE,), day=3, body="A message.")))
    assert blobs(b, "m2") == 1
    drop_blobs(b, "m2")
    box = Mailbox(Found((ct,)))
    tick(b, 0, box)
    assert box.asked == ["m2"] and blobs(b, "m2") == 1
    assert not b.ask(content_missing, SOURCE, "m2") and blobs(b, "m1") == 0


def test_124_a_later_purge_covers_it_too(b) -> None:
    purge(b)
    full = raw("m2", sent=True, to=(ALICE,), day=3)
    sync(b, Gmail(full))
    purge(b)
    sync(b, Gmail(full))
    assert blobs(b, "m2") == 0


@pytest.mark.parametrize("path", ["sync", "backfill", "retry"])
def test_125_content_never_held_is_outside_the_purge(b, path) -> None:
    md, ct = email("m1", sent=True, to=(ALICE,), day=2, body="A message.")
    receive(b, md)
    purge(b)
    full = raw("m1", sent=True, to=(ALICE,), day=2, body="A message.")
    if path == "retry":
        tick(b, 0, Mailbox(Found((ct,))))
    else:
        {"sync": sync, "backfill": backfill}[path](b, Gmail(full))
    assert blobs(b, "m1") == 1 and not b.ask(content_missing, SOURCE, "m1")


def test_125_even_when_the_purge_is_recorded_while_it_is_first_fetched(b) -> None:
    client = Gmail(raw("m1", sent=True, to=(ALICE,), day=2))
    client.during = lambda: purge(b)
    sync(b, client)
    assert blobs(b, "m1") == 1


def test_125_two_messages_with_one_calendar_are_told_apart(b) -> None:
    """Copies are kept by the hash of their bytes: the purge is of a message, not of a hash."""
    backfill(b, Gmail(invitation("m1", sent=True, to=(ALICE,), day=2, body=SECRET)))
    purge(b)
    backfill(b, Gmail(invitation("m2", sent=True, to=(ALICE,), day=3, body="A message.")))
    assert blobs(b, "m2") == 2
    prepared = b.ask(lambda c: load_prepared_signal(c, SOURCE, "c:m1"))
    assert (prepared.full_text, prepared.ical_uids) == ("", ())


# ── A24: content returned across a purge is never committed ──────────────────

class Reader:
    """Every state the storing connection commits, as a second connection reads it: whether the
    message's copy is there, and what a memory document and a model request would be made of."""

    def __init__(self, b: Business, msg: str) -> None:
        self.b, self.msg = b, msg
        self.looks, self.copies, self.derived = 0, 0, []

    def look(self, conn) -> None:
        self.looks += 1
        if not content_missing(conn, SOURCE, self.msg):
            self.copies += 1
        text = load_prepared_signal(conn, SOURCE, f"c:{self.msg}").full_text
        asked = dumped(gather(conn, SOURCE, self.msg, at(1)).shared)
        self.derived += [t for t in (text, asked) if SECRET in t]

    def watch(self, fn):
        conn = connect(self.b.p.db)
        try:
            def go(c):
                c.set_trace_callback(lambda _: self.look(conn))
                try:
                    return fn(c)
                finally:
                    c.set_trace_callback(None)
                    self.look(conn)
            return self.b.ask(go)
        finally:
            conn.close()


class Purging(Mailbox):
    """The owner purges while the source is being asked."""

    def __init__(self, b: Business, *answers) -> None:
        super().__init__(*answers)
        self.b = b

    def content(self, message_id: str):
        if not self.asked:
            purge(self.b)
        return super().content(message_id)


def lost(b: Business):
    """m1 was read once and its copy lost by accident; no model was asked about it."""
    md, ct = email("m1", sent=True, to=(ALICE,), day=2, body=SECRET)
    receive(b, md, ct)
    drop_blobs(b, "m1")
    return ct


def test_126_no_committed_state_ever_holds_it(b) -> None:
    ct = lost(b)
    box, reader = Purging(b, Found((ct,))), Reader(b, "m1")
    reader.watch(lambda c: tend(c, when(0), {SOURCE: box}, clock=b.clock()))
    assert box.asked == ["m1"] and reader.looks > 50
    assert reader.copies == 0 and reader.derived == []
    assert blobs(b, "m1") == 0


def test_126_the_reader_does_see_a_copy_put_back_with_no_purge(b) -> None:
    """The control: the same reader, and nothing purged."""
    ct = lost(b)
    box, reader = Mailbox(Found((ct,))), Reader(b, "m1")
    reader.watch(lambda c: tend(c, when(0), {SOURCE: box}, clock=b.clock()))
    assert reader.copies > 0 and reader.derived != []


def test_126_nor_by_a_sync_that_fetched_it_before_the_purge(b) -> None:
    lost(b)
    client = Gmail(raw("m1", sent=True, to=(ALICE,), day=2, body=SECRET))
    client.during = lambda: purge(b)
    sync(b, client)
    assert blobs(b, "m1") == 0


def test_127_nothing_is_derived_from_it(b) -> None:
    ct = lost(b)
    tick(b, 0, Purging(b, Found((ct,))))
    judge = Decider("promise")
    b.writer.says["m2"] = (Says(LIST),)
    receive(b, content("m2", sent=True, to=(ALICE,), day=3, body="A message."))
    b.decide("m2", judge=judge)                               # m1 is earlier in its thread
    b.settle()
    b.p.run(clock=b.clock())                                  # projection, both banks
    asked = [dumped(r) for r in (*judge.requests, *b.writer.extracts, *b.writer.matchings)]
    assert len(asked) >= 2 and not any(SECRET in a for a in asked)
    docs = json.dumps(b.p.hindsight.docs(b.p.bank), default=str)
    assert docs != "{}" and SECRET not in docs
    assert not any(SECRET in line for line in b.ask(lambda c: list(c.iterdump())))


@pytest.mark.parametrize("answer", ["found", "absent", "failed"])
def test_128_the_wait_ends_as_purged_and_the_gap_stands(b, answer) -> None:
    """Whatever the source answered: neither an absence nor an outage is counted."""
    ct = lost(b)
    tick(b, 0, Mailbox(GONE))                                 # one definite absence, before it
    box = Purging(b, {"found": Found((ct,)), "absent": Absent("not found"),
                      "failed": TimeoutError("google")}[answer])
    tick(b, MINUTE, box)
    w = wait(b, "m1")
    assert box.asked == ["m1"] and (w.state, w.ended_by) == ("unresolved", PURGED)
    assert [e.event for e in w.events] == ["absent", "unresolved"]
    assert len(gaps(b)) == 1 and b.ask(escalated) == []
    tick(b, 7 * DAY, box)
    assert box.asked == ["m1"] and wait(b, "m1") == w


# ── A24: ties favour the purge ───────────────────────────────────────────────

def test_a_copy_whose_storing_the_log_does_not_name_is_purged_by_any_purge(b) -> None:
    ct = content("m1", sent=True, to=(ALICE,), day=2, body=SECRET)
    receive(b, ct)
    b.ask(lambda c: c.execute("UPDATE signals SET ingested_at='2020-01-01T00:00:00.000000Z'"
                              " WHERE external_id='c:m1'"))
    drop_blobs(b, "m1")
    box = Mailbox(Found((ct,)))
    tick(b, 0, box)
    assert box.asked == ["m1"] and blobs(b, "m1") == 1        # with no purge, it was an accident
    purge(b)
    receive(b, ct)
    tick(b, DAY, box)
    assert box.asked == ["m1"] and blobs(b, "m1") == 0


def test_a_purge_between_two_batches_the_log_cannot_tell_apart_wins(b) -> None:
    """One run, two batches at one instant, the purge between them: m2's copy may have been
    stored before it."""
    m1, m2 = (content(m, sent=True, to=(ALICE,), day=d, body=SECRET)
              for m, d in (("m1", 2), ("m2", 3)))
    moment = b.clock()

    def go(c) -> None:
        run = acquire_run(SOURCE, "test", c, clock=moment)
        for signal in (m1, m2):
            ingest_batch(SOURCE, run, (signal,), None, get_checkpoint(SOURCE, c), c, moment)
            if signal is m1:
                purge(b)
        finish_run(SOURCE, run, "succeeded", c, clock=moment)
    b.ask(go)
    drop_blobs(b, "m2")
    receive(b, m2)
    assert blobs(b, "m2") == 0


def test_a_damaged_copy_an_earlier_build_put_back_is_not_repaired(b) -> None:
    """The purge is standing: a retry neither asks for the message nor mends its bytes."""
    ct = content("m1", sent=True, to=(ALICE,), day=2, body=SECRET)
    receive(b, ct)
    [blob] = ct.blobs
    purge(b)
    b.ask(lambda c: c.execute(
        "INSERT INTO content_blobs (source, sha256, media_type, size, encoding, data, created_at,"
        " run_id) SELECT ?, ?, ?, ?, 'identity', ?, ingested_at, run_id FROM signals WHERE"
        " external_id='c:m1'", (SOURCE, blob.sha256, blob.media_type, len(blob.data), blob.data)))
    lose_blob(b.p, "m1")
    box = Mailbox(Found((ct,)))
    tick(b, 0, box)
    b.ask(lambda c: store(c, SOURCE, (ct,), b.clock()))
    assert box.asked == [] and wait(b, "m1").ended_by == PURGED
    assert b.ask(content_missing, SOURCE, "m1")


# ── C20 still holds for a purged message ─────────────────────────────────────

def test_130_a_disagreeing_record_still_withholds_and_invalidates(b) -> None:
    b.writer.says["m1"] = (Says(LIST, due="2024-03-25"),)
    receive(b, content("m1", sent=True, to=(ALICE,), day=2, body=SECRET))
    b.decide("m1")
    b.settle()
    later = "2024-04-01T00:00:00+00:00"
    assert b.states(A_ID) == [(LIST, "open")] and len(b.ask(due_commitments, later)) == 1
    purge(b)
    assert b.states(A_ID) == [(LIST, "open")] and len(b.ask(due_commitments, later)) == 1
    # the mailbox now says it was received: metadata and content in one batch, as the sync sends
    sync(b, Gmail(raw("m1", sent=False, to=(ALICE,), day=2, body=SECRET)))
    assert b.ask(direction, SOURCE, "m1") == ("received", True) and blobs(b, "m1") == 0
    assert b.ask(unsettled_counterparties) == {A_ID} and b.ask(due_commitments, later) == []
    b.ask(lambda c: settle_by_rule(c, b.now()))
    assert b.states(A_ID) == [(LIST, "retracted")]
    assert b.ask(unsettled_counterparties) == frozenset()
