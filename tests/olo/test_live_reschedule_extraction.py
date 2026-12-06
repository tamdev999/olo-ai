"""The live December 15 → December 17 reschedule (EXTRACTION_ACTIVATION.md §7.5).

A verified customer with a confirmed calendar appointment emailed: *"I have
an appointment with you on Tuesday, December 15, 2026 at 10:00 AM. Could we
move it to Thursday, December 17, 2026 at the same time, 10:00 AM?"*.  The
model answered correctly but quoted only the second sentence, and the
verifier (rightly) refused a prior date absent from the quote.  The prompt
never told the model that rule; extraction version 4 does.

The appointment comes from the real Calendar path (GcalAdapter against the
fake Google API); the email goes through the real Gmail commitment stage
into the same olo.db, with the model's answer scripted per message.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from olo import extractor
from olo.adapters.gmail_full import build_email_content_signal
from olo.agent_context import customer_brief
from olo.ledger import get_all_versions, get_current_state
from olo import requeue
from olo.store import connect
from tests.olo.test_calendar_commitments import ALICE, calendar, event
from tests.olo.test_s5_pipeline import SOURCE, Pipeline, _raw, answer

pytestmark = pytest.mark.not_integration

APPOINTMENT = "joeapt"
CURRENT = "I have an appointment with you on Tuesday, December 15, 2026 at 10:00 AM."
REQUEST = "Could we move it to Thursday, December 17, 2026 at the same time, 10:00 AM?"
LIVE_BODY = f"Hi, {CURRENT} {REQUEST} Thanks, Joe"
BOTH = f"{CURRENT} {REQUEST}"


def email(msg_id: str, body: str, *, subject="Reschedule my December 15 appointment"):
    raw = _raw(msg_id, sent=False, body=body, day=5, to=f"Joe <{ALICE}>", subject=subject,
               thread=msg_id)
    raw["internalDate"] = str(int(datetime(2026, 12, 5, 0, 12, 13, tzinfo=UTC).timestamp() * 1000))
    return build_email_content_signal(SOURCE, raw, "1")


def key(body: str) -> str:
    """The fragment the scripted model recognises a message by."""
    return body.splitlines()[0][:40]


def request(passage: str, *, proposed="2026-12-17", prior="2026-12-15", action="request_change",
            confirmed=None) -> str:
    return answer(action, passage, event_type="meeting", proposed=proposed, prior=prior,
                  confirmed=confirmed, confidence=0.95)


class Business:
    """The appointment on the business calendar, then the customer's mail."""

    def __init__(self, cal, tmp_path) -> None:
        cal.put(event(APPOINTMENT, "2026-12-15", updated="2026-12-04T23:43:05.037Z",
                      guests=((ALICE, "needsAction"),), summary="Joe Apt"))
        cal.run()
        self.cal = cal
        self.appointment = cal.commitment(APPOINTMENT)
        self.mail = Pipeline(tmp_path, routes={})
        assert self.mail.db == cal.db                    # one business, one olo.db

    def receive(self, msg_id: str, body: str, reply: str, **kw):
        self.mail.model.routes[key(body)] = reply
        result = self.mail.run(email(msg_id, body, **kw), projection=False)
        assert result.status in ("succeeded", "partial"), result.error
        return self.mail.resolution()[f"c:{msg_id}"]

    def versions(self) -> list[tuple]:
        return [(v["actor_role"], v["action"], v["confirmed_date"], v["prior_confirmed_date"],
                 v["proposed_date"], bool(v["is_confirmed"]))
                for v in self.mail.versions(self.appointment)]

    def brief(self) -> dict:
        conn = connect(self.cal.db)
        try:
            return customer_brief(conn, ALICE)
        finally:
            conn.close()


@pytest.fixture()
def biz(tmp_path):
    with calendar(tmp_path) as cal:
        yield Business(cal, tmp_path)


CONFIRMED_15 = ("business", "commit", "2026-12-15", None, None, True)
PENDING_17 = ("customer", "request_change", None, "2026-12-15", "2026-12-17", False)


def test_the_prompt_states_the_passage_rule_the_verifier_enforces() -> None:
    """The live defect: the verifier requires every returned date in the
    quote, the prompt asked only for "a quote that supports this"."""
    rules = extractor._PROMPT_TEMPLATE.split("Field rules:")[1]
    passage_rule = rules.split("supporting_passage")[1].split("confidence")[0]
    assert "every date you return" in passage_rule
    assert "consecutive sentences" in passage_rule and "never a quoted" in passage_rule
    assert int(extractor.EXTRACTION_VERSION) >= 4     # no version-3 cached answer is reused


def test_the_live_email_becomes_a_pending_request_on_the_confirmed_appointment(biz) -> None:
    row = biz.receive("r1", LIVE_BODY, request(BOTH))
    assert (row["commitment_outcome"], row["commitment_id"]) == ("applied", biz.appointment)
    assert biz.versions() == [CONFIRMED_15, PENDING_17]
    state = get_current_state(connect(biz.cal.db), biz.appointment)
    assert (state["status"], state["scheduled_date"], state["pending_proposed_date"]) == (
        "scheduled", "2026-12-15", "2026-12-17")
    # olo_customer_context shows both, the request never as confirmed.
    [current] = biz.brief()["current"]
    assert (current["commitment_id"], current["date"]) == (biz.appointment, "2026-12-15")
    assert current["pending_request"]["date"] == "2026-12-17"
    assert current["pending_request"]["by"] == "customer"
    assert current["pending_request"]["confirmed"] is False


def test_the_answer_quoting_one_sentence_is_still_rejected(biz) -> None:
    row = biz.receive("r1", LIVE_BODY, request(REQUEST))
    assert row["commitment_outcome"] == "rejected"
    assert "prior_confirmed_date=2026-12-15 is not stated" in row["commitment_reason"]
    assert biz.versions() == [CONFIRMED_15]
    brief = biz.brief()
    assert brief["current"][0].get("pending_request") is None
    [waiting] = brief["awaiting_review"]["items"]
    assert (waiting["subject"], waiting["outcome"], waiting["verified"]) == (
        "Reschedule my December 15 appointment", "rejected", False)


@pytest.mark.parametrize("body, reply", [
    ("Great, we're confirmed for Thursday, December 17, 2026 at 10:00 AM instead.",
     request("we're confirmed for Thursday, December 17, 2026 at 10:00 AM", action="confirm_change",
             confirmed="2026-12-17", proposed=None, prior=None)),
    ("I confirm my appointment on Thursday, December 17, 2026 at 10:00 AM.",
     request("I confirm my appointment on Thursday, December 17, 2026 at 10:00 AM",
             action="commit", confirmed="2026-12-17", proposed=None, prior=None)),
])
def test_no_customer_email_confirms_the_reschedule(biz, body, reply) -> None:
    row = biz.receive("r1", body, reply)
    assert row["commitment_status"] == "unresolved"
    assert biz.versions() == [CONFIRMED_15]


@pytest.mark.parametrize("body, reply, why", [
    (LIVE_BODY, request(BOTH, proposed="2026-12-18"), "not stated"),           # invented
    ("Could we move my December 15, 2026 appointment to later that week?",
     request("Could we move my December 15, 2026 appointment to later that week"),
     "not stated"),                                                             # missing
    ("I have an appointment on Tuesday, December 15, 2026. Could we move it to Thursday, "
     "December 17, 2026 or Friday, December 18, 2026?",
     request("I have an appointment on Tuesday, December 15, 2026. Could we move it to "
             "Thursday, December 17, 2026 or Friday, December 18, 2026?"),
     "alternative"),                                                            # ambiguous
])
def test_invented_missing_and_ambiguous_dates_are_rejected(biz, body, reply, why) -> None:
    row = biz.receive("r1", body, reply)
    assert row["commitment_outcome"] == "rejected" and why in row["commitment_reason"]
    assert biz.versions() == [CONFIRMED_15]


def test_a_quoted_earlier_message_is_no_evidence(biz) -> None:
    body = ("Sounds good, thanks.\n\n"
            "On Fri, Dec 4, 2026 at 6:00 PM Owner <owner@biz.example> wrote:\n"
            f"> {CURRENT}\n> {REQUEST}\n")
    row = biz.receive("r1", body, request(REQUEST, prior=None))
    assert row["commitment_outcome"] == "rejected" and "quoted" in row["commitment_reason"]
    assert biz.versions() == [CONFIRMED_15]


# ── Re-evaluating the one rejected live email ─────────────────────────────────

def _rejected_under_version_3(biz, monkeypatch, msg_id="r1") -> str:
    """The live history: version 3, the answer quoting one sentence."""
    with monkeypatch.context() as v3:
        v3.setattr(extractor, "EXTRACTION_VERSION", "3")
        row = biz.receive(msg_id, LIVE_BODY, request(REQUEST))
    assert row["commitment_outcome"] == "rejected"
    biz.mail.model.routes[key(LIVE_BODY)] = request(BOTH)    # version 4's answer
    return f"c:{msg_id}"


def _audit(biz) -> list[dict]:
    conn = connect(biz.cal.db)
    try:
        return [json.loads(r[0]) for r in conn.execute(
            "SELECT detail FROM audit_events WHERE action='extraction.rejected_requeued'")]
    finally:
        conn.close()


def test_the_rejected_live_email_is_re_evaluated_once_and_applied(biz, monkeypatch) -> None:
    sid = _rejected_under_version_3(biz, monkeypatch)
    conn = connect(biz.cal.db)
    payload_before = conn.execute("SELECT payload FROM signals WHERE external_id=?",
                                  (sid,)).fetchone()[0]
    previous = requeue.requeue_rejected(conn, sid, "2026-12-05T01:00:00Z", actor="olo_hs")
    conn.close()
    assert previous["commitment_outcome"] == "rejected"
    calls = len(biz.mail.model.calls)

    biz.mail.run(projection=False)
    row = biz.mail.resolution()[sid]
    assert (row["commitment_outcome"], row["commitment_id"]) == ("applied", biz.appointment)
    assert biz.versions() == [CONFIRMED_15, PENDING_17]
    assert len(biz.mail.model.calls) == calls + 1          # one fresh call, version 4
    # The original email and the rejection's record are kept.
    conn = connect(biz.cal.db)
    assert conn.execute("SELECT payload FROM signals WHERE external_id=?",
                        (sid,)).fetchone()[0] == payload_before
    conn.close()
    [audit] = _audit(biz)
    assert audit["extraction_version"] == extractor.EXTRACTION_VERSION
    assert "prior_confirmed_date=2026-12-15 is not stated" in audit["previous"]["commitment_reason"]

    # Twice is refused, and a later run writes nothing more.
    conn = connect(biz.cal.db)
    with pytest.raises(ValueError, match="not a rejected extraction"):
        requeue.requeue_rejected(conn, sid, "2026-12-05T01:05:00Z", actor="olo_hs")
    conn.close()
    biz.mail.run(projection=False)
    assert biz.versions() == [CONFIRMED_15, PENDING_17] and len(_audit(biz)) == 1


def test_a_replay_rejected_again_cannot_be_re_queued_under_the_same_version(biz, monkeypatch):
    sid = _rejected_under_version_3(biz, monkeypatch)
    biz.mail.model.routes[key(LIVE_BODY)] = request(REQUEST)   # the model repeats its quote
    conn = connect(biz.cal.db)
    requeue.requeue_rejected(conn, sid, "2026-12-05T01:00:00Z", actor="olo_hs")
    conn.close()
    biz.mail.run(projection=False)
    assert biz.mail.resolution()[sid]["commitment_outcome"] == "rejected"
    conn = connect(biz.cal.db)
    with pytest.raises(ValueError, match=f"already re-queued under extraction version {extractor.EXTRACTION_VERSION}"):
        requeue.requeue_rejected(conn, sid, "2026-12-05T01:05:00Z", actor="olo_hs")
    conn.close()
    assert biz.versions() == [CONFIRMED_15]


def test_a_crash_during_the_replay_never_duplicates_the_request(biz, monkeypatch) -> None:
    sid = _rejected_under_version_3(biz, monkeypatch)
    conn = connect(biz.cal.db)
    requeue.requeue_rejected(conn, sid, "2026-12-05T01:00:00Z", actor="olo_hs")
    conn.close()
    calls = len(biz.mail.model.calls)

    def crash(point: str) -> None:
        if point == "before_commitment_commit":
            raise RuntimeError("killed")
    with pytest.raises(RuntimeError, match="killed"):
        biz.mail.run(projection=False, _fault=crash)
    assert biz.mail.resolution()[sid]["commitment_status"] == "pending"
    assert biz.versions() == [CONFIRMED_15]
    biz.mail.run(projection=False)
    biz.mail.run(projection=False)
    assert biz.versions() == [CONFIRMED_15, PENDING_17]
    assert len(biz.mail.model.calls) == calls + 1          # the retry is a cache hit


def test_only_the_named_rejected_signal_is_re_queued(biz, monkeypatch) -> None:
    sid = _rejected_under_version_3(biz, monkeypatch)
    # Another rejected message (as order 4471's are) stays exactly as it is.
    other = biz.receive("r2", "Please move it to sometime next week.",
                        request("Please move it to sometime next week"))
    assert other["commitment_outcome"] == "rejected"
    conn = connect(biz.cal.db)
    [(cal_signal,)] = conn.execute(
        "SELECT external_id FROM signals WHERE kind='calendar.event.changed'").fetchall()
    for bad, why in [("c:nope", "names 0 signals"), (cal_signal, "not a message"),
                     ("r1", "names 0 signals")]:
        with pytest.raises(ValueError, match=why):
            requeue.requeue_rejected(conn, bad, "2026-12-05T01:00:00Z", actor="olo_hs")
    requeue.requeue_rejected(conn, sid, "2026-12-05T01:00:00Z", actor="olo_hs")
    conn.close()
    biz.mail.run(projection=False)
    after = biz.mail.resolution()
    assert after["c:r2"] == other
    assert after[sid]["commitment_outcome"] == "applied"
