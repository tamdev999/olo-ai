"""Auxiliary Gmail records and identity (pre-M4 D).

Label changes, deletions and calendar-part records name nobody: they used to be
counted as unresolved customer identities.  Every test drives the real path
(the Gmail adapter through GoogleClient against the loopback fake Google
server, run_source, identity).
"""
from __future__ import annotations

import pytest

from olo.store import connect
from tests.olo import gmail_fixtures as gf
from tests.olo.fake_google import FakeGoogleServer
from tests.olo.test_calendar_commitments import ALICE, OWNER
from tests.olo.test_gmail_calendar import SOURCE, UID, Biz

pytestmark = pytest.mark.not_integration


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
        from tests.olo.test_hindsight_recovery import _dispute
        with FakeGoogleServer(email=OWNER) as fake:
            b = Biz(fake, tmp_path)
            # Real ambiguity: Bob's address is in recorded dispute (decision A: two
            # recipients alone are two participants, not ambiguous).
            _dispute(b.db, "bob@other.example")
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
