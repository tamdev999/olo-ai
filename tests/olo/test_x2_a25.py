"""Fable's A25 (no purged content survives an upgrade) and the exact test for calendar revisions:
verification cases 131–139.

A legacy database is made as an earlier build made one: with A23's check taken out, the worker's
own synchronisation stores a purged message again, and the record that a reconciliation ever ran
is absent.  ``olo.store.migrate`` is the first thing every process that writes the database does,
so calling it is the first start of the new build.
"""
from __future__ import annotations

import json
import sqlite3
import sys

import pytest

from olo import purges
from olo.adapters.gcal import _event_to_signal
from olo.blobs import get_blob_raw
from olo.health import backlog
from olo.memory.timeline import read_handle
from olo.signal_content import load_prepared_signal
from olo.store import acquire_run, connect, finish_run, ingest_batch, migrate, purge_content
from olo.waits.health import escalated
from olo.waits.missing import content_missing
from olo.waits.records import waits
from tests.olo.activation import DAY
from tests.olo.test_x2_a23_a24 import (
    ICS,
    PURGED,
    SECRET,
    W,
    Gmail,
    backfill,
    blobs,
    invitation,
    purge,
    receive,
    sync,
    tick,
)
from tests.olo.test_x2_a23_a24 import b as business
from tests.olo.test_x2_canonical import raw
from tests.olo.test_x2_discovery import content, email
from tests.olo.test_x2_neon_remediation import drop_blobs
from tests.olo.test_x2_participants import ALICE, SOURCE
from tests.olo.test_x2_waits import GONE, Mailbox, gaps, wait

pytestmark = pytest.mark.not_integration

b = business
CAL = "gcal_biz"
R1, R2, R3 = (f"2026-12-0{n}T09:00:00.000Z" for n in (1, 2, 3))


# ── An earlier build, and the first start of this one ────────────────────────

@pytest.fixture
def earlier(b, monkeypatch):
    """``earlier(fn)`` runs *fn* as a build from before A23 would, then leaves the database as that
    build does: with no record of a reconciliation."""
    def run(fn) -> None:
        with monkeypatch.context() as m:
            m.setattr("olo.purges.covered", lambda *a, **k: {})
            m.setattr("olo.purges.reconcile", lambda *a, **k: 0)
            fn()
        b.ask(lambda c: c.execute("DROP TABLE IF EXISTS purge_reconciliation"))
    return run


def upgrade(b) -> None:
    b.ask(migrate)


def removals(b) -> list[dict]:
    return [json.loads(d) for (d,) in b.sql(
        "SELECT detail FROM audit_events WHERE action='content.removed' ORDER BY id")]


def last_purge(b) -> int:
    return b.sql("SELECT MAX(id) FROM audit_events WHERE action='content.purged'")[0][0]


@pytest.fixture
def legacy(b, earlier):
    """Case 131's database: m1 stored, purged, and stored again by an earlier build's sync."""
    full = raw("m1", sent=True, to=(ALICE,), day=2, body=SECRET)
    sync(b, Gmail(full))
    purge(b)
    earlier(lambda: sync(b, Gmail(full)))
    assert blobs(b, "m1") == 1
    return b


# ── The message ──────────────────────────────────────────────────────────────

def test_131_the_first_start_leaves_no_committed_state_with_it(legacy) -> None:
    upgrade(legacy)
    assert blobs(legacy, "m1") == 0 and legacy.ask(content_missing, SOURCE, "m1")
    assert legacy.sql("SELECT kind FROM signals WHERE external_id IN ('m1','c:m1') ORDER BY 1") \
        == [("email.content",), ("email.sent",)]              # its records are kept


def test_131_a_worker_run_reconciles_before_it_does_anything_else(legacy) -> None:
    """The adapter is asked for nothing until the copy is gone."""
    seen = []
    client = Gmail(raw("m2", sent=True, to=(ALICE,), day=3))
    client.during = lambda: seen.append(blobs(legacy, "m1"))
    sync(legacy, client)
    assert seen == [0] and blobs(legacy, "m2") == 1


def test_132_a_reader_that_starts_after_the_upgrade_never_sees_it(legacy) -> None:
    upgrade(legacy)
    reader = connect(legacy.p.db)
    try:
        assert content_missing(reader, SOURCE, "m1")
        assert load_prepared_signal(reader, SOURCE, "c:m1").full_text == ""
    finally:
        reader.close()


def test_132_nor_does_a_reader_that_cannot_upgrade_the_database_itself(legacy) -> None:
    """The executor and the preparation agent open it read-only, and may start first."""
    [(sha,)] = legacy.sql("SELECT b.sha256 FROM content_blobs b JOIN signals s ON"
                          " json_extract(s.payload,'$.content_refs[0].sha256')=b.sha256"
                          " WHERE s.external_id='c:m1'")
    reader = sqlite3.connect(legacy.p.db.as_uri() + "?mode=ro", uri=True)
    try:
        assert get_blob_raw(SOURCE, sha, reader) is None
        upgrade(legacy)
        assert get_blob_raw(SOURCE, sha, reader) is None
    finally:
        reader.close()


def test_132_a_database_never_purged_is_read_before_its_upgrade(b, earlier) -> None:
    receive(b, content("m1", sent=True, to=(ALICE,), day=2))
    earlier(lambda: None)
    assert not b.ask(content_missing, SOURCE, "m1")


def test_133_the_removal_is_audited_against_its_purge_and_counted(legacy) -> None:
    first = last_purge(legacy)
    upgrade(legacy)
    [entry] = removals(legacy)
    assert entry == {"source": SOURCE, "purge": first, "copies": 1,
                     "message": wait_ref(legacy, "m1")}
    assert legacy.ask(backlog)["purged_copies_removed"] == 1


def wait_ref(b, msg: str) -> str:
    """The reference health lists the message's gap by."""
    [g] = [g for g in gaps(b) if g.missing.canonical == msg]
    assert msg not in g.ref
    return g.ref


def test_134_a_second_run_removes_nothing_and_writes_nothing(legacy) -> None:
    upgrade(legacy)
    before = legacy.ask(lambda c: list(c.iterdump()))
    upgrade(legacy)
    legacy.ask(purges.reconcile)
    assert legacy.ask(lambda c: list(c.iterdump())) == before


def test_135_content_first_stored_after_the_purge_is_untouched(b, earlier) -> None:
    receive(b, email("m3", sent=True, to=(ALICE,), day=1)[0])   # known by its metadata alone
    receive(b, content("m1", sent=True, to=(ALICE,), day=2, body=SECRET))
    purge(b)
    earlier(lambda: sync(b, Gmail(*(raw(m, sent=True, to=(ALICE,), day=d)
                                    for m, d in (("m2", 3), ("m3", 1))))))
    upgrade(b)
    assert (blobs(b, "m2"), blobs(b, "m3")) == (1, 1) and removals(b) == []


def test_135_nor_are_bytes_a_later_message_also_has(b, earlier) -> None:
    """m2's invitation is new content, though its bytes are those of m1's purged one."""
    old = invitation("m1", sent=True, to=(ALICE,), day=2, body=SECRET)
    backfill(b, Gmail(old))
    purge(b)
    new = invitation("m2", sent=True, to=(ALICE,), day=3)
    earlier(lambda: backfill(b, Gmail(old, new)))
    upgrade(b)
    assert blobs(b, "m2") == 2 and b.ask(content_missing, SOURCE, "m1")
    assert b.ask(lambda c: load_prepared_signal(c, SOURCE, "c:m1")).full_text == ""
    assert [e["copies"] for e in removals(b)] == [1]


def test_135_nor_bytes_a_message_comes_to_share_while_the_copies_are_removed(
        b, earlier, monkeypatch) -> None:
    old = invitation("m1", sent=True, to=(ALICE,), day=2, body=SECRET)
    backfill(b, Gmail(old))
    purge(b)
    earlier(lambda: backfill(b, Gmail(old)))
    space = purges.reconcile.__globals__
    real, once = space["_remove"], []

    def arrives(*args):
        if not once:
            once.append(1)
            with monkeypatch.context() as m:
                m.setattr("olo.purges.reconcile", lambda *a, **k: 0)
                backfill(b, Gmail(invitation("m2", sent=True, to=(ALICE,), day=3)))
        return real(*args)
    monkeypatch.setitem(space, "_remove", arrives)
    upgrade(b)
    assert blobs(b, "m2") == 2 and [e["copies"] for e in removals(b)] == [1]


# ── Interruption, and a reader throughout ────────────────────────────────────

def restored(b, earlier, *names: str) -> None:
    fulls = [raw(m, sent=True, to=(ALICE,), day=d, body=SECRET)
             for d, m in enumerate(names, start=2)]
    sync(b, Gmail(*fulls))
    purge(b)
    earlier(lambda: sync(b, Gmail(*fulls)))


@pytest.mark.parametrize("nth", [1, 2, 3])
def test_an_interrupted_reconciliation_shows_nothing_and_the_next_start_finishes_it(
        b, earlier, monkeypatch, nth) -> None:
    restored(b, earlier, "m1", "m2", "m3")
    tend = sys.modules["olo.waits.tend"]                       # olo.waits.tend is its function
    end_purged, calls = tend.end_purged, []

    def stops(*args):
        calls.append(args)
        if len(calls) == nth:
            raise RuntimeError("power cut")                     # inside the nth removal
        end_purged(*args)
    monkeypatch.setattr(tend, "end_purged", stops)
    with pytest.raises(RuntimeError):
        upgrade(b)
    monkeypatch.undo()
    # the removals before it are whole; the interrupted one left nothing half done
    assert sum(blobs(b, m) for m in ("m1", "m2", "m3")) == 4 - nth
    assert len(removals(b)) == nth - 1
    # and until a start finishes, no reader is given what is still there
    assert all(b.ask(content_missing, SOURCE, m) for m in ("m1", "m2", "m3"))
    upgrade(b)
    assert sum(blobs(b, m) for m in ("m1", "m2", "m3")) == 0
    assert [e["copies"] for e in removals(b)] == [1, 1, 1]
    assert len({e["message"] for e in removals(b)}) == 3
    assert b.ask(backlog)["purged_copies_removed"] == 3


def test_a_reader_throughout_the_upgrade_never_sees_any_of_it(b, earlier) -> None:
    restored(b, earlier, "m1", "m2", "m3")
    seen, looks = [], []
    reader = connect(b.p.db)

    def look(_) -> None:
        looks.append(1)
        for m in ("m1", "m2", "m3"):
            text = load_prepared_signal(reader, SOURCE, f"c:{m}").full_text
            seen.extend([m] if SECRET in text or not content_missing(reader, SOURCE, m) else [])

    def go(c) -> None:
        c.set_trace_callback(look)
        migrate(c)
        c.set_trace_callback(None)
        look(None)
    try:
        b.ask(go)
    finally:
        reader.close()
    assert len(looks) > 50 and seen == [] and len(removals(b)) == 3


def test_a_start_leaves_no_transaction_open_on_any_connection(legacy) -> None:
    """Python's default connection opens one by itself at the first write outside one."""
    conn = sqlite3.connect(legacy.p.db)
    conn.row_factory = sqlite3.Row
    try:
        for _ in range(2):
            migrate(conn)
            assert not conn.in_transaction
    finally:
        conn.close()
    assert blobs(legacy, "m1") == 0 and len(removals(legacy)) == 1


def test_two_starts_at_once_remove_each_copy_once(b, earlier, monkeypatch) -> None:
    """A second process finishes the work while the first is between choosing and removing."""
    restored(b, earlier, "m1", "m2")
    space = purges.reconcile.__globals__
    real, once = space["_remove"], []

    def raced(*args, **kw):
        if not once:
            once.append(1)
            upgrade(b)
        return real(*args, **kw)
    monkeypatch.setitem(space, "_remove", raced)
    upgrade(b)
    assert [e["copies"] for e in removals(b)] == [1, 1]


def test_it_needs_no_activation_policy_model_or_budget(tmp_path, monkeypatch) -> None:
    """A business that approved nothing, with every model call and approval lookup forbidden."""
    from tests.olo.promise_doubles import Business
    plain = Business(tmp_path)
    plain.ask(lambda c: c.execute("DROP TABLE source_activations"))
    ct = content("m1", sent=True, to=(ALICE,), day=2, body=SECRET)
    plain.receive(ct)
    plain.ask(lambda c: purge_content(SOURCE, c))
    with monkeypatch.context() as m:
        m.setattr("olo.purges.covered", lambda *a, **k: {})
        plain.receive(ct)

    def forbidden(*a, **k):
        raise AssertionError("the reconciliation asked for a model or a budget")
    monkeypatch.setattr("olo.models.transport.post_json", forbidden)
    monkeypatch.setattr("olo.models.usage.utc_now", forbidden)
    assert blobs(plain, "m1") == 1
    upgrade(plain)
    assert blobs(plain, "m1") == 0 and wait(plain, "m1").ended_by == PURGED


# ── The wait and the gap ─────────────────────────────────────────────────────

def test_139_the_wait_is_recorded_as_purged_and_the_gap_stands(b, earlier) -> None:
    full = raw("m1", sent=True, to=(ALICE,), day=2, body=SECRET)
    receive(b, *email("m1", sent=True, to=(ALICE,), day=2, body=SECRET))
    drop_blobs(b, "m1")
    tick(b, 0, Mailbox(GONE))                                 # one definite absence, before it
    purge(b)
    earlier(lambda: sync(b, Gmail(full)))
    upgrade(b)
    w = wait(b, "m1")
    assert (w.state, w.ended_by, len(w.absences)) == ("unresolved", PURGED, 1)
    assert len(gaps(b)) == 1 and b.ask(escalated) == []
    box = Mailbox(GONE)
    tick(b, 7 * DAY, box)
    assert box.asked == [] and wait(b, "m1") == w and len(b.ask(waits, SOURCE, "m1")) == 1


def test_139_one_never_waited_for_gets_its_wait_with_the_removal(legacy) -> None:
    assert legacy.ask(waits, SOURCE, "m1") == []
    upgrade(legacy)
    [w] = legacy.ask(waits, SOURCE, "m1")
    assert (w.state, w.ended_by, w.absences) == ("unresolved", PURGED, ())
    assert len(gaps(legacy)) == 1


# ── Calendar revisions ───────────────────────────────────────────────────────

def event(updated: str | None, summary: str = SECRET, *, calendar: str = "own@biz.example",
          event_id: str = "ev1", sequence: int = 0, fetched=W, **kw):
    """One revision of an event as the adapter builds it.  Without *updated* it has no marker."""
    raw_event = {"id": event_id, "status": "confirmed", "summary": summary, "location": "The attic",
                 "description": "Bring the keys.", "iCalUID": f"{event_id}@google.com",
                 "sequence": sequence, "start": {"dateTime": "2026-12-30T10:00:00Z"},
                 "end": {"dateTime": "2026-12-30T11:00:00Z"},
                 "attendees": [{"email": ALICE, "displayName": "Alice Able"}], **kw}
    if updated is not None:
        raw_event["updated"] = updated
    return _event_to_signal(raw_event, CAL, fetched, calendar)


def collect(b, *signals) -> None:
    def go(c) -> None:
        moment = b.clock()
        run = acquire_run(CAL, "test", c, clock=moment)
        ingest_batch(CAL, run, signals, None, None, c, moment)
        finish_run(CAL, run, "succeeded", c, clock=moment)
    b.ask(go)


def held(b) -> set[str]:
    """The event records whose document is stored."""
    return {r[0] for r in b.sql(
        "SELECT s.external_id FROM signals s JOIN content_blobs b ON b.source=s.source AND"
        " b.sha256=json_extract(s.payload,'$.content_refs[0].sha256') WHERE s.source=?", (CAL,))}


def purge_calendar(b) -> None:
    b.ask(lambda c: purge_content(CAL, c, clock=b.clock()))


def later(n: int):
    from datetime import timedelta
    return W + timedelta(minutes=n)


def test_136_a_legacy_copy_is_kept_only_when_shown_to_be_a_new_revision(b, earlier) -> None:
    r1, r2 = event(R1), event(R2, "A new title")
    unmarked = event(None, "Whatever it says", fetched=later(1))
    collect(b, r1)
    purge_calendar(b)
    earlier(lambda: collect(b, r1, r2, unmarked))
    assert len(held(b)) == 3
    upgrade(b)
    assert held(b) == {r2.external_id} and [e["copies"] for e in removals(b)] == [1, 1]


def test_136_so_is_one_with_the_purged_content_under_a_new_marker(b, earlier) -> None:
    r1, moved = event(R1), event(R2, sequence=4)
    collect(b, r1)
    purge_calendar(b)
    earlier(lambda: collect(b, moved))
    upgrade(b)
    assert held(b) == set()


def test_137_a_repeat_is_withheld_a_new_revision_stored_and_the_old_one_stays_purged(b) -> None:
    r1, r2 = event(R1), event(R2, "A new title")
    collect(b, r1)
    purge_calendar(b)
    collect(b, r1)
    assert held(b) == set()
    collect(b, r2, r1)
    assert held(b) == {r2.external_id}
    purge_calendar(b)                                         # and a later purge covers that one
    collect(b, r2, event(R3, "Another title"), r1)
    assert held(b) == {event(R3, "Another title").external_id}


@pytest.mark.parametrize("again", [
    event(None, "Anything", fetched=later(1)),                          # no marker at all
    event("last Tuesday", "Anything"),                                  # one that says nothing
    event(R2),                                                          # the same content
    event(R2, sequence=7),
    event(R1, "Anything", calendar="other@biz.example"),                # the purged marker
], ids=["no-marker", "bad-marker", "same-content", "same-content-new-sequence", "other-calendar"])
def test_137_when_it_cannot_be_shown_to_be_new_the_purge_wins(b, again) -> None:
    collect(b, event(R1))
    purge_calendar(b)
    collect(b, again)
    assert held(b) == set()
    read = b.ask(read_handle, f"sig:{CAL}:{again.external_id}")["record"]
    kept = read["payload"]
    # its record is read with who and when, and none of the words (A26: stored as it came)
    assert read["subject"] is None and "summary" not in kept and "location" not in kept
    assert kept["attendees"][0]["email"] == ALICE and kept["ical_uid"] == "ev1@google.com"
    assert kept["start"] == "2026-12-30T10:00:00Z"
    collect(b, again)                                         # stored so once: no conflict
    assert b.sql("SELECT COUNT(*) FROM audit_events WHERE action='signal.conflict'") == [(0,)]


def test_137_an_unmarked_purged_copy_does_not_hold_back_new_revisions(b) -> None:
    """A deletion stub has no marker; what is new is still told by its content."""
    collect(b, event(None, "Before"))
    purge_calendar(b)
    collect(b, event(R1, "After"), event(R2, "Before"))
    assert held(b) == {event(R1, "After").external_id}


def test_137_an_event_first_seen_after_the_purge_is_stored_marker_or_not(b) -> None:
    collect(b, event(R1))
    purge_calendar(b)
    first = event(None, event_id="ev2")
    collect(b, first)
    assert held(b) == {first.external_id}


# ── The calendar record that is kept ─────────────────────────────────────────

def test_138_the_record_kept_is_read_with_the_meeting_and_no_words(b) -> None:
    """Its bytes held a title, a description and a file name someone chose.  The record itself is
    stored as it came (A26, which replaced this case's first form)."""
    full = invitation("m1", sent=True, to=(ALICE,), day=2, body=SECRET)
    full["payload"]["parts"][-1]["filename"] = "Handover of the vault.ics"
    sync(b, Gmail(full))
    purge(b)
    sync(b, Gmail(full))
    read = b.ask(read_handle, f"sig:{SOURCE}:ics:m1")["record"]
    payload = json.dumps(read)
    assert read["subject"] is None and blobs(b, "m1") == 0
    [part] = read["payload"]["calendar_parts"]
    assert part["uids"] == ["meeting-1@google.com"]
    assert "Handover" in ICS and "Handover" not in payload and "vault" not in payload
    assert (ALICE,) in b.sql("SELECT email FROM signal_addresses WHERE signal_id='c:m1'")
