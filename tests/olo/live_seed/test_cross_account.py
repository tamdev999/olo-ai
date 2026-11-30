"""Workstream A through the API (tests.olo.live_seed.cross_account), offline.

Two accounts over the offline fake: the business's mailbox and calendar are
``FakeGoogleServer``'s, which Olo's real adapters read; the customer's are
in memory.  What crosses between them behaves as Google does: a sent message
gets a Gmail Message-ID and lands in the other mailbox, an invitation puts
an attendee copy (``organizer.self`` false, the same iCalUID) on the
business calendar with Google's invitation email, a response reaches the
organizer's copy, and a cancellation cancels the attendee copy and mails it.

The contract: genuine cross-account delivery passes Workstream A's
provenance, the Calendar scenarios pass for real, and G1/G4 (formatting
built by the driver, not Gmail web) pass only as ``passed_simulated``.
"""

from __future__ import annotations

import copy
import email
import json
import os
import sys
import urllib.parse
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.policy import default as default_policy
from pathlib import Path
from typing import Optional

import pytest

from tests.olo.fake_google import FakeGoogleServer
from tests.olo.live_seed import acceptance_fixtures as af
from tests.olo.live_seed import cross_account as ca
from tests.olo.live_seed.fake_write import FakeWriteApi
from tests.olo.test_google_cron_e2e import _save_creds

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "olo" / "m3"))
from google_acceptance import guard, run

ACCOUNT = "biz@acceptance.test"
REAL = "second.identity@customer-mail.org"
RUN = "acc20261129t120000cafe"
T0 = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


class World:
    """The two mailboxes and calendars, and Google's delivery between them."""

    def __init__(self, google: FakeGoogleServer) -> None:
        self.google, self.biz = google, FakeWriteApi(google, ACCOUNT)
        self.cust_mail: dict[str, dict] = {}
        self.cust_events: dict[str, dict] = {}
        self.n = 0
        self.customer_files = ["INBOX"]  # where Google files the business's mail

    def next(self, prefix: str) -> str:
        self.n += 1
        return f"{prefix}{self.n:04d}"

    def stamp(self, raw: bytes, domain: str = "mail.gmail.com") -> bytes:
        msg = email.message_from_bytes(raw, policy=default_policy)
        if not msg["Message-ID"]:
            msg["Message-ID"] = f"<{self.next('CAfake')}@{domain}>"
        return msg.as_bytes()

    def to_customer(
        self, raw: bytes, labels: list[str], thread: Optional[str] = None
    ) -> dict:
        msg = email.message_from_bytes(raw)
        if thread is None and msg["In-Reply-To"]:
            thread = next(
                (
                    m["thread"]
                    for m in self.cust_mail.values()
                    if email.message_from_bytes(m["raw"])["Message-ID"]
                    == msg["In-Reply-To"]
                ),
                None,
            )
        mid = self.next("c")
        self.cust_mail[mid] = {"raw": raw, "thread": thread or mid, "labels": labels}
        return {"id": mid, "threadId": thread or mid}

    def google_mail(self, subject: str, uid: str, method: str) -> bytes:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = (
            f"Second Identity <{REAL}>",
            ACCOUNT,
            subject,
        )
        msg["Message-ID"] = f"<calendar-{self.next('g')}@google.com>"
        msg.set_content("Google Calendar")
        # As Google sends it: the event inline as a text/calendar alternative.
        ics = f"BEGIN:VCALENDAR\r\nMETHOD:{method}\r\nBEGIN:VEVENT\r\nUID:{uid}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        msg.add_alternative(ics, subtype="calendar", params={"method": method})
        return msg.as_bytes()


def _headers(raw: bytes, mid: str, thread: str, labels: list[str]) -> dict:
    msg = email.message_from_bytes(raw)
    return {
        "id": mid,
        "threadId": thread,
        "labels": labels,
        **{k.lower(): str(v) for k, v in msg.items()},
    }


class Business:
    def __init__(self, w: World) -> None:
        self.w = w

    def profile_email(self) -> str:
        return ACCOUNT

    def search(self, q: str, *, trash: bool = False) -> list[str]:
        term = q.strip('"').encode()
        return [
            m.id
            for m in self.w.google.gmail.messages.values()
            if term in self.w.biz._raw[m.id] and (trash or "TRASH" not in m.label_ids)
        ]

    def headers(self, msg_id: str) -> dict:
        m = self.w.google.gmail.messages[msg_id]
        return _headers(self.w.biz._raw[msg_id], msg_id, m.thread_id, list(m.label_ids))

    def raw(self, msg_id: str) -> bytes:
        return self.w.biz._raw[msg_id]

    def send(self, raw: bytes, thread_id: Optional[str]) -> dict:
        raw = self.w.stamp(raw)
        sent = self.w.biz.insert_message(raw, ["SENT"], thread_id)
        self.w.to_customer(raw, list(self.w.customer_files))
        return sent

    def invite(self, resource: dict) -> dict:
        raise AssertionError("the business never organizes in Workstream A")

    def get_event(self, event_id: str) -> Optional[dict]:
        return self.w.biz.get_event(event_id)

    def respond(self, event_id: str, me: str, status: str) -> dict:
        ev = self.w.biz.get_event(event_id)
        attendees = [
            {**a, "responseStatus": status} if a["email"] == me else a
            for a in ev["attendees"]
        ]
        out = self.w.biz.patch_event(event_id, {"attendees": attendees})
        organizer = self.w.cust_events[event_id]
        organizer["attendees"] = [
            {**a, "responseStatus": status} if a["email"] == me else a
            for a in organizer["attendees"]
        ]
        return out

    def cancel(self, event_id: str, notify: bool) -> None:
        raise AssertionError("the business never cancels in Workstream A")

    def trash(self, msg_id: str) -> None:
        self.w.biz.trash(msg_id)


class Customer:
    def __init__(self, w: World) -> None:
        self.w = w

    def profile_email(self) -> str:
        return REAL

    def search(self, q: str, *, trash: bool = False) -> list[str]:
        term = q.strip('"').encode()
        return [
            i
            for i, m in self.w.cust_mail.items()
            if term in m["raw"] and (trash or "TRASH" not in m["labels"])
        ]

    def headers(self, msg_id: str) -> dict:
        m = self.w.cust_mail[msg_id]
        return _headers(m["raw"], msg_id, m["thread"], m["labels"])

    def raw(self, msg_id: str) -> bytes:
        return self.w.cust_mail[msg_id]["raw"]

    def send(self, raw: bytes, thread_id: Optional[str]) -> dict:
        raw = self.w.stamp(raw)
        sent = self.w.to_customer(raw, ["SENT"], thread_id)
        self.w.biz.import_message(raw, ["INBOX", "UNREAD"], None)
        return sent

    def invite(self, resource: dict) -> dict:
        eid = self.w.next("evt")
        organizer = {
            **copy.deepcopy(resource),
            "id": eid,
            "iCalUID": f"{eid}@google.com",
            "status": "confirmed",
            "organizer": {"email": REAL, "self": True},
            "attendees": [
                {
                    "email": REAL,
                    "organizer": True,
                    "responseStatus": "accepted",
                    "self": True,
                },
                {"email": ACCOUNT, "responseStatus": "needsAction"},
            ],
        }
        self.w.cust_events[eid] = organizer
        attendee_copy = {
            **copy.deepcopy(organizer),
            "organizer": {"email": REAL},
            "attendees": [
                {"email": REAL, "organizer": True, "responseStatus": "accepted"},
                {"email": ACCOUNT, "responseStatus": "needsAction", "self": True},
            ],
            "sequence": 0,
            "updated": self.w.biz._updated(),
        }
        self.w.google.calendar.put_event(attendee_copy)
        self.w.biz.import_message(
            self.w.google_mail(
                f"Invitation: {resource['summary']} @ Sun ({ACCOUNT})",
                organizer["iCalUID"],
                "REQUEST",
            ),
            ["INBOX"],
            None,
        )
        return copy.deepcopy(organizer)

    def get_event(self, event_id: str) -> Optional[dict]:
        return copy.deepcopy(self.w.cust_events.get(event_id))

    def respond(self, event_id: str, me: str, status: str) -> dict:
        raise AssertionError("the customer organizes; it does not respond")

    def cancel(self, event_id: str, notify: bool) -> None:
        ev = self.w.cust_events[event_id]
        if ev["status"] == "cancelled":
            return
        ev["status"] = "cancelled"
        self.w.biz.delete_event(event_id)
        if notify:
            self.w.biz.import_message(
                self.w.google_mail(
                    f"Canceled event: {ev['summary']} @ Sun ({ACCOUNT})",
                    ev["iCalUID"],
                    "CANCEL",
                ),
                ["INBOX"],
                None,
            )

    def trash(self, msg_id: str) -> None:
        self.w.cust_mail[msg_id]["labels"] = ["TRASH"]


@pytest.fixture()
def world(tmp_path, monkeypatch):
    h, evidence = tmp_path / "home", tmp_path / "evidence"
    h.mkdir()
    with FakeGoogleServer(email=ACCOUNT) as google:
        _save_creds(google, "accept", h)
        env = {
            "OLO_ACCEPTANCE_HOME": str(h),
            "OLO_ACCEPTANCE_ACCOUNT": ACCOUNT,
            "OLO_ACCEPTANCE_CONFIRM": ACCOUNT,
            "OLO_ACCEPTANCE_CUSTOMER": REAL,
            "OLO_ACCEPTANCE_EVIDENCE": str(evidence),
            "OLO_ACCEPTANCE_RUN": RUN,
        }
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setenv("HERMES_HOME", str(h))
        pf = guard.run_preflight(env)
        assert pf.ok, pf.refusals
        run.sync(pf, max_requests=200, limit=5, run=RUN)  # bootstrap
        w = World(google)
        biz = ca.Counted(Business(w), 12, 150)
        cust = ca.Counted(Customer(w), 12, 150)
        pair = ca.Pair(
            RUN,
            ACCOUNT,
            REAL,
            biz,
            cust,
            {"run": RUN},
            evidence / f"cross_account_{RUN}.json",
            now=lambda: T0,
            sleep=lambda _s: None,
        )
        yield pf, pair, evidence


def _sync_and_link(pf, label: str) -> dict:
    run.sync(pf, max_requests=200, limit=20, run=RUN)
    return run.record_linkage(pf, label, run=RUN)


def test_three_rounds_pass_calendar_for_real_and_gmail_formatting_only_as_simulated(
    world,
) -> None:
    pf, pair, evidence = world
    ca.check_identities(RUN, ACCOUNT, REAL, pair.biz, pair.cust)

    r1 = ca.round1(pair)
    assert r1["observed"]["business_copy"] == {"C4": "needsAction", "L1": "needsAction"}
    assert r1["observed"]["organizer_self_on_business_copy"] == {
        "C4": False,
        "L1": False,
    }
    assert r1["observed"]["same_ical_uid_on_both_calendars"] == {"C4": True, "L1": True}
    link1 = _sync_and_link(pf, "round1")
    assert link1["problems"] == []
    for tag in ("C4", "L1"):  # received, unanswered: no commitment yet
        assert [v["outcome"] for v in link1["meetings"][tag]["revisions"]] == [
            "no_commitment"
        ]
        assert link1["meetings"][tag]["commitments"] == []

    with pytest.raises(af.AcceptanceSeedError, match="needs round2"):
        ca.round3(pair)  # rounds never skip ahead
    r2 = ca.round2(pair)
    assert r2["observed"]["C4"] == {
        "business_copy": "accepted",
        "organizer_copy": "accepted",
    }
    link2 = _sync_and_link(pf, "round2")
    assert link2["problems"] == []
    c4, l1 = link2["meetings"]["C4"], link2["meetings"]["L1"]
    assert len(c4["commitments"]) == len(l1["commitments"]) == 1
    assert c4["commitments"] != l1["commitments"]  # two meetings, two commitments
    assert set(l1["invitation_email_uid_links"].values()) == set(l1["commitments"])
    assert len(link2["customer_contacts"]) == 1

    r3 = ca.round3(pair)
    assert r3["observed"]["C4"]["organizer_copy"] == "declined"
    assert r3["observed"]["L1"]["business_copy_status"] == "cancelled"
    assert r3["observed"]["L1"]["cancellation_message_id_domain"] == "google.com"
    link3 = _sync_and_link(pf, "round3")
    assert link3["problems"] == []
    assert list(link3["meetings"]["L1"]["states"].values()) == ["cancelled"]

    for sid in ("G1", "G4", "C4", "L1", "L3"):
        run.record_action(pf, sid, "cross-account API", by="api-identity", run=RUN)
    code = run.check(pf, {"G1", "G4", "C4", "L1", "L3"}, "A", run=RUN)
    report = json.loads(run.results_path(evidence, RUN).read_text(encoding="utf-8"))
    out = {o["id"]: o for o in report["outcomes"]}
    for sid in ("C4", "L1", "L3"):
        assert out[sid]["status"] == "passed", out[sid]
        assert out[sid]["details"]["provenance"]["genuine"]
    for sid in ("G1", "G4"):  # genuine delivery, constructed formatting
        assert out[sid]["status"] == "passed_simulated", out[sid]
        assert out[sid]["details"]["provenance"]["genuine"]
        assert "constructed" in out[sid]["details"]["client_formatting"]
    assert (report["verdict"], code) == ("accepted_within_scope", 4)

    done = ca.cleanup(pair)
    assert done["messages"]["business"]["trashed"] > 0
    assert done["messages"]["customer"]["trashed"] > 0
    assert done["events_deleted"] == ["C4"]  # L1 was already cancelled in round 3
    state = json.loads(
        (evidence / f"cross_account_{RUN}.json").read_text(encoding="utf-8")
    )
    assert REAL not in json.dumps(state) and ACCOUNT not in json.dumps(state)


def test_the_driver_never_writes_seeder_markers(world) -> None:
    _, pair, _ = world
    ca.round1(pair)
    w = pair.biz._api.w
    for raw in [m["raw"] for m in w.cust_mail.values()] + list(w.biz._raw.values()):
        msg = email.message_from_bytes(raw)
        assert not (msg["Message-ID"] or "").endswith(f"@{af.SEED_DOMAIN}>")
        assert msg[af.RUN_HEADER] is None
    assert not any(
        e.startswith("oloacc") for e in pair.state["created"]["events"].values()
    )


def _copies(pair, subject: str, sender: str) -> dict:
    """How many copies of one message each mailbox holds, Trash included."""
    w = pair.biz._api.w
    out = {"business": 0, "customer": 0}
    for role, raws in (
        ("business", list(w.biz._raw.values())),
        ("customer", [m["raw"] for m in w.cust_mail.values()]),
    ):
        for raw in raws:
            msg = email.message_from_bytes(raw)
            if msg["Subject"] == subject and sender in (msg["From"] or ""):
                out[role] += 1
    return out


G1 = af.tagged("G1", RUN, "order question")
G4 = af.tagged("G4", RUN, "attachment")


class GmailList:
    """messages.list as Gmail documents it: Spam and Trash are left out unless
    ``includeSpamTrash`` is set, and ``-in:trash`` in the query leaves Trash out."""

    def __init__(self, mail: dict[str, list[str]]) -> None:
        self.mail = mail

    def __call__(self, method: str, url: str, body, content_type: str) -> dict:
        parts = urllib.parse.urlsplit(url)
        params = dict(urllib.parse.parse_qsl(parts.query))
        assert (method, parts.path.rsplit("/", 1)[-1]) == ("GET", "messages")
        spam_trash = params.get("includeSpamTrash") == "true"
        no_trash = "-in:trash" in params.get("q", "")
        return {
            "messages": [
                {"id": i}
                for i, labels in self.mail.items()
                if (spam_trash or not {"SPAM", "TRASH"} & set(labels))
                and not (no_trash and "TRASH" in labels)
            ]
        }


def test_the_driver_searches_spam_but_not_trash_through_the_gmail_api() -> None:
    api = ca.GoogleAccount(
        "token",
        request=GmailList(
            {"inbox": ["INBOX"], "spam": ["SPAM", "UNREAD"], "trash": ["TRASH"]}
        ),
    )
    assert sorted(api.search(f'"{RUN}"')) == ["inbox", "spam"]
    assert sorted(api.search(f'"{RUN}"', trash=True)) == ["inbox", "spam", "trash"]


def test_mail_google_files_in_spam_is_found_and_recorded_as_spam(world) -> None:
    _, pair, _ = world
    pair.biz._api.w.customer_files = ["SPAM", "UNREAD"]
    r1 = ca.round1(pair)
    labels = r1["observed"]["delivery_labels"]
    assert "SPAM" in labels["G1 at the customer"]
    assert "INBOX" not in labels["G1 at the customer"]  # never reported as Inbox
    assert "SPAM" in labels["G1 answer at the customer"]
    assert "INBOX" in labels["G1 reply at the business"]
    assert r1["observed"]["business_spam"] == []
    assert _copies(pair, G1, ACCOUNT) == {"business": 1, "customer": 1}


def test_cleanup_reaches_spam_and_a_second_cleanup_writes_nothing(world) -> None:
    _, pair, _ = world
    pair.biz._api.w.customer_files = ["SPAM", "UNREAD"]
    ca.round1(pair)
    writes = pair.cust.writes + pair.biz.writes
    dry = ca.cleanup(pair, dry_run=True)
    assert dry["messages"]["customer"]["folders"]["spam"] == 2  # G1 and the answer
    assert dry["events_to_delete"] == ["C4", "L1"]
    assert pair.cust.writes + pair.biz.writes == writes  # a dry run writes nothing
    assert "cleanup" not in pair.state["rounds"]

    done = ca.cleanup(pair)
    assert (
        done["messages"]["customer"]["trashed"]
        == dry["messages"]["customer"]["would_trash"]
    )
    assert done["events_deleted"] == ["C4", "L1"]
    w = pair.biz._api.w
    assert all(m["labels"] == ["TRASH"] for m in w.cust_mail.values())

    writes = pair.cust.writes + pair.biz.writes
    again = ca.cleanup(pair)
    assert pair.cust.writes + pair.biz.writes == writes
    for role in ("business", "customer"):
        m = again["messages"][role]
        assert m["trashed"] == 0 and m["already_in_trash"] == m["found"] > 0


def test_a_round1_stopped_by_a_refusal_resumes_without_resending(world) -> None:
    _, pair, _ = world
    invite = pair.cust._api.invite
    pair.cust._api.invite = lambda resource: (_ for _ in ()).throw(
        af.ApiError(403, "forbidden")
    )
    with pytest.raises(af.ApiError):
        ca.round1(pair)
    steps = pair.state["steps"]
    assert [s for s, e in steps.items() if e["state"] == "done"] == [
        "G1",
        "G1 reply",
        "G1 answer",
        "G4",
    ]
    assert "C4 invite" not in steps  # Google refused it, so nothing is pending
    pair.cust._api.invite = invite
    r1 = ca.round1(pair)
    assert r1["resumed_after"] == ["G1", "G1 answer", "G1 reply", "G4"]
    assert _copies(pair, G1, ACCOUNT) == {"business": 1, "customer": 1}
    assert _copies(pair, "Re: " + G1, REAL) == {"business": 1, "customer": 1}
    assert _copies(pair, G4, REAL) == {"business": 1, "customer": 1}
    assert sorted(pair.state["created"]["events"]) == ["C4", "L1"]


def test_a_send_whose_outcome_never_came_back_is_adopted_not_repeated(world) -> None:
    _, pair, _ = world
    send = pair.cust._api.send

    def lost(raw, thread):  # Gmail accepted it; the response was lost
        send(raw, thread)
        raise TimeoutError("read timed out")

    pair.cust._api.send = lost
    with pytest.raises(TimeoutError):
        ca.round1(pair)
    assert pair.state["steps"]["G1 reply"]["state"] == "started"
    pair.cust._api.send = send
    ca.round1(pair)
    assert pair.state["steps"]["G1 reply"]["settled"] == "adopted the sender's copy"
    assert _copies(pair, "Re: " + G1, REAL) == {"business": 1, "customer": 1}


def test_an_invitation_whose_outcome_never_came_back_stops_the_resume(world) -> None:
    _, pair, _ = world
    invite = pair.cust._api.invite

    def lost(resource):
        invite(resource)
        raise TimeoutError("read timed out")

    pair.cust._api.invite = lost
    with pytest.raises(TimeoutError):
        ca.round1(pair)
    pair.cust._api.invite = invite
    with pytest.raises(af.AcceptanceSeedError, match="outcome is unknown"):
        ca.round1(pair)
    assert len(pair.biz._api.w.cust_events) == 1  # never invited twice


def _legacy_g1(pair, *, saved: datetime, subject: str = G1) -> str:
    """The state an earlier driver left: G1 sent and recorded, nothing after it."""
    sent = pair.biz.send(
        ca._mail(RUN, ACCOUNT, REAL, subject, "Your order 4471 ships on Friday."), None
    )
    pair.state = {
        "run": RUN,
        "created": {"business": [sent["id"]], "customer": [], "events": {}},
    }
    pair.save()
    os.utime(pair.path, (saved.timestamp(), saved.timestamp()))
    return sent["id"]


def test_the_recorded_g1_is_verified_and_resumed_never_resent(world) -> None:
    _, pair, _ = world
    pair.biz._api.w.customer_files = ["SPAM", "UNREAD"]
    g1 = _legacy_g1(pair, saved=T0 - timedelta(hours=1))
    r1 = ca.round1(pair)
    assert pair.state["steps"]["G1"] == {"state": "done", "id": g1}
    assert r1["resumed_after"] == ["G1"]
    assert "never sent" in pair.state["settled"]["G1 reply"]
    assert "SPAM" in r1["observed"]["delivery_labels"]["G1 at the customer"]
    assert _copies(pair, G1, ACCOUNT) == {"business": 1, "customer": 1}
    assert _copies(pair, "Re: " + G1, REAL) == {"business": 1, "customer": 1}


def test_a_resume_stops_while_the_next_write_could_still_be_settling(world) -> None:
    _, pair, _ = world
    _legacy_g1(pair, saved=T0 - timedelta(minutes=1))
    with pytest.raises(af.AcceptanceSeedError, match="Gmail has no copy yet"):
        ca.round1(pair)
    assert _copies(pair, "Re: " + G1, REAL) == {"business": 0, "customer": 0}


def test_a_recorded_g1_that_does_not_match_stops_the_resume(world) -> None:
    _, pair, _ = world
    _legacy_g1(pair, saved=T0 - timedelta(hours=1), subject=G1 + " (edited)")
    with pytest.raises(
        af.AcceptanceSeedError, match=r"does not match the journal \(subject\)"
    ):
        ca.round1(pair)
    assert _copies(pair, G1, ACCOUNT) == {"business": 0, "customer": 0}  # not resent


@pytest.mark.parametrize(
    "business, customer, biz_profile, cust_profile, why",
    [
        (
            ACCOUNT,
            "customer@olo-seed.example.com",
            ACCOUNT,
            "customer@olo-seed.example.com",
            "real address",
        ),
        (REAL, REAL, REAL, REAL, "second account"),
        (ACCOUNT, REAL, ACCOUNT, "someone.else@customer-mail.org", "customer token"),
        (ACCOUNT, REAL, REAL, REAL, "business token"),
    ],
)
def test_identities_are_checked_before_anything_is_written(
    business, customer, biz_profile, cust_profile, why
) -> None:
    class Profile:
        def __init__(self, address: str) -> None:
            self.address = address

        def profile_email(self) -> str:
            return self.address

    with pytest.raises(af.AcceptanceSeedError, match=why):
        ca.check_identities(
            RUN, business, customer, Profile(biz_profile), Profile(cust_profile)
        )
