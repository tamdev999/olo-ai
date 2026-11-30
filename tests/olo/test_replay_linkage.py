"""Invitation UID replay and auxiliary records (pre-M4 D).

``hermes olo replay-invitations`` reads the calendar parts of invitations
stored before Olo could (b5910c42).  Reading a UID late used to change
nothing downstream: the email's commitment never took the UID, and a
calendar revision left unresolved for want of it stayed unresolved.  And
label changes, deletions and calendar-part records, which name nobody, were
counted as unresolved customer identities.  Every test drives the real path
(Gmail and Calendar adapters through GoogleClient against the loopback fake
Google server, run_source, identity, the commitment stage, the ledger).
"""
from __future__ import annotations

import pytest

from olo.ledger import alias_target
from olo.store import connect
from tests.olo import gmail_fixtures as gf
from tests.olo.fake_google import FakeGoogleServer
from tests.olo.test_calendar_commitments import ALICE, OWNER, event
from tests.olo.test_gmail_calendar import C4_UID, SOURCE, UID, Biz, _replay
from tests.olo.test_s5_pipeline import answer

pytestmark = pytest.mark.not_integration

CONFIRM = "Confirming our site visit on 2027-01-15 at your office."
CANCEL = "Alice updated the invitation: Site visit on 2027-01-15 is cancelled."
ROUTES = {
    CONFIRM: answer("commit", "site visit on 2027-01-15", event_type="meeting",
                    confirmed="2027-01-15"),
    CANCEL: answer("cancel", "Site visit on 2027-01-15 is cancelled", event_type="meeting",
                   prior="2027-01-15"),
}


def _stored_before_the_fix(b: Biz, msg_id: str, text: str, ics: bytes, *, sent: bool) -> None:
    """An invitation as the adapter stored it before b5910c42 (no
    email.calendar signal), then the commitment stage over it."""
    from olo.adapters import FetchBatch
    from olo.adapters.gmail_full import build_email_content_signal
    from olo.commitments import CommitmentStageConfig
    from olo.runner import run_source
    frm, to = (f"Owner <{OWNER}>", f"Alice <{ALICE}>") if sent else (f"Alice <{ALICE}>", f"Owner <{OWNER}>")
    payload = gf.with_headers(gf.google_invitation(text, ics),
                              gf.message_headers(frm=frm, to=to, subject="Site visit", msg_id=msg_id))
    b.fake.gmail.add_message(msg_id, labels=["SENT"] if sent else ["INBOX"], payload=payload,
                             subject="Site visit", from_=OWNER if sent else ALICE,
                             to=ALICE if sent else OWNER)
    b.fake.gmail.attachments[(msg_id, "att-cal")] = ics
    b.fake.gmail.attachments[(msg_id, "att-ics")] = ics
    sig = build_email_content_signal(SOURCE, b.client.get_message_full(msg_id), "1")

    class Old:
        source = SOURCE

        def fetch(self, cursor, *, limit):
            return FetchBatch(signals=(sig,), has_more=False, next_cursor=cursor)
    assert run_source(Old(), db_path=b.db,
                      commitment=CommitmentStageConfig(model_fn=b.model)).status == "succeeded"
    b.fake.gmail.attachment_requests.clear()


def _open_unresolved(b: Biz) -> list[tuple]:
    return b.rows("SELECT source_doc_id FROM unresolved_matches WHERE resolved_at IS NULL")


class TestReplayRequeue:
    def test_a_replayed_uid_links_the_email_and_wakes_the_waiting_calendar_revision(self, tmp_path) -> None:
        with FakeGoogleServer(email=OWNER) as fake:
            b = Biz(fake, tmp_path, ROUTES)
            _stored_before_the_fix(b, "m1", CONFIRM, gf.google_ics(UID), sent=True)
            [(email_cid,)] = b.rows("SELECT id FROM commitments")
            # The calendar event of the same meeting: no UID links them yet.
            b.calendar(event("l1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", iCalUID=UID))
            assert b.rows("SELECT COUNT(*) FROM commitments") == [(1,)]
            assert len(_open_unresolved(b)) == 1

            r = _replay(b)
            assert r.linked == [("m1", UID)]
            assert alias_target(connect(b.db), f"ical:{UID}") == email_cid
            assert len(r.requeued) == 1                 # the waiting calendar revision
            b.sync(b.gcal)
            assert b.rows("SELECT COUNT(*) FROM commitments") == [(1,)]
            assert [v[0] for v in b.rows(
                "SELECT source_kind FROM commitment_versions WHERE commitment_id=? ORDER BY version",
                (email_cid,))] == ["email.content", "calendar.event.changed"]
            assert _open_unresolved(b) == []
            [(by,)] = b.rows("SELECT resolved_by FROM unresolved_matches")
            assert by == "evidence:applied"
            assert b.model.calls == [CONFIRM]           # linked without re-extraction

            # Idempotent: nothing more to link or re-queue.
            again = _replay(b)
            assert (again.linked, again.requeued) == ([], [])
            b.sync(b.gcal)
            assert b.rows("SELECT COUNT(*) FROM commitment_versions") == [(2,)]

    def test_an_email_left_unresolved_is_requeued_once_its_uid_names_a_commitment(self, tmp_path) -> None:
        with FakeGoogleServer(email=OWNER) as fake:
            b = Biz(fake, tmp_path, ROUTES)
            accepted = dict(organiser_self=False, guests=((ALICE, "accepted"),), my_response="accepted")
            b.calendar(event("c4", "2027-01-15", updated="2026-11-20T10:00:00.000Z", iCalUID=C4_UID,
                             **accepted),
                       event("l1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", iCalUID=UID,
                             **accepted))
            conn = connect(b.db)
            c4, l1 = alias_target(conn, f"ical:{C4_UID}"), alias_target(conn, f"ical:{UID}")
            conn.close()
            _stored_before_the_fix(b, "m1", CANCEL, gf.google_ics(UID, method="CANCEL"), sent=False)
            # Two meetings that day and no UID: the cancellation stays unresolved.
            assert b.rows("SELECT commitment_outcome FROM signal_resolution WHERE signal_id='c:m1'"
                          ) == [("ledger_unresolved",)]
            assert _open_unresolved(b) == [("gmail:m1",)]

            r = _replay(b)
            assert r.requeued == ["c:m1"] and r.linked == []
            b.sync(b.gmail)
            [(outcome, cid)] = b.rows("SELECT commitment_outcome, commitment_id FROM signal_resolution"
                                      " WHERE signal_id='c:m1'")
            # A customer's request in a calendar invitation: the event records it (A1).
            assert (outcome, cid) == ("calendar_authoritative", l1)
            assert _open_unresolved(b) == []
            for c in (c4, l1):
                assert b.rows("SELECT COUNT(*) FROM commitment_versions WHERE commitment_id=?",
                              (c,)) == [(1,)]

    def test_an_interrupted_replay_is_completed_by_the_next_one(self, tmp_path, monkeypatch) -> None:
        from olo import requeue
        with FakeGoogleServer(email=OWNER) as fake:
            b = Biz(fake, tmp_path, ROUTES)
            _stored_before_the_fix(b, "m1", CONFIRM, gf.google_ics(UID), sent=True)
            b.calendar(event("l1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", iCalUID=UID))
            real = requeue.link_replayed_invitations

            def killed(*a, **kw):
                raise RuntimeError("killed after the parts were stored")
            monkeypatch.setattr(requeue, "link_replayed_invitations", killed)
            with pytest.raises(RuntimeError):
                _replay(b)
            assert b.rows("SELECT COUNT(*) FROM signals WHERE kind='email.calendar'") == [(1,)]
            assert alias_target(connect(b.db), f"ical:{UID}") is None
            monkeypatch.setattr(requeue, "link_replayed_invitations", real)
            r = _replay(b)                               # no candidates left: recovery only
            assert r.candidates == [] and r.linked == [("m1", UID)] and len(r.requeued) == 1


class TestAuxiliaryIdentity:
    def test_label_changes_deletions_and_calendar_parts_are_not_identity_work(self, tmp_path) -> None:
        with FakeGoogleServer(email=OWNER) as fake:
            b = Biz(fake, tmp_path)
            b.invite("m1", "Alice has invited you to Site visit.", gf.google_ics(UID))
            b.mail("m2", gf.text_part("Can we talk on Friday?"), subject="Friday")
            b.sync(b.gmail)
            fake.gmail.move_labels("m2", add=["STARRED"], remove=["UNREAD"])
            fake.gmail.delete_message("m2", stub_label_ids=["INBOX"])
            b.sync(b.gmail)
            rows = dict(b.rows(
                "SELECT s.kind || ':' || sr.identity_status, COUNT(*) FROM signal_resolution sr"
                " JOIN signals s ON s.external_id=sr.signal_id AND s.source=sr.source"
                " GROUP BY s.kind, sr.identity_status"))
            aux = {k: n for k, n in rows.items() if k.split(":")[0] in (
                "email.calendar", "email.labels_added", "email.labels_removed", "email.deleted")}
            assert aux and all(k.endswith(":skipped") for k in aux), rows
            assert not any(k.endswith(":unresolved") for k in rows), rows
            assert rows.get("email.content:resolved") == 2

    def test_records_tracked_before_are_settled_and_real_ambiguity_stays(self, tmp_path) -> None:
        from olo.runner import retry_identity_resolution
        with FakeGoogleServer(email=OWNER) as fake:
            b = Biz(fake, tmp_path)
            b.invite("m1", "Alice has invited you to Site visit.", gf.google_ics(UID))
            payload = gf.with_headers(gf.text_part("Hello both."), gf.message_headers(
                frm=f"Owner <{OWNER}>", to=f"Alice <{ALICE}>, Bob <bob@other.example>",
                subject="Both", msg_id="m3"))
            fake.gmail.add_message("m3", labels=["SENT"], payload=payload, subject="Both",
                                   from_=OWNER, to=ALICE)
            b.sync(b.gmail)
            conn = connect(b.db)
            conn.execute("UPDATE signal_resolution SET identity_status='unresolved',"
                         " identity_reason='no CRM match or counterparty for email.calendar'"
                         " WHERE signal_id='ics:m1'")      # as stored before this change
            conn.commit()
            retry_identity_resolution(conn, SOURCE)
            got = dict(conn.execute("SELECT signal_id, identity_status FROM signal_resolution"
                                    " WHERE signal_id IN ('ics:m1', 'c:m3')").fetchall())
            conn.close()
            assert got == {"ics:m1": "skipped", "c:m3": "ambiguous"}
