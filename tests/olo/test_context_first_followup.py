"""The context-first agent before cutover: what the operator sees, the customer's answer to a
clarification, and a customer with more than one appointment.

- The operator approves exact bytes: the move, and the reply with Olo's dates written in, shown
  verbatim; beside them, not approved, the customer's email as the ledger holds it, the
  agent's basis and rationale and the critic's verdict.  What is sent is what was shown.
- A clarification is the executor's request (its approved body and the note beside it), sent by
  Olo once approved: the customer gets exactly the bytes shown, once.  The run store only
  indexes it.  The customer's answer starts a run that sees the slots offered, finds
  them again (offered is never held) and proposes through the same checks.  An offer the
  operator never sent, an expired one, or one for an appointment that changed since, is not
  shown; a slot taken since is not listed and the old run's handle is refused.
- A request naming no appointment, from a customer with two, is never recorded on either
  (test_context_first_which: the agent may ask which).  A run on one of two appointments can
  name both by handle (Olo writes their dates) and moves only its own.

The model's choices are scripted (tests/olo/test_context_first_tools.Agent); the ledger,
executor, Calendar writer and sender are real, against the fakes.
"""

from __future__ import annotations

import email
import email.policy
import json

import pytest

from olo.context_first import runs, tools
from olo.executor import operator, store
from tests.olo.test_agent_trigger import Rig, _looked, _stream
from tests.olo.test_calendar_commitments import ALICE, event
from tests.olo.test_calendar_move_executor import (
    AGENT,
    BIZ,
    OPERATOR,
    PASS,
    SUBJECT,
    _ingested,
)
from tests.olo.test_context_first_executor import DAY_AFTER
from tests.olo.test_context_first_tools import CONFIRM, WED_3, Agent, _critic, _pair_hash
from tests.olo.test_live_reschedule_extraction import request
from tests.olo.test_m4_period_reschedule import _busy, _monday_9, worlds  # the fixture
from tests.olo.test_reschedule_executor import _sent

pytestmark = pytest.mark.platforms("linux")

THU_3 = "Thursday, December 17, 2026, 3:00 PM - 4:00 PM"
ASK = "Would {{offer_1}} or {{offer_2}} suit you? Best, the team"
ANSWER_ID = "18c0ffee0000b001"


def _review(world, rid: str) -> dict:
    return world.call({"op": "status", "request_id": rid})  # the operator's socket


def _shown(world, rid: str, capsys) -> str:
    capsys.readouterr()
    operator.show(_review(world, rid))
    return capsys.readouterr().out


def _clarify(a: Agent) -> str:
    """Run 1: the agent asks, offering Wednesday and Thursday at 3 PM."""
    a(tools.CONTEXT)
    out = a(tools.SUBMIT, actions=[{"type": "gmail.reply", "args": {
        "thread": "thread_h1", "subject": SUBJECT, "offers": [a.slot(WED_3), a.slot(THU_3)],
        "body": ASK}}], basis=[{"claim": "they asked for the day after", "source": "message",
                                "quote": "the day after"}], rationale="Two readings.")
    assert out["status"] == "proposed", out
    return out["request_id"]


def _sent_by_olo(world, rid: str, subject: str = SUBJECT) -> None:
    """The operator approves the clarification and Olo sends it, as the confirmation of a move
    is sent: the approved bytes, once, in the customer's thread."""
    store.enroll(world.ex.db, BIZ, "mail", PASS, uid=OPERATOR,
                 reach=frozenset({"gmail.send"}))
    row = store.get(world.ex.db, rid)
    reply = json.loads(row["action_json"])["reply"]  # the customer's email is in the mailbox
    world.gmail.add_thread(reply["thread_id"], subject, reply["in_reply_to"])
    ok = world.approve({"request_id": rid, "action_hash": row["action_hash"]}, "mail")
    assert ok["ok"], ok
    done = world.execute(rid)
    assert done["ok"], done
    assert store.get(world.ex.db, rid)["state"] == "executed"


def _answers(world, words: str, msg: str = ANSWER_ID, subject: str = "") -> None:
    """The customer's next email, recorded by ingestion as their request on the appointment."""
    row = world.biz.receive(msg, f"Hi, {words} Thanks, Joe",
                            request(words, proposed=None, prior=None),
                            **({"subject": subject} if subject else {}))
    assert row["commitment_outcome"] == "applied", row


def _move(b: Agent, slot: str, quote: str) -> dict:
    return b(tools.SUBMIT, actions=[
        {"type": "calendar.move_event", "args": {"appointment": "appt_h1", "slot": slot}},
        {"type": "gmail.reply", "args": {"thread": "thread_h1", "subject": SUBJECT,
                                         "body": CONFIRM}}],
        basis=[{"claim": "they chose it", "source": "message", "quote": quote}],
        rationale="They picked one of the offered slots.")


@pytest.fixture()
def world(worlds):
    return worlds(asked=DAY_AFTER)


# ── what the operator sees ──────────────────────────────────────────────────


def test_the_operator_sees_the_evidence_beside_the_exact_bytes_and_those_are_sent(
    world, tmp_path, capsys
) -> None:
    a = Agent(world, tmp_path, critic=_critic(
        {"contradiction": False, "customer_words": "", "why": "the day after, same time"}))
    a(tools.CONTEXT)
    out = a.submit(a.slot(WED_3))
    assert out["status"] == "proposed", out
    shown = _shown(world, out["request_id"], capsys)
    move = store.get(world.ex.db, out["request_id"])
    reply_id = json.loads(move["action_json"])["confirmation"]
    body = json.loads(store.get(world.ex.db, reply_id)["action_json"])["body"]
    assert "{{" not in body and f"is now {WED_3}." in body
    assert "  | " + body in shown  # the reply, verbatim, with Olo's dates written in
    evidence = shown.split("WHY THE AGENT PROPOSES IT", 1)[1]
    assert "> Hi, " in evidence and "the day after" in evidence  # the ledger's copy
    assert "their words 'the day after'" in evidence
    assert "Second reading  no contradiction found: the day after, same time" in evidence
    assert shown.index("WHY THE AGENT PROPOSES IT") < shown.index("Approval    ")
    # Approved, moved and confirmed: the customer gets exactly the bytes shown.
    assert world.approve_both({"request_id": out["request_id"],
                               "approval_hash": _pair_hash(world, move, reply_id)})["ok"]
    assert world.execute(out["request_id"])["ok"]
    _ingested(world, "2026-12-16", **_monday_9("2026-12-16", 15))
    assert world.step()["ok"]
    [sent] = _sent(world)
    message = email.message_from_bytes(sent.raw, policy=email.policy.default)
    assert message.get_body(("plain",)).get_content().rstrip("\r\n") == body


def test_a_contradiction_the_agent_keeps_is_flagged_to_the_operator(world, tmp_path,
                                                                    capsys) -> None:
    a = Agent(world, tmp_path, critic=_critic(
        {"contradiction": True, "customer_words": "the day after", "why": "a day early"}))
    a(tools.CONTEXT)
    assert a.submit(a.slot(WED_3))["status"] == "rejected"  # the one objection comes back
    out = a.submit(a.slot(WED_3))  # the agent keeps it: the operator sees both readings
    assert out["status"] == "proposed", out
    shown = _shown(world, out["request_id"], capsys)
    assert ("Second reading  CONTRADICTS the customer's words 'the day after': a day early"
            "  CHECK BEFORE APPROVING") in shown


def test_a_clarification_shows_its_offers_and_its_dates_written_by_olo(world, tmp_path,
                                                                       capsys) -> None:
    rid = _clarify(Agent(world, tmp_path))
    shown = _shown(world, rid, capsys)
    assert f"  | Would {WED_3} or {THU_3} suit you? Best, the team" in shown
    assert f"Offer 1         {WED_3}" in shown and f"Offer 2         {THU_3}" in shown
    assert "Second reading  DID NOT RUN" in shown  # no critic configured here: said so
    action = json.loads(store.get(world.ex.db, rid)["action_json"])
    assert operator.REPLY_BANNER in shown and f"To          {action['recipient']}" in shown
    assert f"Thread      Gmail thread {action['reply']['thread_id']}" in shown
    _sent_by_olo(world, rid)
    [sent] = _sent(world)
    assert not world.gmail.drafts  # sent by Olo, not left as a draft to edit
    message = email.message_from_bytes(sent.raw, policy=email.policy.default)
    assert message.get_body(("plain",)).get_content().rstrip("\r\n") == (
        f"Would {WED_3} or {THU_3} suit you? Best, the team")
    assert world.execute(rid)["duplicate"] and len(_sent(world)) == 1  # once


# ── the customer answers a clarification ────────────────────────────────────


def test_the_answer_to_a_clarification_reaches_the_agent_with_the_offers(world,
                                                                        tmp_path) -> None:
    rid = _clarify(Agent(world, tmp_path))
    _sent_by_olo(world, rid)
    _answers(world, "yes, Thursday please.")
    rig = Rig(world, tmp_path / "trigger.db")
    rig.agent = lambda r, item: _stream(_looked(item))
    key = f"request:{world.commitment}:gmail:{ANSWER_ID}"
    assert rig.run(context_first=True).outcomes[key] == "no_proposal"  # the agent's turn
    b = Agent(world, tmp_path)  # run 2, the same run store
    context = b(tools.CONTEXT)
    assert "yes, Thursday please." in context["email"]["text"]
    [offer] = context["offered_before"]
    assert offer["slots"] == [WED_3, THU_3] and offer["this_request_is_about_it"]
    out = _move(b, b.slot(THU_3), "Thursday")  # found again: still free
    assert out["status"] == "proposed", out
    assert THU_3 in out["outcome"]


def test_an_offered_slot_taken_since_is_not_listed_and_its_old_handle_is_refused(
    world, tmp_path
) -> None:
    a = Agent(world, tmp_path)
    rid = _clarify(a)
    old = a.slot(THU_3)  # run 1's handle
    _sent_by_olo(world, rid)
    _busy(world, "taken", "17T15:00", "17T16:00")
    _answers(world, "yes, Thursday please.")
    b = Agent(world, tmp_path)
    assert b(tools.CONTEXT)["offered_before"][0]["slots"] == [WED_3, THU_3]
    found = b(tools.FIND, appointment="appt_h1", from_date="2026-12-17", to_date="2026-12-17")
    assert THU_3 not in [s["label"] for s in found["slots"]]
    out = _move(b, old, "Thursday")
    assert out["status"] == "rejected"
    assert f"slot {old!r} is not a slot olo_find_slots listed in this run" in out["problems"]


@pytest.mark.parametrize("what", ["never_sent", "expired", "appointment_changed"])
def test_an_offer_that_cannot_stand_is_not_shown_as_one(world, tmp_path, what) -> None:
    rid = _clarify(Agent(world, tmp_path))
    if what != "never_sent":  # left awaiting the operator: it never reached the customer
        _sent_by_olo(world, rid)
    # The fixture's emails all carry one sent time, so time passing and a change made in
    # between are written as the offer's own record: made 16 days ago, or when the
    # appointment was at an earlier confirmed version.
    with runs.connect(tmp_path / "context_first.db") as conn:
        if what == "expired":
            conn.execute("UPDATE offer_index SET offered_at='2026-11-19T00:00:00+00:00'")
        if what == "appointment_changed":
            conn.execute("UPDATE offer_index SET version = version - 1")
    _answers(world, "yes, Thursday please.")
    offered = Agent(world, tmp_path)(tools.CONTEXT)["offered_before"]
    if what == "appointment_changed":
        assert [o["slots"] for o in offered] == [[]]
        assert offered[0]["note"].startswith("withdrawn")
    else:
        assert offered == []


def test_an_unrelated_answer_cannot_be_cited_as_a_choice(world, tmp_path) -> None:
    rid = _clarify(Agent(world, tmp_path))
    _sent_by_olo(world, rid)
    _answers(world, "thanks! Is there parking near you?")
    b = Agent(world, tmp_path)
    b(tools.CONTEXT)
    out = _move(b, b.slot(THU_3), "Thursday")
    assert out["status"] == "rejected"
    assert any("is not in the customer's email" in p for p in out["problems"])
    handed = b(tools.SUBMIT, actions=[{"type": "operator.handoff", "args": {
        "reason": "they ask about parking, not a slot"}}], basis=[], rationale="")
    assert handed["status"] == "handed_off"


# ── more than one appointment ───────────────────────────────────────────────


def _second_appointment(world) -> None:
    world.cal.put(event("joeapt2", "2026-12-22", updated="2026-12-04T23:50:00.000Z",
                        guests=((ALICE, "needsAction"),), summary="Joe second"))
    world.cal.run()


def test_a_request_naming_neither_of_two_appointments_waits_for_a_person_without_the_flag(
    world, tmp_path
) -> None:
    """The deployed path: recorded on neither, it waits for a person and no agent starts.
    (With the context-first agent it may ask which one: test_context_first_which.)"""
    _second_appointment(world)
    words = "something came up, can we move my appointment?"
    row = world.biz.receive("18c0ffee0000c001", f"Hi, {words} Thanks, Joe",
                            request(words, proposed=None, prior=None))
    assert row["commitment_outcome"] == "ledger_unresolved", row
    rig = Rig(world, tmp_path / "trigger.db")
    rig.agent = lambda r, item: _stream(_looked(item))
    key = "unrecorded:gmail:18c0ffee0000c001"
    assert rig.run().outcomes[key] == "review"
    assert all("18c0ffee0000c001" not in p for p in rig.prompts)


def test_a_run_names_both_appointments_by_handle_and_moves_only_its_own(world,
                                                                       tmp_path) -> None:
    _second_appointment(world)
    a = Agent(world, tmp_path)
    shown = a(tools.CONTEXT)["appointments"]
    assert [(x["appointment"], x["this_request_is_about_it"]) for x in shown] == [
        ("appt_h1", True), ("appt_h2", False)]
    out = a(tools.SUBMIT, actions=[{"type": "gmail.reply", "args": {
        "thread": "thread_h1", "subject": SUBJECT,
        "body": "Do you mean {{appt_h1}} or {{appt_h2}}?"}}],
        basis=[{"claim": "unclear which", "source": "message", "quote": "the day after"}],
        rationale="Two appointments.")
    assert out["status"] == "proposed", out
    body = json.loads(store.get(world.ex.db, out["request_id"])["action_json"])["body"]
    assert body == ("Do you mean Tuesday, December 15, 2026, 3:00 PM or"
                    f" {shown[1]['when']}?")
    b = Agent(world, tmp_path)
    b(tools.CONTEXT)
    other = b(tools.FIND, appointment="appt_h2", from_date="2026-12-28", to_date="2026-12-31")
    assert other["code"] == "ledger_refused"  # the executor lists no slot for it either
    moved = b(tools.SUBMIT, actions=[
        {"type": "calendar.move_event", "args": {"appointment": "appt_h2",
                                                 "slot": b.slot(WED_3)}},
        {"type": "gmail.reply", "args": {"thread": "thread_h1", "subject": SUBJECT,
                                         "body": CONFIRM}}],
        basis=[{"claim": "x", "source": "message", "quote": "the day after"}], rationale="")
    assert moved["status"] == "rejected"
    assert any("acts on the appointment the customer's request is recorded on only" in p
               for p in moved["problems"])


def test_a_placeholder_for_an_appointment_not_read_in_this_run_is_refused(world,
                                                                         tmp_path) -> None:
    a = Agent(world, tmp_path)
    a(tools.CONTEXT)
    out = a(tools.SUBMIT, actions=[{"type": "gmail.reply", "args": {
        "thread": "thread_h1", "subject": SUBJECT, "body": "Is it {{appt_h2}}?"}}],
        basis=[], rationale="")
    assert out["status"] == "rejected"
    assert any("{{appt_h2}}" in p for p in out["problems"])
