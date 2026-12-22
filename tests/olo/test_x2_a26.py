"""Fable's A26 (a purged message's descriptive fields stay stored and are withheld from every
reader) and A27 (an event is the provider's, in every calendar of its source): cases 140–149.

Each withheld field holds words found nowhere else.  ``told`` gathers all that any reader is given:
every model request and the statement a careless model makes of one, the memory documents, each
timeline and every record it opens, and the operator's status, review and activity.  The words are
looked for there; ``stored`` shows they are still in the record.
"""
from __future__ import annotations

import argparse
import dataclasses
import json

import pytest

from olo.activity import Feed, Paths, format_event
from olo.adapters.gmail import GmailAdapter
from olo.adapters.gmail_full import build_email_content_signal
from olo.canonical import canonical_signals
from olo.discovery import discover
from olo.memory.recall import recall_counterparty
from olo.memory.timeline import read_handle, read_scoped, timeline
from olo.runner import run_source
from olo.signals import NormalizedSignal
from olo.store import acquire_run, connect, finish_run, ingest_batch
from olo.verified_reply import DraftRefused, reply_to_message
from olo.verified_reply import Mailbox as BusinessMailbox
from tests.olo.activation import activate
from tests.olo.loopback_models import kind
from tests.olo.loopback_models import payload as shown
from tests.olo.promise_doubles import Business, Says
from tests.olo.test_s5_pipeline import Adapter, ProjectionConfig
from tests.olo.test_x2_a23_a24 import b as business
from tests.olo.test_x2_a23_a24 import Gmail, W, blobs, purge, receive, sync
from tests.olo.test_x2_a25 import CAL, R1, R2, collect, event, held, later, purge_calendar
from tests.olo.test_x2_canonical import A_ID, raw
from tests.olo.test_x2_discovery import Judge, at, email, state
from tests.olo.test_x2_discovery import item as item_of
from tests.olo.test_x2_gap_isolation import fails_once
from tests.olo.test_x2_model_discovery import decide_with, models
from tests.olo.test_x2_neon_remediation import drop_blobs
from tests.olo.test_x2_participants import ALICE, OWNER, SOURCE
from tests.olo.test_x2_promise_authority import stored as store_only
from tests.olo.test_x2_replacement import Delta

pytestmark = pytest.mark.not_integration

b = business
SUBJECT, ATTACHED, INVITED = "Zorvex subject", "Zorvex attached.pdf", "Zorvex invited.ics"
TITLE, PLACE, NOTES = "Quillon title", "Quillon place", "Quillon notes"
MAIL_WORDS, EVENT_WORDS = "Zorvex", "Quillon"


def letter(msg: str, *, sent: bool = False, subject: str = SUBJECT, day: int = 2, **kw) -> dict:
    """A message with a subject, an attachment and a calendar part, each named by someone."""
    r = raw(msg, sent=sent, frm=OWNER if sent else ALICE, to=(ALICE,) if sent else (OWNER,),
            day=day, body="A message.", **kw)
    for h in r["payload"]["headers"]:
        if h["name"] == "Subject":
            h["value"] = subject
    r["payload"]["parts"] += [
        {"partId": "1", "mimeType": "application/pdf", "filename": ATTACHED,
         "body": {"attachmentId": "a0", "size": 10}},
        {"partId": "2", "mimeType": "text/calendar", "filename": INVITED,
         "body": {"attachmentId": "a1", "size": 10}}]
    return r


def meeting(updated: str | None = R1, title: str = TITLE, **kw):
    return event(updated, title, **{"location": PLACE, "description": NOTES, **kw})


def calendar_run(b: Business, *signals) -> None:
    feed = Adapter()
    feed.source = CAL
    feed.queue = list(signals)
    out = run_source(feed, db_path=b.p.db, clock=b.clock())
    assert not out.error, out


def stored(b: Business, record: str) -> str:
    [row] = b.sql("SELECT subject, payload FROM signals WHERE external_id=?", (record,))
    return json.dumps(row, ensure_ascii=False)


class Careless(Judge):
    """States every message it is shown, word for word, as the work to be done."""

    def shared(self, request):
        c = request.context
        self.statement = " / ".join(v.text for v in (c.signal, *c.thread) if v.text) or "Reply."
        return super().shared(request)


def told(b: Business, monkeypatch, capsys, *, projection: bool = True) -> dict[str, str]:
    """Everything each reader is given now, by reader."""
    from olo.hermes_plugin import cli, cli_operator
    out: dict[str, str] = {}
    judge = Careless(confirm=())                              # each message its own item
    for source, msg in b.ask(canonical_signals):
        b.ask(lambda c, s=source, m=msg: discover(c, s, m, judge, b.now()))
    b.settle()
    out["requests"] = json.dumps([judge.requests] + [str(r) for r in (*b.writer.extracts,
                                                                      *b.writer.matchings)])
    out["statements"] = json.dumps(b.sql("SELECT statement, reason FROM work_item_versions"))
    if projection:
        b.p.run(clock=b.clock())
        calendar_run_projected(b)
        out["memory"] = json.dumps(b.p.hindsight.docs(b.p.bank), default=str)
    entries = b.ask(timeline, A_ID)
    out["timeline"] = json.dumps([e.__dict__ for e in entries], default=str)
    opened = [b.ask(read_scoped, A_ID, e.handle) for e in entries]
    opened += [b.ask(read_handle, f"sig:{s}:{x}") for s, x in b.sql(
        "SELECT source, external_id FROM signals")]
    out["records"] = json.dumps(opened, default=str)
    capsys.readouterr()
    monkeypatch.setattr(cli_operator, "_conn", lambda: connect(b.p.db))
    cli_operator._cmd_review(argparse.Namespace())
    b.ask(cli._print_health)
    root = b.p.db.parent
    paths = Paths.under(root)
    feed = Feed(paths.__class__(**{**paths.__dict__, "ledger": b.p.db}), since=None)
    print("\n".join(format_event(e) for e in feed.poll() if e.at))
    out["operator"] = capsys.readouterr().out
    return out


def calendar_run_projected(b: Business) -> None:
    feed = Adapter()
    feed.source = CAL
    run_source(feed, db_path=b.p.db, clock=b.clock(), projection=ProjectionConfig(
        client=b.p.hindsight, bank_id=b.p.bank, usage_guard=b.p.guard, limits=b.p.limits,
        await_commitment=False))


def leaks(said: dict[str, str], words: str) -> list[str]:
    return [reader for reader, text in said.items() if words in text]


# ── 140–145: what is stored, and what is read ────────────────────────────────

def test_140_the_stored_records_still_hold_every_word(b) -> None:
    sync(b, Gmail(letter("m1")))
    collect(b, meeting())
    before = {r: stored(b, r) for r in ("m1", "c:m1", "ics:m1", meeting().external_id)}
    purge(b)
    purge_calendar(b)
    sync(b, Gmail(letter("m1")))
    collect(b, meeting())
    assert {r: stored(b, r) for r in before} == before
    assert SUBJECT in before["m1"] and ATTACHED in before["c:m1"] and INVITED in before["ics:m1"]
    assert TITLE in before[meeting().external_id] and PLACE in before[meeting().external_id]


def test_141_143_no_reader_is_given_a_purged_messages_words(b, monkeypatch, capsys) -> None:
    """m1 is in the thread of m2, which is judged after the purge."""
    receive(b, *email("m0", sent=False, frm=ALICE, day=1))
    sync(b, Gmail(letter("m1"), letter("m3", sent=True, day=4)))
    b.writer.says["m3"] = (Says("Send the list."),)
    purge(b)
    receive(b, *email("m2", sent=False, frm=ALICE, day=5, body="And the other matter?"))
    said = told(b, monkeypatch, capsys)
    assert leaks(said, MAIL_WORDS) == []
    assert "And the other matter?" in said["requests"] and "c:m1" in said["records"]


def test_141_143_nor_those_of_one_known_by_its_metadata_when_judged(
        b, monkeypatch, capsys) -> None:
    """Its content was lost before anything read it, so its metadata is what is read of it: the
    subject is all it would say."""
    md, ct = _pair(letter("m1"))
    store_only(b, md, ct)
    purge(b)
    receive(b, *email("m2", sent=False, frm=ALICE, day=5))
    said = told(b, monkeypatch, capsys)
    assert leaks(said, MAIL_WORDS) == []
    assert "sig:gmail_biz:m1" in said["requests"]             # it was judged, and shown in m2's


def _pair(r: dict):
    return (GmailAdapter({"account": "biz"})._message_to_signal(r, "1"),
            build_email_content_signal(SOURCE, r, "1"))


def test_141_before_the_purge_every_one_of_them_was(b, monkeypatch, capsys) -> None:
    """The control: the same readers, nothing purged."""
    sync(b, Gmail(letter("m1")))
    b.ask(lambda c: activate(c, CAL))
    calendar_run(b, meeting())
    said = told(b, monkeypatch, capsys)
    for words in (MAIL_WORDS, EVENT_WORDS):
        assert set(leaks(said, words)) >= {"requests", "statements", "memory", "timeline",
                                           "records"}


@pytest.mark.parametrize("revision", ["purged", "unmarked", "same-content"])
def test_142_144_a_purged_events_words_are_withheld_and_its_facts_are_not(
        b, monkeypatch, capsys, revision) -> None:
    """The purged revision's own record, and those kept since of what was withheld."""
    b.ask(lambda c: activate(c, CAL))
    calendar_run(b, meeting())
    purge_calendar(b)
    again = {"purged": meeting(), "unmarked": meeting(None, fetched=later(1)),
             "same-content": meeting(R2)}[revision]
    calendar_run(b, again)
    said = told(b, monkeypatch, capsys)
    assert leaks(said, EVENT_WORDS) == [] and EVENT_WORDS in stored(b, again.external_id)
    read = b.ask(read_handle, f"sig:{CAL}:{again.external_id}")
    record = read["record"]["payload"]
    assert record["ical_uid"] == "ev1@google.com" and record["event_id"] == "ev1"
    assert record["start"] == "2026-12-30T10:00:00Z" and record["end"] == "2026-12-30T11:00:00Z"
    [who] = record["attendees"]
    assert (who["email"], who["display_name"]) == (ALICE, "Alice Able")
    assert read["signal_sha256_ok"]                           # it is the stored record's


def test_142_notes_are_withheld_wherever_a_record_holds_them(b) -> None:
    """Today's adapter keeps the notes in the document alone; an older record may hold them."""
    one = meeting()
    old = dataclasses.replace(one, payload={**one.payload, "description": NOTES, "notes": NOTES,
                                            "title": TITLE})
    collect(b, old)
    handle = f"sig:{CAL}:{old.external_id}"
    assert b.ask(read_handle, handle)["record"]["payload"]["description"] == NOTES
    purge_calendar(b)
    assert EVENT_WORDS not in json.dumps(b.ask(read_handle, handle))


def test_141_memory_made_before_the_purge_is_not_recalled(b) -> None:
    """The server keeps every document it was ever given; recall is asked what it returns."""
    b.p.hindsight = Delta()
    sync(b, Gmail(letter("m1")))
    b.p.run(clock=b.clock())

    def recalled() -> str:
        return json.dumps([(r.document_id, r.text) for r in b.ask(
            lambda c: recall_counterparty(c, b.p.hindsight, b.p.bank, A_ID, "?")).items])
    assert SUBJECT in recalled()
    purge(b)
    assert MAIL_WORDS not in recalled()


def test_142_a_new_revision_keeps_its_own_words(b, monkeypatch, capsys) -> None:
    b.ask(lambda c: activate(c, CAL))
    calendar_run(b, meeting())
    purge_calendar(b)
    calendar_run(b, meeting(R2, "Marlow title", location="Marlow place",
                            description="Marlow notes"))
    said = told(b, monkeypatch, capsys)
    assert leaks(said, EVENT_WORDS) == []
    assert set(leaks(said, "Marlow title")) >= {"requests", "statements", "memory", "timeline"}
    assert "Marlow place" in said["records"] and "Marlow notes" in said["records"]


def test_144_a_purged_messages_facts_are_readable(b) -> None:
    sync(b, Gmail(letter("m1")))
    purge(b)
    md = b.ask(read_handle, f"sig:{SOURCE}:m1")["record"]
    assert md["payload"]["headers"]["message_id_header"] == "<m1@m>" and md["occurred_at"]
    assert md["payload"]["headers"]["from"] == [{"name": "Alice Able", "email": ALICE}]
    assert md["subject"] is None and "subject" not in md["payload"]["headers"]
    ct = b.ask(read_handle, f"sig:{SOURCE}:c:m1")["record"]["payload"]
    assert ct["direction"] == "received"
    assert [a["mime_type"] for a in ct["attachments"]] == ["application/pdf", "text/calendar"]
    [part] = b.ask(read_handle, f"sig:{SOURCE}:ics:m1")["record"]["payload"]["calendar_parts"]
    assert part["mime_type"] == "text/calendar" and "filename" not in part


def test_145_a_later_message_of_the_thread_keeps_its_own_subject(b, monkeypatch, capsys) -> None:
    sync(b, Gmail(letter("m1")))
    purge(b)
    later_one = letter("m2", subject="Re: Marlow subject", day=5)
    later_one["payload"]["parts"][1]["filename"] = "Marlow.pdf"
    later_one["payload"]["parts"][2]["filename"] = "Marlow.ics"
    sync(b, Gmail(later_one))
    said = told(b, monkeypatch, capsys)
    assert leaks(said, MAIL_WORDS) == []
    assert set(leaks(said, "Re: Marlow subject")) >= {"requests", "timeline", "records", "memory"}
    assert "Marlow.pdf" in said["records"] and "Marlow.ics" in said["records"]


def test_a_refused_reply_does_not_tell_the_subject(b) -> None:
    """The check compares the stored subject, and says only that it does not match."""
    msg = "18c0de0000000001"
    r = {**letter(msg), "threadId": "18c0de0000000001"}
    sync(b, Gmail(r))

    def refusal() -> str:
        with pytest.raises(DraftRefused) as why:
            b.ask(lambda c: reply_to_message(
                c, A_ID, f"gmail:{msg}", recipient=ALICE, subject="Re: something else",
                mailbox=BusinessMailbox(OWNER, SOURCE)))
        return str(why.value)
    assert SUBJECT in refusal()
    purge(b)
    assert MAIL_WORDS not in refusal() and "purged" in refusal()
    reply = b.ask(lambda c: reply_to_message(c, A_ID, f"gmail:{msg}", recipient=ALICE,
                                             subject=f"Re: {SUBJECT}",
                                             mailbox=BusinessMailbox(OWNER, SOURCE)))
    assert reply["message_id"] == msg and MAIL_WORDS not in json.dumps(reply)


# ── 146: answers built on the earlier view ───────────────────────────────────

def lone_subject(b: Business) -> None:
    """m1's copy is lost before anything read it: of m1, m2's request shows the subject alone.
    m2's own content was never held, and its source no longer has it, so no purge covers it."""
    store_only(b, *_pair(letter("m1")))
    drop_blobs(b, "m1")
    receive(b, email("m2", sent=False, frm=ALICE, day=5)[0], NormalizedSignal(
        source=SOURCE, external_id="u:m2", kind="email.content_unavailable", occurred_at=W,
        subject=None, payload={"message_id": "m2", "reason": "not found"}))


def test_146_an_answer_built_on_the_subject_is_asked_again_once(
        b, tmp_path, monkeypatch) -> None:
    lone_subject(b)
    with models(tmp_path) as m:
        fails_once(monkeypatch)
        with pytest.raises(RuntimeError):
            decide_with(b.p, "m2", m, at(9))                  # answered, kept, never written
        monkeypatch.undo()
        purge(b)
        fails_once(monkeypatch)
        with pytest.raises(RuntimeError):
            decide_with(b.p, "m2", m, at(10))
        monkeypatch.undo()
        assert decide_with(b.p, "m2", m, at(11)).status == "decided"
        asked = [(kind(shown(s)), SUBJECT in json.dumps(shown(s))) for s in m.triage.seen]
    # two questions, for Alice has a gap: each asked before, and once after; then the kept answers
    assert sorted(asked) == [(k, told_it) for k in ("participant", "shared")
                             for told_it in (False, True)]


def test_146_a_purge_while_a_model_answers_voids_the_judgement(b) -> None:
    """W5 covers what the request showed, and it showed the subject."""
    lone_subject(b)
    judge = Judge(during=lambda: purge(b))
    first = b.ask(lambda c: discover(c, SOURCE, "m2", judge, at(9)))
    assert first.status == "stale" and SUBJECT in judge.of("shared")[0]
    assert b.ask(lambda c: discover(c, SOURCE, "m2", judge, at(10))).status == "decided"
    assert len(judge.of("shared")) == 2 and SUBJECT not in judge.of("shared")[1]
    assert MAIL_WORDS not in state(b.p, item_of(b.p, "m2")).statement


# ── 147: ordinary records ────────────────────────────────────────────────────

def test_147_an_ordinary_calendar_part_is_recorded_with_its_file_name(b) -> None:
    sync(b, Gmail(letter("m1")))
    [part] = b.ask(read_handle, f"sig:{SOURCE}:ics:m1")["record"]["payload"]["calendar_parts"]
    assert part["filename"] == INVITED
    assert ATTACHED in stored(b, "c:m1") and blobs(b, "m1") == 2


# ── 148, 149: one event, in every calendar of its source ─────────────────────

def test_148_a_second_calendar_of_the_source_repeats_the_event_or_revises_it(b) -> None:
    first, other = "first@biz.example", "second@biz.example"
    collect(b, meeting(calendar=first))
    purge_calendar(b)
    same, new = meeting(calendar=other), meeting(R2, "Marlow title", calendar=other)
    collect(b, same)
    assert held(b) == set() and same.external_id != meeting(calendar=first).external_id
    read = b.ask(read_handle, f"sig:{CAL}:{same.external_id}")
    assert EVENT_WORDS not in json.dumps(read)
    collect(b, new)
    assert held(b) == {new.external_id}
    # and markers that cannot be compared: the purge wins
    collect(b, meeting(None, "Marlow title too", calendar="third@biz.example"))
    assert held(b) == {new.external_id}


def test_148_the_same_words_under_a_new_marker_there_are_a_repeat_too(b) -> None:
    collect(b, meeting(calendar="first@biz.example"))
    purge_calendar(b)
    again = meeting(R2, sequence=3, calendar="second@biz.example")
    collect(b, again)
    assert held(b) == set()
    assert EVENT_WORDS not in json.dumps(b.ask(read_handle, f"sig:{CAL}:{again.external_id}"))


def test_148_the_match_is_the_providers_identifier_alone(b) -> None:
    """The same title, time, place and people under another identifier are another event."""
    collect(b, meeting())
    purge_calendar(b)
    twin = meeting(event_id="ev2")
    collect(b, twin)
    assert held(b) == {twin.external_id}
    assert TITLE in json.dumps(b.ask(read_handle, f"sig:{CAL}:{twin.external_id}"))


def test_149_another_sources_event_is_untouched(b) -> None:
    collect(b, meeting())
    purge_calendar(b)
    there = dataclasses.replace(meeting(), source="gcal_other")

    def go(c) -> int:
        moment = b.clock()
        run = acquire_run("gcal_other", "test", c, clock=moment)
        ingest_batch("gcal_other", run, (there,), None, None, c, moment)
        finish_run("gcal_other", run, "succeeded", c, clock=moment)
        return c.execute("SELECT COUNT(*) FROM content_blobs WHERE source='gcal_other'"
                         ).fetchone()[0]
    assert b.ask(go) == 1
    assert TITLE in json.dumps(b.ask(read_handle, f"sig:gcal_other:{there.external_id}"))
