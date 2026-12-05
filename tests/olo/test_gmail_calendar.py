"""Google Calendar invitations in Gmail: the UID behind an attachment.

Live cross-account acceptance (2026-11-30) found Google's own invitations
carry the event only in two calendar parts named ``invite.ics`` that the
Gmail API returns by ``attachmentId`` alone (gmail_fixtures.google_invitation
reproduces the sanitized response).  Olo kept no bytes for them, so the
invitation email named no UID and could not be linked to its event.

Every test drives the real path: GmailAdapter and GcalAdapter through the
real GoogleClient against the loopback fake Google server, run_source into
SQLite, identity, the commitment stage and the ledger, and reads the email
back the way the worker does (load_prepared_signal).
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from olo.adapters.gcal import GcalAdapter
from olo.adapters.gmail import GmailAdapter
from olo.commitments import CommitmentStageConfig
from olo.ledger import STATUS_CANCELLED, STATUS_SCHEDULED, alias_target, get_current_state
from olo.runner import run_source
from olo.signal_content import load_prepared_signal
from olo.store import connect
from tests.olo import gmail_fixtures as gf
from tests.olo.fake_google import FakeGoogleServer
from tests.olo.test_calendar_commitments import ALICE, OWNER, cancelled, event
from tests.olo.test_s5_pipeline import Model, answer

pytestmark = pytest.mark.not_integration

SOURCE = "gmail_biz"
UID = "l1meeting@google.com"
C4_UID = "c4meeting@google.com"


class Biz:
    """One business: the fake Google account (mail and calendar) and its olo.db."""

    def __init__(self, fake: FakeGoogleServer, tmp_path: Path, routes: dict | None = None) -> None:
        from olo.google.http import GoogleClient
        self.client = GoogleClient(fake.make_credentials("biz", gmail_readonly=True))
        self.client._access_token = fake.tokens.access_token
        self.fake = fake
        self.gmail = GmailAdapter({"account": "biz"}, client=self.client)
        self.gcal = GcalAdapter({"account": "biz", "lookback_days": "30"}, client=self.client)
        self.db = tmp_path / "olo.db"
        self.model = Model(dict(routes or {}))
        self.sync(self.gmail)                      # bootstrap: the history cursor

    def sync(self, adapter, **kw):
        r = run_source(adapter, db_path=self.db,
                       commitment=CommitmentStageConfig(model_fn=self.model), **kw)
        assert r.status == "succeeded", r.error
        return r

    def mail(self, msg_id: str, body: dict, served: dict | None = None,
             subject: str = "Invitation: Site visit") -> None:
        payload = gf.with_headers(body, gf.message_headers(
            frm=f"Alice <{ALICE}>", to=f"Owner <{OWNER}>", subject=subject, msg_id=msg_id))
        self.fake.gmail.add_message(msg_id, labels=["INBOX", "UNREAD"], payload=payload,
                                    subject=subject, from_=ALICE, to=OWNER)
        for att_id, data in (served or {}).items():
            self.fake.gmail.attachments[(msg_id, att_id)] = data

    def invite(self, msg_id: str, text: str, ics: bytes, served: dict | None = None, **kw):
        self.mail(msg_id, gf.google_invitation(text, ics),
                  {"att-cal": ics, "att-ics": ics} if served is None else served)
        return self.sync(self.gmail, **kw)

    def calendar(self, *resources: dict) -> None:
        for r in resources:
            self.fake.calendar.put_event(r)
        self.sync(self.gcal)

    def prepared(self, msg_id: str):
        conn = connect(self.db)
        try:
            return load_prepared_signal(conn, SOURCE, f"c:{msg_id}")
        finally:
            conn.close()

    def rows(self, sql: str, params: tuple = ()) -> list[tuple]:
        conn = connect(self.db)
        try:
            return [tuple(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    def calendar_parts(self, msg_id: str) -> list[dict]:
        rows = self.rows("SELECT payload FROM signals WHERE external_id=?", (f"ics:{msg_id}",))
        return json.loads(rows[0][0])["calendar_parts"] if rows else []

    def requests(self) -> list[tuple[str, str]]:
        return list(self.fake.gmail.attachment_requests)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


# ── The live defect: attachment-backed calendar parts ────────────────────────

def test_googles_attachment_backed_invitation_names_its_uid(tmp_path) -> None:
    ics = gf.google_ics(UID)
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        b.invite("m1", "Alice has invited you to Site visit.", ics)
        p = b.prepared("m1")
        assert p.ready and p.ical_uids == (UID,)
        # One request: text/calendar holds the event, so invite.ics (the same
        # calendar) is never fetched.
        assert b.requests() == [("m1", "att-cal")]
        parts = b.calendar_parts("m1")
        assert [(x["part_id"], x["mime_type"], x["status"]) for x in parts] == [
            ("0.2", "text/calendar", "fetched"), ("1", "application/ics", "not_needed")]
        sha = parts[0]["sha256"]
        assert p.ical_sources == ((UID, f"ics:m1 part 0.2 sha256:{sha}"),)
        # The exact calendar bytes are stored; the email's own document is untouched.
        conn = connect(b.db)
        try:
            from olo.blobs import get_blob_raw
            assert get_blob_raw(SOURCE, sha, conn) == ics
            doc = json.loads(get_blob_raw(SOURCE, json.loads(conn.execute(
                "SELECT payload FROM signals WHERE external_id='c:m1'").fetchone()[0])
                ["content_refs"][0]["sha256"], conn))
        finally:
            conn.close()
        cal = doc["payload"]["parts"][0]["parts"][2]
        assert cal["body"] == {"attachmentId": "att-cal", "size": len(ics)}   # no data added


def test_the_uid_links_the_email_to_its_meeting_not_another_one_that_day(tmp_path) -> None:
    """C4 and L1: the same customer, the same day.  Only the UID decides."""
    text = "Alice updated the invitation: Site visit on 2027-01-15 is cancelled."
    routes = {text: answer("cancel", "Site visit on 2027-01-15 is cancelled",
                           event_type="meeting", prior="2027-01-15")}
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path, routes)
        accepted = dict(organiser_self=False, guests=((ALICE, "accepted"),),
                        my_response="accepted")
        b.calendar(event("c4", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                         iCalUID=C4_UID, **accepted),
                   event("l1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                         iCalUID=UID, **accepted))
        c4, l1 = (alias_target(connect(b.db), f"ical:{u}") for u in (C4_UID, UID))
        assert c4 and l1 and c4 != l1
        b.invite("m1", text, gf.google_ics(UID, method="CANCEL"))
        [(outcome, cid, reason)] = b.rows(
            "SELECT commitment_outcome, commitment_id, commitment_reason FROM signal_resolution"
            " WHERE signal_id='c:m1'")
        # Pre-M4 A1: the customer's request in an invitation email for a
        # calendar event is recorded by that event's revisions, never twice;
        # the UID still decides which meeting it belongs to.
        assert (outcome, cid) == ("calendar_authoritative", l1)
        assert "invitation email for a calendar event" in reason
        assert b.rows("SELECT COUNT(*) FROM commitment_versions WHERE commitment_id=?",
                      (c4,)) == [(1,)]                      # C4 untouched


def test_an_invitation_alone_is_no_commitment_and_acceptance_and_cancellation_hit_it(tmp_path) -> None:
    text = "Alice has invited you to Site visit on 2027-01-15."
    routes = {text: answer("request_change", "Site visit on 2027-01-15",
                           event_type="meeting", proposed="2027-01-15")}
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path, routes)
        b.invite("m1", text, gf.google_ics(UID))
        assert b.prepared("m1").ical_uids == (UID,)
        assert b.rows("SELECT COUNT(*) FROM commitments") == [(0,)]
        guest = dict(organiser_self=False, guests=((ALICE, "accepted"),), iCalUID=UID)
        b.calendar(event("l1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                         my_response="needsAction", **guest))
        assert b.rows("SELECT COUNT(*) FROM commitments") == [(0,)]   # not yet accepted
        b.calendar(event("l1", "2027-01-15", updated="2026-11-21T10:00:00.000Z",
                         my_response="accepted", **guest),
                   event("c4", "2027-01-15", updated="2026-11-21T10:00:00.000Z",
                         my_response="accepted", **{**guest, "iCalUID": C4_UID}))
        conn = connect(b.db)
        l1, c4 = alias_target(conn, f"ical:{UID}"), alias_target(conn, f"ical:{C4_UID}")
        conn.close()
        assert l1 and c4 and l1 != c4
        b.calendar(cancelled("l1", updated="2026-11-22T10:00:00.000Z"))
        conn = connect(b.db)
        try:
            assert get_current_state(conn, l1)["status"] == STATUS_CANCELLED
            assert get_current_state(conn, c4)["status"] == STATUS_SCHEDULED
        finally:
            conn.close()


def test_invite_ics_alone_is_read_when_there_is_no_text_calendar_part(tmp_path) -> None:
    ics = gf.google_ics(UID)
    body = gf.multipart("multipart/mixed", [
        gf.text_part("Invitation attached.", part_id="0"),
        {"partId": "1", "mimeType": "application/ics", "filename": "invite.ics",
         "headers": [{"name": "Content-Type", "value": 'application/ics; name="invite.ics"'}],
         "body": {"attachmentId": "only-ics", "size": len(ics)}}])
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        b.mail("m1", body, {"only-ics": ics})
        b.sync(b.gmail)
        assert b.prepared("m1").ical_uids == (UID,)
        assert b.requests() == [("m1", "only-ics")]


def test_a_calendar_part_nested_deep_in_multipart_is_found(tmp_path) -> None:
    ics = gf.google_ics(UID)
    cal = {"partId": "0.0.2", "mimeType": "text/calendar", "filename": "meeting.ics",
           "headers": [{"name": "Content-Type", "value": "text/calendar; method=REQUEST"}],
           "body": {"attachmentId": "deep", "size": len(ics)}}
    body = gf.multipart("multipart/mixed", [gf.multipart("multipart/related", [
        gf.multipart("multipart/alternative", [
            gf.text_part("You are invited.", part_id="0.0.0"),
            gf.text_part("<p>You are invited.</p>", mime="text/html", part_id="0.0.1"), cal],
            part_id="0.0")], part_id="0")])
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        b.mail("m1", body, {"deep": ics})
        b.sync(b.gmail)
        assert b.prepared("m1").ical_uids == (UID,)


def test_an_inline_calendar_part_needs_no_request(tmp_path) -> None:
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        b.mail("m1", gf.invitation("Invitation: Site visit.", UID))
        b.sync(b.gmail)
        p = b.prepared("m1")
        assert p.ical_uids == (UID,)              # inline text/calendar and inline invite.ics: once
        assert p.ical_sources == ((UID, "message part 2"),)
        assert b.requests() == [] and b.calendar_parts("m1") == []


def test_unrelated_attachments_and_forwarded_invitations_are_never_downloaded(tmp_path) -> None:
    forwarded = {"partId": "2", "mimeType": "message/rfc822", "filename": "",
                 "headers": [{"name": "Content-Type", "value": "message/rfc822"}],
                 "body": {"size": 900},
                 "parts": [gf.multipart("multipart/mixed", [
                     gf.text_part("old invitation", part_id="2.0"),
                     {"partId": "2.1", "mimeType": "application/ics", "filename": "invite.ics",
                      "headers": [], "body": {"attachmentId": "fwd-ics", "size": 700}}],
                     part_id="2")]}
    body = gf.multipart("multipart/mixed", [
        gf.text_part("Quote attached; see the forwarded invitation.", part_id="0"),
        gf.attachment_part("quote.pdf", mime="application/pdf", part_id="1"), forwarded])
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        b.mail("m1", body, {"att-1": b"%PDF", "fwd-ics": gf.google_ics(UID)})
        b.sync(b.gmail)
        assert b.requests() == []
        assert b.prepared("m1").ical_uids == ()
        assert b.rows("SELECT COUNT(*) FROM signals WHERE kind='email.calendar'") == [(0,)]


@pytest.mark.parametrize("served,status", [
    (404, "unavailable"),
    (400, "refused (400)"),
    ("!!not base64!!", "invalid"),
    (b"BEGIN:VCARD\r\nFN:Not a calendar\r\nEND:VCARD\r\n", "invalid"),
    (b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:x@google.com\r\n", "invalid"),   # unterminated
    (b"BEGIN:VCALENDAR\r\n" + b"X:" + b"y" * (300 * 1024) + b"\r\nEND:VCALENDAR\r\n", "oversized"),
])
def test_unreadable_calendar_data_keeps_the_email(tmp_path, served, status) -> None:
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        b.invite("m1", "Alice has invited you to Site visit.", gf.google_ics(UID),
                 {"att-cal": served, "att-ics": served})
        p = b.prepared("m1")
        assert p.ready and "Alice has invited you" in p.full_text and p.ical_uids == ()
        assert [x["status"] for x in b.calendar_parts("m1")] == [status, status]
        assert len(b.requests()) == 2               # MAX_FETCHES: both parts, then no more
        assert b.rows("SELECT COUNT(*) FROM content_blobs WHERE media_type='text/calendar'") == [(0,)]


def test_a_part_declared_oversized_is_never_requested(tmp_path) -> None:
    ics = gf.google_ics(UID)
    body = gf.google_invitation("Alice has invited you.", ics)
    for part in (body["parts"][0]["parts"][2], body["parts"][1]):
        part["body"]["size"] = 10 * 1024 * 1024
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        b.mail("m1", body, {"att-cal": ics, "att-ics": ics})
        b.sync(b.gmail)
        assert b.requests() == [] and b.prepared("m1").ical_uids == ()
        assert [x["status"] for x in b.calendar_parts("m1")] == ["oversized", "oversized"]


def test_a_message_with_many_calendar_parts_cannot_stall_the_sync(tmp_path) -> None:
    """Twenty small inline .ics attachments, each a different empty calendar:
    only MAX_PARTS are kept, so the signal stays within its limits."""
    from olo.adapters.gmail_calendar import MAX_PARTS
    parts = [gf.text_part("Many calendars.", part_id="0")]
    for i in range(20):
        ics = f"BEGIN:VCALENDAR\r\nX-N:{i}\r\nEND:VCALENDAR\r\n"
        parts.append(gf.attachment_part(f"c{i}.ics", mime="application/ics",
                                        part_id=str(i + 1), inline_text=ics))
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        b.mail("m1", gf.multipart("multipart/mixed", parts))
        b.sync(b.gmail)
        assert b.prepared("m1").ready and b.requests() == []
        recorded = b.calendar_parts("m1")
        assert len(recorded) == MAX_PARTS and {x["status"] for x in recorded} == {"inline"}
        [(payload,)] = b.rows("SELECT payload FROM signals WHERE external_id='ics:m1'")
        assert json.loads(payload)["parts_beyond_limit"] == 20 - MAX_PARTS

def test_a_failed_text_calendar_falls_back_to_invite_ics(tmp_path) -> None:
    ics = gf.google_ics(UID)
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        b.invite("m1", "Alice has invited you.", ics, {"att-cal": 404, "att-ics": ics})
        assert b.prepared("m1").ical_uids == (UID,)
        assert [x["status"] for x in b.calendar_parts("m1")] == ["unavailable", "fetched"]


def test_a_rate_limit_fails_the_batch_and_the_retry_reads_the_part(tmp_path) -> None:
    ics = gf.google_ics(UID)
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        b.mail("m1", gf.google_invitation("Alice has invited you.", ics),
               {"att-cal": 429, "att-ics": 429})
        from olo.google.http import GoogleRateLimited
        with pytest.raises(GoogleRateLimited):
            run_source(b.gmail, db_path=b.db)
        conn = connect(b.db)
        try:
            # The checkpoint did not pass the message: nothing of it was stored.
            assert conn.execute("SELECT COUNT(*) FROM signals WHERE external_id LIKE '%m1'"
                                ).fetchone()[0] == 0
        finally:
            conn.close()
        fake.gmail.attachments[("m1", "att-cal")] = ics
        b.sync(b.gmail)
        assert b.prepared("m1").ical_uids == (UID,)


# ── UIDs: which ones link ────────────────────────────────────────────────────

@pytest.mark.parametrize("extra", ["RRULE:FREQ=WEEKLY;COUNT=4",
                                   "RECURRENCE-ID:20270122T200000Z",
                                   "RDATE:20270129T200000Z"])
def test_a_recurring_events_uid_never_links(tmp_path, extra) -> None:
    """A series and its occurrences share one UID: it names no single meeting,
    whether the calendar part was fetched or inline."""
    ics = gf.google_ics(UID, extra=extra)
    inline = gf.multipart("multipart/alternative", [
        gf.text_part("Weekly site visit.", part_id="0"),
        gf.text_part(ics.decode(), mime="text/calendar", part_id="1", transfer="7bit")])
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        b.invite("m1", "Alice has invited you to the weekly site visit.", ics)
        assert b.prepared("m1").ical_uids == ()
        assert b.calendar_parts("m1")[0]["uids"] == []
        b.mail("m2", inline, subject="Weekly")
        b.sync(b.gmail)
        assert b.prepared("m2").ical_uids == ()


def test_two_occurrence_invitations_sharing_a_uid_never_merge(tmp_path) -> None:
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        for i, day in (("1", "20270122"), ("2", "20270129")):
            b.invite(f"m{i}", f"Occurrence {i} moved.",
                     gf.google_ics(UID, extra=f"RECURRENCE-ID:{day}T200000Z"))
            assert b.prepared(f"m{i}").ical_uids == ()
        assert b.rows("SELECT COUNT(*) FROM commitment_aliases WHERE alias LIKE 'ical:%'") == [(0,)]


def test_only_a_vevents_own_uid_counts() -> None:
    from olo.adapters.gmail_calendar import meeting_uids, parse_calendar
    raw = (b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:meet@google.com\r\nBEGIN:VALARM\r\n"
           b"UID:alarm-uid\r\nACTION:DISPLAY\r\nEND:VALARM\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    assert meeting_uids(parse_calendar(raw)) == ("meet@google.com",)
    folded = gf.google_ics("a-very-long-uid-0123456789@google.com").replace(
        b"UID:a-very-long-uid-0123456789@google.com", b"UID:a-very-long-uid-\r\n 0123456789@google.com")
    assert meeting_uids(parse_calendar(folded)) == ("a-very-long-uid-0123456789@google.com",)
    assert parse_calendar(b"not a calendar") is None


# ── Backfill: an invitation's extra signal never drops a message ─────────────

def test_backfill_counts_messages_not_signals_across_a_full_batch(tmp_path) -> None:
    ics = gf.google_ics(UID)
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        b.mail("m1", gf.google_invitation("Alice has invited you.", ics), {"att-cal": ics})
        b.mail("m2", gf.text_part("Second message."), subject="Two")
        b.mail("m3", gf.text_part("Third message."), subject="Three")
        cursor = json.dumps({"phase": "backfill", "after": 0, "page_token": None,
                             "resume_history_id": fake.gmail.current_history_id,
                             "mode": "bootstrap"})
        seen: list[str] = []
        for _ in range(4):
            batch = b.gmail.fetch(cursor, limit=3)
            assert len(batch.signals) <= 3
            seen += [s.external_id for s in batch.signals]
            cursor = batch.next_cursor
            if not batch.has_more:
                break
        assert seen == ["c:m1", "ics:m1", "c:m2", "c:m3"]


# ── Replay of invitations stored before this fix ─────────────────────────────

def _stored_before_the_fix(b: Biz, ics: bytes) -> None:
    """m1 as the previous adapter stored it: email.content, no email.calendar."""
    from olo.adapters import FetchBatch
    from olo.adapters.gmail_full import build_email_content_signal
    b.mail("m1", gf.google_invitation("Alice has invited you to Site visit.", ics),
           {"att-cal": ics, "att-ics": ics})
    raw = b.client.get_message_full("m1")
    sig = build_email_content_signal(SOURCE, raw, "1")

    class Old:
        source = SOURCE

        def fetch(self, cursor, *, limit):
            return FetchBatch(signals=(sig,), has_more=False, next_cursor=cursor)
    run_source(Old(), db_path=b.db)
    b.fake.gmail.attachment_requests.clear()


def _replay(b: Biz, **kw):
    from olo.adapters.gmail_calendar import replay
    from olo.store import utc_now
    conn = connect(b.db)
    try:
        return replay(conn, SOURCE, b.client, owner="test", clock=utc_now,
                      max_messages=kw.pop("max_messages", 10), **kw)
    finally:
        conn.close()


def test_replay_reads_a_stored_invitations_parts_once_and_changes_nothing_else(tmp_path) -> None:
    ics = gf.google_ics(UID)
    with FakeGoogleServer(email=OWNER) as fake:
        fake.gmail.rotate_attachment_ids = True     # Gmail's ids change on every fetch
        b = Biz(fake, tmp_path)
        _stored_before_the_fix(b, ics)
        assert b.prepared("m1").ical_uids == ()
        before = b.rows("SELECT external_id, kind, payload, content_sha256 FROM signals ORDER BY id")
        blobs = b.rows("SELECT sha256, data FROM content_blobs ORDER BY sha256")
        cursor = b.rows("SELECT cursor FROM sync_checkpoints WHERE source=?", (SOURCE,))

        dry = _replay(b, dry_run=True)
        assert dry.candidates == ["m1"] and b.requests() == [] and dry.run_id == ""

        r = _replay(b)
        assert r.ingested == {"m1": ["fetched", "not_needed"]} and r.inserted == 1
        assert b.prepared("m1").ical_uids == (UID,)
        assert b.requests() == [("m1", "att-cal")]
        after = b.rows("SELECT external_id, kind, payload, content_sha256 FROM signals ORDER BY id")
        assert after[:len(before)] == before and [a[:2] for a in after[len(before):]] == [
            ("ics:m1", "email.calendar")]
        assert set(blobs) <= set(b.rows("SELECT sha256, data FROM content_blobs"))
        assert b.rows("SELECT cursor FROM sync_checkpoints WHERE source=?", (SOURCE,)) == cursor
        assert b.rows("SELECT status, inserted FROM ingest_runs WHERE id=?",
                      (r.run_id,)) == [("succeeded", 1)]
        assert b.rows("SELECT COUNT(*) FROM audit_events WHERE action='gmail.calendar_replay'"
                      ) == [(1,)]

        again = _replay(b)
        assert again.candidates == [] and again.run_id == "" and len(b.requests()) == 1


def test_replay_skips_a_message_that_is_gone_or_no_longer_the_stored_one(tmp_path) -> None:
    ics = gf.google_ics(UID)
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        _stored_before_the_fix(b, ics)
        fake.gmail.messages["m1"].payload["parts"][1]["body"]["size"] = 999
        r = _replay(b)
        assert r.skipped == {"m1": "no longer the stored message"} and b.requests() == []
        fake.gmail.deleted_message_ids.add("m1")
        assert _replay(b).skipped == {"m1": "gone from the mailbox"}
        assert b.rows("SELECT COUNT(*) FROM signals WHERE kind='email.calendar'") == [(0,)]
        assert b.prepared("m1").ical_uids == ()


def test_replay_waits_for_a_running_sync(tmp_path) -> None:
    from olo.store import SourceBusy, acquire_run
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        _stored_before_the_fix(b, gf.google_ics(UID))
        conn = connect(b.db)
        acquire_run(SOURCE, "a sync", conn)
        conn.close()
        with pytest.raises(SourceBusy):
            _replay(b)
        assert b.requests() == []


def test_the_acceptance_budget_counts_attachment_requests(tmp_path) -> None:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "olo" / "m3"))
    from google_acceptance.recorder import BudgetExceeded, RecordingClient
    ics = gf.google_ics(UID)
    with FakeGoogleServer(email=OWNER) as fake:
        b = Biz(fake, tmp_path)
        b.mail("m1", gf.google_invitation("Alice has invited you.", ics), {"att-cal": ics})
        rec = RecordingClient(b.client, max_requests=1)
        assert rec.get_attachment("m1", "att-cal")["data"] == _b64(ics)
        assert rec.calls[-1]["path"] == "/users/me/messages/{id}/attachments/{id}"
        with pytest.raises(BudgetExceeded):
            rec.get_attachment("m1", "att-cal")
