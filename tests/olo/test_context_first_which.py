"""A request naming none of a customer's appointments, and a reply Olo sends once approved.

A verified customer with two eligible appointments asks to move "my appointment": the ledger
records the email on neither (never a guess).  With the context-first agent on, the trigger
starts a run bound to that email and to no appointment: the agent sees only that customer's
eligible appointments, cannot look for slots or move anything, and may propose one reply asking
which they mean, naming the appointments by handle (Olo writes the dates).  The executor builds
it from the ledger (the customer's one verified address, their own thread) and checks every
appointment it names is theirs and eligible; the operator sees exactly what is sent; one
approval, and Olo sends those bytes once (a send whose outcome is lost is never repeated).  The
customer's answer naming a date is matched by ingestion to that appointment, and the next run
sees what was asked and moves it through every check.

The model's choices are scripted (tests/olo/test_context_first_tools.Agent); the ledger,
executor, Calendar writer and sender are real, against the fakes.
"""

from __future__ import annotations

import email
import email.policy
import json
import sqlite3
import uuid

import pytest

from olo.context_first import tools
from olo.executor import operator, store
from olo.agent_trigger import Settings
from tests.olo.test_agent_trigger import Rig, _looked, _stream
from tests.olo.test_calendar_move_executor import AGENT, BIZ, OPERATOR, PASS, SUBJECT
from tests.olo.test_context_first_executor import DAY_AFTER
from tests.olo.test_context_first_followup import _second_appointment
from tests.olo.test_context_first_tools import CONFIRM, Agent
from tests.olo.test_live_reschedule_extraction import request
from tests.olo.test_m4_period_reschedule import worlds  # the fixture
from tests.olo.test_reschedule_executor import _sent

pytestmark = pytest.mark.platforms("linux")

VAGUE_ID = "18c0ffee0000c001"
VAGUE = f"gmail:{VAGUE_ID}"
WORDS = "something came up, can we move my appointment?"
ASK = ("Happy to help. Which appointment do you mean: {{appt_h1}} or {{appt_h2}}? Reply with"
       " its date. Best, the team")


@pytest.fixture()
def world(worlds):
    w = worlds(asked=DAY_AFTER)
    _second_appointment(w)
    row = w.biz.receive(VAGUE_ID, f"Hi, {WORDS} Thanks, Joe",
                        request(WORDS, proposed=None, prior=None))
    assert row["commitment_outcome"] == "ledger_unresolved", row
    return w


def _ledger(world) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{world.cal.db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _second(world) -> str:
    with _ledger(world) as conn:
        [cid] = [r[0] for r in conn.execute("SELECT id FROM commitments WHERE id != ?",
                                            (world.commitment,))]
    return cid


def _ask(a: Agent) -> dict:
    a(tools.CONTEXT)
    return a(tools.SUBMIT, actions=[{"type": "gmail.reply", "args": {
        "thread": "thread_h1", "subject": SUBJECT, "body": ASK}}],
        basis=[{"claim": "they did not say which", "source": "message",
                "quote": "move my appointment"}], rationale="Two appointments; ask which.")


def _approve_and_send(world, rid: str) -> dict:
    store.enroll(world.ex.db, BIZ, "mail", PASS, uid=OPERATOR, reach=frozenset({"gmail.send"}))
    row = store.get(world.ex.db, rid)
    reply = json.loads(row["action_json"])["reply"]
    world.gmail.add_thread(reply["thread_id"], SUBJECT, reply["in_reply_to"])
    ok = world.approve({"request_id": rid, "action_hash": row["action_hash"]}, "mail")
    assert ok["ok"], ok
    return world.execute(rid)


# ── the run: only that customer's eligible appointments, only a question ─────


def test_with_the_flag_the_trigger_starts_a_run_on_the_email_and_no_appointment(
    world, tmp_path
) -> None:
    rig = Rig(world, tmp_path / "trigger.db")
    started = []
    rig.agent = lambda r, item: started.append(item) or _stream(_looked(item))
    key = f"unrecorded:{VAGUE}"
    report = rig.run(Settings(runs_per_tick=2), context_first=True)  # and the world's own
    assert report.outcomes.get(key) == "no_proposal", report
    [item] = [i for i in started if i.key == key]
    assert (item.commitment_id, item.source_doc_id, item.route) == ("", VAGUE, "agent")


def test_the_agent_sees_the_two_appointments_and_can_only_ask_which(world, tmp_path) -> None:
    a = Agent(world, tmp_path, unrecorded=VAGUE)
    assert "without saying which one" in a.prompt and WORDS in a.prompt
    context = a(tools.CONTEXT)
    assert context["can_move"] is False and context["request_recorded_on"] is None
    shown = context["appointments"]
    assert [x["appointment"] for x in shown] == ["appt_h1", "appt_h2"]
    assert not any(x["this_request_is_about_it"] for x in shown)
    assert WORDS in context["email"]["text"]
    found = a(tools.FIND, appointment="appt_h1", from_date="2026-12-16", to_date="2026-12-16")
    assert "cannot look for slots" in found["error"]
    one = a(tools.SUBMIT, actions=[{"type": "gmail.reply", "args": {
        "thread": "thread_h1", "subject": SUBJECT, "body": "Is it {{appt_h1}}?"}}],
        basis=[], rationale="")
    assert one["status"] == "rejected"
    assert any("name two or more of the appointments" in p for p in one["problems"])
    assert not world.call({"op": "pending"}, AGENT)["requests"]  # nothing proposed


def test_the_question_names_both_appointments_with_olos_dates_and_olo_sends_it_once(
    world, tmp_path, capsys
) -> None:
    a = Agent(world, tmp_path, unrecorded=VAGUE)
    shown = a(tools.CONTEXT)["appointments"]
    out = _ask(a)
    assert out["status"] == "proposed", out
    rid = out["request_id"]
    action = json.loads(store.get(world.ex.db, rid)["action_json"])
    assert action["operation"] == "gmail.send_reply" and "commitment_id" not in action
    assert action["email"] == VAGUE and set(action["appointments"]) == {
        world.commitment, _second(world)}
    body = (f"Happy to help. Which appointment do you mean: {shown[0]['when']} or"
            f" {shown[1]['when']}? Reply with its date. Best, the team")
    assert action["body"] == body and "{{" not in body
    capsys.readouterr()
    operator.show(world.call({"op": "status", "request_id": rid}))
    view = capsys.readouterr().out
    assert operator.REPLY_BANNER in view and "  | " + body in view
    assert f"To          {action['recipient']}" in view
    assert "recorded on NO appointment" in view and view.count("Asks about") == 2
    assert "unchanged since the proposal" in view and "> Hi, " + WORDS in view
    done = _approve_and_send(world, rid)
    assert done["ok"], done
    [sent] = _sent(world)
    message = email.message_from_bytes(sent.raw, policy=email.policy.default)
    assert message.get_body(("plain",)).get_content().rstrip("\r\n") == body
    assert message["To"] == action["recipient"] and sent.thread_id == action["thread_id"]
    assert message["In-Reply-To"] == action["reply"]["in_reply_to"]
    assert world.execute(rid)["duplicate"] and len(_sent(world)) == 1  # once
    # A second question for the same email, as the ledger stands, is never sent.
    again = _ask(Agent(world, tmp_path, unrecorded=VAGUE))
    assert again["status"] == "rejected", again


def test_the_executor_refuses_a_question_it_cannot_stand_behind(world, tmp_path) -> None:
    first, second = world.commitment, _second(world)
    base = {"op": "propose_clarify_noted", "source_doc_id": VAGUE, "subject": SUBJECT,
            "body": "Which one?", "note": "{}"}
    with _ledger(world) as conn:
        contact = conn.execute("SELECT contact_id FROM commitments WHERE id=?",
                               (first,)).fetchone()[0]
        recorded = conn.execute("SELECT source_doc_id FROM commitment_versions"
                                " WHERE commitment_id=? AND actor_role='customer' LIMIT 1",
                                (first,)).fetchone()
    cases = [
        ({"contact_id": contact, "appointments": [first, str(uuid.uuid4())]}, "eligible"),
        ({"contact_id": "cid_" + "0" * 24, "appointments": [first, second]},
         "not this customer's"),
    ]
    if recorded is not None and recorded[0]:
        cases.append(({"contact_id": contact, "appointments": [first, second],
                       "source_doc_id": recorded[0]}, "not an open unresolved request"))
    for extra, why in cases:
        out = world.call(base | extra, AGENT)
        assert out["code"] == "ledger_refused" and why in out["error"], (extra, out)
    one = world.call(base | {"contact_id": contact, "appointments": [first]}, AGENT)
    assert not one["ok"] and "2 to" in one["error"]
    assert not world.call({"op": "pending"}, AGENT)["requests"]


def test_an_appointment_that_changes_before_approval_makes_the_question_stale(
    world, tmp_path
) -> None:
    from tests.olo.test_calendar_commitments import ALICE, event

    rid = _ask(Agent(world, tmp_path, unrecorded=VAGUE))["request_id"]
    world.cal.put(event("joeapt2", "2026-12-23", updated="2026-12-05T10:00:00.000Z",
                        guests=((ALICE, "needsAction"),), summary="Joe second"))
    world.cal.run()
    store.enroll(world.ex.db, BIZ, "mail", PASS, uid=OPERATOR, reach=frozenset({"gmail.send"}))
    row = store.get(world.ex.db, rid)
    out = world.approve({"request_id": rid, "action_hash": row["action_hash"]}, "mail")
    assert out["code"] == "stale", out
    assert not _sent(world)


def test_a_send_whose_outcome_is_lost_is_never_repeated(world, tmp_path) -> None:
    rid = _ask(Agent(world, tmp_path, unrecorded=VAGUE))["request_id"]
    world.gmail.fail("send", "status", 500, created=True)
    lost = _approve_and_send(world, rid)
    assert lost["code"] == "reconciliation_required", lost
    assert store.get(world.ex.db, rid)["state"] == "reconciliation_required"
    assert world.execute(rid)["code"] == "reconciliation_required"
    assert len(_sent(world)) == 1  # Gmail had it; Olo never sends it again


# ── the customer's answer ────────────────────────────────────────────────────


def test_an_answer_naming_a_date_is_matched_to_that_appointment_and_moved_with_every_check(
    world, tmp_path
) -> None:
    a = Agent(world, tmp_path, unrecorded=VAGUE)
    a(tools.CONTEXT)
    assert _approve_and_send(world, _ask(a)["request_id"])["ok"]
    second = _second(world)
    words = "The one on December 22, please. Could we move it to December 23 instead?"
    row = world.biz.receive("18c0ffee0000c002", f"Hi, {words} Thanks, Joe",
                            request(words, proposed="2026-12-23", prior="2026-12-22"))
    assert row["commitment_outcome"] == "applied", (row["commitment_outcome"],
                                                    row.get("commitment_reason"))
    with _ledger(world) as conn:
        from olo.ledger import get_current_state

        assert get_current_state(conn, second)["pending_source_doc_id"] == (
            "gmail:18c0ffee0000c002")
    b = Agent(world, tmp_path, commitment=second)
    context = b(tools.CONTEXT)
    [asked] = context["offered_before"]
    assert len(asked["asked_which"]) == 2 and "asked them which" in asked["note"]
    mine = next(x["appointment"] for x in context["appointments"]
                if x["this_request_is_about_it"])
    found = b(tools.FIND, appointment=mine, from_date="2026-12-23", to_date="2026-12-23")
    slot = found["slots"][0]["slot"]
    out = b(tools.SUBMIT, actions=[
        {"type": "calendar.move_event", "args": {"appointment": mine, "slot": slot}},
        {"type": "gmail.reply", "args": {"thread": "thread_h1", "subject": SUBJECT,
                                         "body": CONFIRM}}],
        basis=[{"claim": "they asked for the 23rd", "source": "message",
                "quote": "December 23"}],
        rationale="They named the 22nd and asked for the 23rd.")
    assert out["status"] == "proposed", out
    move = json.loads(store.get(world.ex.db, out["request_id"])["action_json"])
    assert move["commitment_id"] == second and move["to"]["start"].startswith("2026-12-23")
