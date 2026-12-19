"""X2 commitment writing: Fable's rulings C1–C19 and their 46 verification cases, each through
Olo's own paths.  Messages are synthetic, ingested and settled by the real worker and decided
through discovery; the writer is a typed double that records every request
(tests.olo.promise_doubles), or the real one over a loopback endpoint
(tests/olo/test_x2_promise_models.py).

A test's ``case N`` is Fable's number.  Carried forward: the clock itself — here only which
commitments it may fire for (cases 17 and 41).  Simulated: a reply the executor sent, as the
message the worker collects afterwards (case 23), and a party leaving or joining a message by
editing its recorded participants (cases 14, 30, 45), since a settled association is permanent
and each message joins only who its records name.
"""
from __future__ import annotations

import dataclasses
import shutil
import sqlite3
from datetime import UTC, datetime

import pytest

from olo.canonical import owed
from olo.discovery import discover, gather
from olo.memory.business_commitments import (
    CommitmentState,
    append_version,
    commitments_of,
    due_commitments,
    unsettled_counterparties,
)
from olo.memory.timeline import UnknownHandle, read_scoped
from olo.promises import due, write_commitments
from olo.promises.effects import apply, ready
from olo.promises.health import conditions, summary
from olo.promises.passes import Write, judge
from olo.promises.passes import gather as gather_work
from olo.promises.requests import (
    CHANGES,
    FULFILLED,
    NOT_IN_MESSAGE,
    WITHDRAWN,
    Match,
    Matching,
)
from olo.store import connect
from tests.olo.promise_doubles import Business, Decider, NoWriter, PromiseDouble, Says, dumped
from tests.olo.test_x2_canonical import A_ID, B_ID, C_ID, message
from tests.olo.test_x2_discovery import D_ID, Crashing, at, content, email
from tests.olo.test_x2_participants import (
    ALICE,
    BOB,
    CAROL,
    DAVE,
    SOURCE,
    Recaller,
    crm,
    decide,
    dispute,
    item,
)

pytestmark = pytest.mark.not_integration

LIST = "Send the price list."
QUOTE = "Send the quote."
FRIDAY, MONDAY = "2024-03-22", "2024-03-25"
DUE_FRIDAY, DUE_MONDAY = "2024-03-22T23:59:59+00:00", "2024-03-25T23:59:59+00:00"


@pytest.fixture
def b(tmp_path) -> Business:
    return Business(tmp_path)


def concerns(words: str, answer):
    """*answer* for the commitment whose promise reads *words*, the default for any other."""
    return lambda c: answer if c.promise == words else None


def unsettled(b: Business) -> frozenset:
    return b.ask(unsettled_counterparties)


def joins(b: Business, msg: str, contact: str) -> None:
    """*contact* is found to be a participant of *msg*, so it is owed a decision again."""
    b.ask(lambda c: c.execute("INSERT INTO signal_participants (source, signal_id, contact_id,"
                              " role) VALUES (?, ?, ?, 'cc')", (SOURCE, f"c:{msg}", contact)))


def redecided(b: Business, msg: str = "m1", day: int = 1, promise: str = "promise") -> None:
    """*msg* judged again on the same content: its metadata record arrived and names Carol too,
    so a participant was added."""
    md, _ = email(msg, sent=True, to=(ALICE,), day=day, metadata_cc=(CAROL,))
    b.receive(md)
    b.decide(msg, promise)


def found_received(b: Business, msg: str, to, day: int) -> None:
    """The message's metadata record arrives and says it was received: its records disagree, so
    it reads as the counterparty's (R12), and it is decided again (C10)."""
    md, _ = message(msg, sent=True, to=to, day=day, metadata_labels=["INBOX"])
    assert md.kind == "email.received"
    b.receive(md)
    assert b.ask(owed, SOURCE, msg) == "direction changed"
    b.decide(msg)


# ══ 1–9, 18: several people, isolation, when the writer runs ═════════════════

def test_a_promise_to_two_people_is_two_commitments_with_one_source(b) -> None:
    """Cases 1 and 6: one commitment each; each person's contexts and matching request hold
    only their own."""
    b.sends("m1", (ALICE, BOB), 1, says=[Says(LIST, (ALICE, BOB)), Says("For Bob.", (BOB,))])
    assert b.write("m1").status == "written"
    assert b.history(A_ID).keys().isdisjoint(b.history(B_ID))
    assert list(b.history(A_ID).values()) == [[(LIST, None, "open", "m1")]]
    assert b.states(B_ID) == [("For Bob.", "open"), (LIST, "open")]

    b.sends("m2", (ALICE, BOB), 2)
    b.write("m2")
    alices, bobs = b.writer.matchings[-2:]
    assert {c.commitment_id for c in alices.commitments} == set(b.history(A_ID))
    assert {c.commitment_id for c in bobs.commitments} == set(b.history(B_ID))
    assert "For Bob." not in dumped(alices)
    assert not any(cid in dumped(alices) for cid in b.history(B_ID))
    b.receive(content("m3", sent=False, frm=ALICE, day=3))
    seen = b.ask(lambda c: gather(c, SOURCE, "m3", at(1)))
    assert seen.shared.counterparty.open_commitments == (LIST,)


def test_no_text_returns_from_a_matching_pass(b) -> None:
    """Case 6: an answer is commitment ids and fixed words; anything else is no answer."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.write("m1")
    b.sends("m2", (ALICE,), 2)
    b.writer.match = lambda r: Matching(tuple(
        Match(c.commitment_id, "a note about Alice") for c in r.commitments))
    assert b.write("m2").status == "undecided"
    assert b.states(A_ID) == [(LIST, "open")]


def test_cannot_tell_gives_every_visible_person_a_commitment(b) -> None:
    """Case 2."""
    b.sends("m1", (ALICE,), 1, cc=(BOB, CAROL), says=[Says(LIST)])
    b.write("m1")
    assert sorted(b.sql("SELECT contact_id FROM business_commitments")) == sorted(
        [(A_ID,), (B_ID,), (C_ID,)])


def test_a_promisee_outside_the_audience_is_refused(b) -> None:
    """Case 3: nothing is written for anyone, and the outcome stays owed."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST), Says(QUOTE, (BOB,))])
    assert b.write("m1").status == "undecided"
    assert b.versions() == 0 and b.outcomes("m1") == []
    assert b.ask(due, SOURCE, "m1") is not None


def test_a_blind_copy_beside_others_is_never_a_promisee(b) -> None:
    """Case 4: not recorded, not offered to the writer, and not named in any request; but a
    sole blind recipient is the audience."""
    b.sends("m1", (ALICE,), 1, bcc=(BOB,), says=[Says(LIST)])
    b.write("m1")
    assert b.states(A_ID) == [(LIST, "open")] and b.states(B_ID) == []
    assert BOB not in dumped(b.writer.extracts[0])
    b.sends("m2", (), 2, bcc=(BOB,), says=[Says(QUOTE)])
    b.write("m2")
    assert b.states(B_ID) == [(QUOTE, "open")]


def test_a_signal_with_no_visible_party_records_nothing(b) -> None:
    """Case 5: several blind recipients, or no outside party at all."""
    b.sends("m1", (), 1, bcc=(ALICE, BOB), promise="promise")
    b.sends("m2", (), 2, promise="promise")
    for msg in ("m1", "m2"):
        assert b.write(msg, NoWriter()).status == "not_owed"
    assert b.versions() == 0


def test_an_undetermined_signal_is_written_once_identified(b) -> None:
    """Case 5: an ambiguous message's writer waits for its identity, then runs once."""
    dispute(b.p, ALICE, B_ID)
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    assert b.write("m1", NoWriter()).status == "not_owed"
    decide(b.p.db, SOURCE, "c:m1", A_ID)
    b.receive()
    assert b.write("m1", NoWriter()).status == "not_owed"          # decided again first
    b.decide("m1")
    assert b.write("m1").status == "written"
    assert b.states(A_ID) == [(LIST, "open")]


def test_a_later_message_changes_only_its_own_audiences_copies(b) -> None:
    """Cases 7 and 8: to Alice alone, only Alice's copy is kept; to both, both are."""
    b.sends("m1", (ALICE, BOB), 1, says=[Says(LIST), Says(QUOTE)])
    b.write("m1")
    b.sends("m2", (ALICE,), 2, does=concerns(LIST, FULFILLED))
    b.write("m2")
    assert b.states(A_ID) == [(LIST, "fulfilled"), (QUOTE, "open")]
    assert b.states(B_ID) == [(LIST, "open"), (QUOTE, "open")]
    b.sends("m3", (ALICE, BOB), 3, does=concerns(QUOTE, FULFILLED))
    b.write("m3")
    assert b.states(A_ID)[1] == b.states(B_ID)[1] == (QUOTE, "fulfilled")


def test_when_the_writer_is_called_for(b) -> None:
    """Cases 9 and 18: "cannot tell" runs it; so does an open commitment, whatever the promise
    question said; a conclusive "no promise" with nothing open does not."""
    b.sends("m1", (ALICE,), 1, promise="no_promise")
    assert b.write("m1", NoWriter()).status == "not_owed"
    assert b.outcomes("m1") == [("decision", "not_required")]
    b.sends("m2", (ALICE,), 2, says=[Says(LIST)], promise="cannot_tell")
    assert b.write("m2").status == "written"
    b.sends("m3", (ALICE,), 3, does=concerns(LIST, FULFILLED), promise="no_promise")
    assert b.write("m3").status == "written"
    assert b.states(A_ID) == [(LIST, "fulfilled")]


def test_a_received_message_never_reaches_the_writer(b) -> None:
    """Only the business makes promises (I7)."""
    b.receive(content("m1", sent=False, frm=ALICE, day=1, body="We will pay on Friday."))
    b.decide("m1")
    assert b.write("m1", NoWriter()).status == "not_owed" and b.versions() == 0


def test_a_repeat_a_change_and_a_withdrawal(b) -> None:
    """Specification §6: a repeated promise is one commitment; a changed one a new version; a
    promise taken back is withdrawn, which is not retracted."""
    later = "Send the list on Monday."
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, due=FRIDAY)])
    b.sends("m2", (ALICE,), 2, says=[Says(LIST)])
    b.sends("m3", (ALICE,), 3, says=[Says(later, due=MONDAY)], does=lambda c: (CHANGES, later))
    b.sends("m4", (ALICE,), 4, does=WITHDRAWN)
    b.settle()
    [versions] = b.history(A_ID).values()
    assert versions == [(LIST, DUE_FRIDAY, "open", "m1"), (later, DUE_MONDAY, "open", "m3"),
                        (later, DUE_MONDAY, "withdrawn", "m4")]


# ══ 10–17: reconsideration, retraction, direction ════════════════════════════

def test_the_writer_runs_on_content_and_never_on_metadata(b) -> None:
    """Case 10: a metadata decision writes nothing; content gives exactly one commitment."""
    md, ct = email("m1", sent=True, to=(ALICE,), day=1)
    b.receive(md)
    b.decide("m1")
    assert b.write("m1", NoWriter()).status == "not_owed" and b.versions() == 0
    b.writer.says["m1"] = (Says(LIST),)
    b.receive(ct)
    assert b.write("m1", NoWriter()).status == "not_owed"          # a new decision first
    b.decide("m1")
    b.settle()
    assert b.states(A_ID) == [(LIST, "open")] and b.versions() == 1


def test_a_second_decision_that_changes_nothing_writes_no_version(b) -> None:
    """Case 11."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, (ALICE,))])
    b.write("m1")
    redecided(b)
    assert b.write("m1").status == "nothing"
    assert b.versions() == 1
    assert b.outcomes("m1") == [("decision", "written"), ("decision", "nothing")]


@pytest.mark.parametrize("fault", ["unaccounted", "claimed twice", "not allowed", "unknown id"])
def test_a_matching_answer_must_account_for_every_commitment_once(b, fault) -> None:
    """Case 12: an incomplete or impossible answer writes nothing at all."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, (ALICE,)), Says(QUOTE, (ALICE,))])
    b.write("m1")
    redecided(b)
    before = b.versions()

    def match(request):
        one, two = (c.commitment_id for c in request.commitments)
        ref = request.promises[0].ref
        repeats = Match(two, "repeats", ref)
        return Matching({
            "unaccounted": (repeats,),
            "claimed twice": (Match(one, "repeats", ref), repeats),
            "not allowed": (Match(one, FULFILLED), Match(two, NOT_IN_MESSAGE)),
            "unknown id": (Match("bc_other", "unchanged"), repeats),
        }[fault])
    b.writer.match = match
    assert b.write("m1").status == "undecided"
    assert b.versions() == before and len(b.outcomes("m1")) == 1


def test_a_kept_promise_is_not_made_again_by_a_rerun(b) -> None:
    """Cases 13 and 28: its commitment is shown to the rerun though it is kept, and the rerun
    happens although the new judgement is a conclusive "no promise"."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, (ALICE,))])
    b.sends("m2", (ALICE,), 2, does=FULFILLED)
    b.settle()
    redecided(b, promise="no_promise")
    b.writer.forget()
    assert b.write("m1").status == "nothing"
    assert b.writer.asked("m1") == (1, 1)
    assert b.states(A_ID) == [(LIST, "fulfilled")]


def test_a_party_who_leaves_loses_the_commitment_and_one_who_joins_gains_by_the_writer_only(
        b) -> None:
    """Case 14: leaving is settled by rule; joining gives nothing the writer does not name."""
    b.sends("m1", (ALICE, BOB), 1, says=[Says(LIST, (ALICE, BOB))])
    b.write("m1")

    def leave(c):
        c.execute("DELETE FROM signal_addresses WHERE signal_id='c:m1' AND email=?", (BOB,))
        c.execute("DELETE FROM signal_participants WHERE signal_id='c:m1' AND contact_id=?",
                  (B_ID,))
    b.ask(leave)
    assert b.write("m1", NoWriter()).status == "written"
    assert b.states(B_ID) == [(LIST, "retracted")] and b.states(A_ID) == [(LIST, "open")]
    assert b.write("m1", NoWriter()).status == "not_owed"
    with pytest.raises(UnknownHandle):                             # nor does it open the message
        b.ask(read_scoped, B_ID, f"sig:{SOURCE}:c:m1")
    assert b.ask(read_scoped, A_ID, f"sig:{SOURCE}:c:m1")["verified"]
    b.writer.says["m1"] = (Says(LIST, (ALICE,)),)
    redecided(b)                                                   # Carol joins, not named
    b.write("m1")
    assert b.states(C_ID) == [] and b.states(A_ID) == [(LIST, "open")]


def test_a_message_found_to_be_the_counterpartys_retracts_its_promise_without_a_model(b) -> None:
    """Case 15 (C10): a direction change is owed a decision, which records the direction; then
    code alone retracts."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.write("m1")
    found_received(b, "m1", (ALICE,), 1)
    assert b.sql("SELECT direction FROM processed_signals WHERE canonical_id='m1' ORDER BY seq"
                 ) == [("sent",), ("received",)]
    assert b.write("m1", NoWriter()).status == "written"
    [versions] = b.history(A_ID).values()
    assert [v[2] for v in versions] == ["open", "retracted"]
    assert b.write("m1", NoWriter()).status == "not_owed"


def test_a_disagreeing_update_returns_the_commitment_to_its_previous_state(b) -> None:
    """Case 16."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, due=FRIDAY)])
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], does=lambda c: (CHANGES, LIST))
    b.settle()
    found_received(b, "m2", (ALICE,), 2)
    assert b.write("m2", NoWriter()).status == "written"
    [versions] = b.history(A_ID).values()
    assert versions == [(LIST, DUE_FRIDAY, "open", "m1"), (LIST, DUE_MONDAY, "open", "m2"),
                        (LIST, DUE_FRIDAY, "open", "m1")]


def test_a_retracted_commitment_is_no_candidate_never_due_and_its_document_is_retired(
        b) -> None:
    """Case 17: through the projection's own retirement; recall never returns it."""
    from olo.memory.recall import recall_counterparty
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, due=FRIDAY)])
    b.write("m1")
    b.p.run()
    [cid] = b.history(A_ID)
    doc, late = f"bc:{cid}", "2024-04-01T00:00:00+00:00"
    assert doc in b.p.hindsight.docs(b.p.bank)
    assert [d.commitment_id for d in b.ask(due_commitments, late)] == [cid]
    found_received(b, "m1", (ALICE,), 1)
    b.write("m1")

    def recalled(c):
        return recall_counterparty(c, Recaller([item(doc, A_ID)]), b.p.bank, A_ID, "x").items
    assert b.ask(recalled) == []                                   # before it is retired too
    b.p.run()
    assert doc not in b.p.hindsight.docs(b.p.bank)
    assert b.ask(due_commitments, late) == [] and b.ask(recalled) == []
    b.receive(content("m3", sent=False, frm=ALICE, day=3))
    assert b.ask(lambda c: gather(c, SOURCE, "m3", at(1))).shared.counterparty \
        .open_commitments == ()


# ══ 19–23: atomicity, staleness, order, the executor's replies ═══════════════

TABLES = ("business_commitments", "business_commitment_versions", "commitment_outcomes",
          "commitment_replays", "commitment_replays_settled", "commitment_set_aside",
          "commitment_failures")


def counts(db) -> dict[str, int]:
    c = connect(db)
    try:
        return {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}
    finally:
        c.close()


def crash_at_every_write(b: Business, tmp_path, msg: str) -> dict[str, int]:
    """Run *msg*'s writer on copies of the database, stopping it at each write in turn: nothing
    is left, and the retry leaves what an uninterrupted run leaves.  Returns that."""
    def attempt(db, at_write):
        c = Crashing(connect(db), at_write)
        try:
            return write_commitments(c, SOURCE, msg, PromiseDouble(b.writer.says, b.writer.does),
                                     at(40)), c.writes
        finally:
            c.close()
    shutil.copy(b.p.db, tmp_path / "whole.db")
    before = counts(b.p.db)
    out, writes = attempt(tmp_path / "whole.db", 10 ** 9)
    after = counts(tmp_path / "whole.db")
    assert out.status == "written" and writes >= 3
    for n in range(1, writes + 1):
        db = tmp_path / f"crash{n}.db"
        shutil.copy(b.p.db, db)
        with pytest.raises(RuntimeError, match="crash"):
            attempt(db, n)
        assert counts(db) == before, n
        assert attempt(db, 10 ** 9)[0].status == "written"
        assert counts(db) == after, n
        db.unlink()
    return after


def test_a_crash_at_each_write_leaves_nothing_and_the_retry_writes_once(b, tmp_path) -> None:
    """Cases 19 and 40: the outcome, every version and every replay commit together — for the
    late message, then for the replay it causes."""
    b.sends("m3", (ALICE, BOB), 3, does=FULFILLED)
    b.write("m3")
    b.sends("m1", (ALICE, BOB), 1, says=[Says(LIST)])
    after = crash_at_every_write(b, tmp_path, "m1")
    assert after["commitment_replays"] == 2 and after["business_commitments"] == 2
    b.write("m1")
    after = crash_at_every_write(b, tmp_path, "m3")
    assert after["commitment_replays_settled"] == 2
    assert after["business_commitment_versions"] == 4


def test_a_failure_for_one_person_writes_nothing_for_anyone(b) -> None:
    """Case 20; the failure is in health until the retry succeeds."""
    b.sends("m1", (ALICE, BOB), 1, says=[Says(LIST)])
    b.write("m1")
    b.sends("m2", (ALICE, BOB), 2, says=[Says(QUOTE)], does=concerns(LIST, FULFILLED))
    bobs = set(b.history(B_ID))
    b.writer.fail = lambda kind, r: kind == "match" and bool(
        bobs & {c.commitment_id for c in r.commitments})
    before = b.versions()
    assert b.write("m2").status == "undecided"
    assert b.writer.asked("m2") == (1, 2)                          # Alice's pass succeeded
    assert b.versions() == before and b.outcomes("m2") == []
    s = b.ask(summary)
    assert (s["outcomes_owed"], s["outcomes_failed"]) == (1, 1)
    assert any(level == "degraded" for level, _ in b.ask(conditions))
    b.writer.fail = None
    assert b.write("m2").status == "written"
    assert b.ask(summary)["outcomes_failed"] == 0
    assert b.states(A_ID) == b.states(B_ID) == [(LIST, "fulfilled"), (QUOTE, "open")]


def test_a_change_while_the_writer_works_makes_its_effect_stale(b) -> None:
    """Case 21: a commitment it was shown, or a new earlier message."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.write("m1")
    b.sends("m4", (ALICE,), 4, does=FULFILLED)
    [cid] = b.history(A_ID)

    def moved(c):
        c.execute("BEGIN IMMEDIATE")
        append_version(c, cid, A_ID, CommitmentState("Send the new list.", None, "open"),
                       source_handle=f"sig:{SOURCE}:c:m1", derived_by="t", recorded_at=at(9),
                       outcome_id=1)
        c.execute("COMMIT")
    b.writer.during = lambda: b.ask(moved)
    assert b.write("m4").status == "stale" and b.outcomes("m4") == []
    b.writer.during = lambda: b.receive(content("m2", sent=True, to=(ALICE,), day=2))
    assert b.write("m4").status == "stale"                         # an earlier one now waits
    b.decide("m2", "no_promise")
    b.settle()
    assert b.states(A_ID) == [("Send the new list.", "fulfilled")]


def test_a_later_message_waits_while_an_earlier_one_is_unsettled(b) -> None:
    """Cases 22 and 31: undecided, waiting for content, or owed its outcome; health counts the
    wait and the oldest.  Only a shared participant matters."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)], decide=False)
    b.sends("m3", (ALICE,), 3, does=FULFILLED, promise="cannot_tell")
    b.sends("m4", (BOB,), 4, says=[Says(QUOTE)])
    assert b.write("m4").status == "written"
    out = b.write("m3", NoWriter())
    assert out.status == "waiting" and "is owed a decision" in out.why
    b.decide("m1")
    out = b.write("m3", NoWriter())
    assert out.status == "waiting" and "owed its commitment outcome" in out.why
    s = b.ask(summary)
    assert (s["outcomes_owed"], s["outcomes_waiting"]) == (2, 1)
    assert s["outcomes_owed_oldest"].startswith("2024-03-01T09:00")
    assert any("owed a commitment outcome" in m for _, m in b.ask(conditions))
    assert b.settle() == [("m1", "written"), ("m3", "written")]
    assert b.states(A_ID) == [(LIST, "fulfilled")]
    b.receive(email("m5", sent=True, to=(ALICE,), day=5)[0])       # its content not yet here
    b.sends("m6", (ALICE,), 6, says=[Says(QUOTE)])
    out = b.write("m6", NoWriter())
    assert out.status == "waiting" and "waits for its content" in out.why


def test_a_reply_the_executor_sent_is_read_from_the_collected_message(b) -> None:
    """Case 23: one commitment, from the message as sent; the proposal's text reaches no
    request, and collecting the message again changes nothing."""
    from olo.memory.outcomes import record_outcome
    b.receive(content("m0", sent=False, frm=ALICE, day=1))
    b.ask(lambda c: record_outcome(
        c, "out1", contact_id=A_ID, action_type="message.reply",
        facets={"message_role": "answer"},
        proposal="PROPOSED-TEXT we will send it tomorrow", decision="approved_after_edit",
        result="verified", source_handle=f"sig:{SOURCE}:c:m0", decided_at=at(0),
        recorded_at=at(0)))
    b.sends("m1", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], body="As agreed, by Monday.")
    b.settle()
    b.receive(content("m1", sent=True, to=(ALICE,), day=2, body="As agreed, by Monday."))
    assert b.settle() == []
    assert list(b.history(A_ID).values()) == [[(LIST, DUE_MONDAY, "open", "m1")]]
    assert "PROPOSED-TEXT" not in dumped(b.writer.extracts[0])


# ══ 24–30: unresolved promisees, support, retraction ═════════════════════════

def test_an_unresolved_promisee_is_listed_and_gains_a_commitment_when_identified(b) -> None:
    """Cases 24 and 25: Alice's is written, Dave's address is listed by an opaque reference and
    counted in health, and nothing is held back; once identified, Dave gets his one and
    Alice's is not duplicated."""
    def daves_address_is(address: str, month: int) -> None:
        crm(b.p.db, "crm1", datetime(2024, month, 2, tzinfo=UTC),
            (A_ID, "Alice Able", (ALICE,)), (B_ID, "Bob Baker", (BOB,)),
            (C_ID, "Carol Cole", (CAROL,)), (D_ID, "Dave Dunn", (address,)), snapshot=True)
    daves_address_is(DAVE, 2)
    daves_address_is("dave@elsewhere.example", 3)                  # held once, and given up
    b.sends("m1", (ALICE, DAVE), 1, says=[Says(LIST)])
    assert b.write("m1").status == "written"
    assert b.states(A_ID) == [(LIST, "open")] and b.states(D_ID) == []
    [(listed, evidence)] = b.sql("SELECT unresolved, evidence FROM commitment_outcomes WHERE"
                                 " canonical_id='m1'")
    assert listed.count("promisee_") == 1 and DAVE not in listed + evidence
    assert b.ask(summary)["promisees_not_recorded"] == 1
    assert any("no settled identity" in m for _, m in b.ask(conditions))
    b.sends("m2", (ALICE,), 2, does=FULFILLED)
    assert b.write("m2").status == "written"                       # not held back
    daves_address_is(DAVE, 4)
    b.receive()
    assert b.write("m1", NoWriter()).status == "not_owed"          # decided again first
    b.decide("m1")
    b.settle()
    assert b.states(D_ID) == [(LIST, "open")] and b.states(A_ID) == [(LIST, "fulfilled")]
    assert b.ask(summary)["promisees_not_recorded"] == 0


def test_a_change_no_longer_supported_is_undone(b) -> None:
    """Case 26: the message that kept it no longer shows that: the commitment is open again."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, due=FRIDAY)])
    b.sends("m2", (ALICE,), 2, does=FULFILLED)
    b.settle()
    b.writer.does["m2"] = NOT_IN_MESSAGE
    redecided(b, "m2", 2, "no_promise")
    assert b.write("m2").status == "written"
    [versions] = b.history(A_ID).values()
    assert [v[2:] for v in versions] == [("open", "m1"), ("fulfilled", "m2"), ("open", "m1")]
    shown = b.writer.matchings[-1].commitments[0]
    assert (shown.status, shown.recorded_from_this_message) == ("open", "kept it")


def test_an_unsupported_change_a_later_message_overtook_writes_nothing(b) -> None:
    """Case 27; and so nothing is replayed."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], does=lambda c: (CHANGES, LIST))
    b.sends("m3", (ALICE,), 3, does=FULFILLED)
    b.settle()
    b.writer.says["m2"], b.writer.does["m2"] = (), NOT_IN_MESSAGE
    redecided(b, "m2", 2, "no_promise")
    before = b.versions()
    assert b.write("m2").status == "nothing"
    assert b.versions() == before and b.states(A_ID) == [(LIST, "fulfilled")]
    assert unsettled(b) == frozenset()


def test_a_flipped_judgement_retracts_nothing_unless_the_matching_pass_says_so(b) -> None:
    """Case 29."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, (ALICE,))])
    b.write("m1")
    redecided(b, promise="no_promise")
    assert b.write("m1").status == "nothing" and b.states(A_ID) == [(LIST, "open")]


def test_a_retracted_commitment_stays_retracted_and_a_found_again_promise_is_new(b) -> None:
    """Case 30."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, (ALICE,))])
    b.write("m1")
    [first] = b.history(A_ID)
    b.writer.says["m1"] = ()
    redecided(b)
    b.write("m1")
    assert b.states(A_ID) == [(LIST, "retracted")]
    b.writer.says["m1"] = (Says(LIST, (ALICE,)),)
    b.writer.forget()
    joins(b, "m1", B_ID)
    b.decide("m1")
    b.write("m1")
    assert b.writer.asked("m1")[0] == 1
    assert not any(first in dumped(r) for r in b.writer.matchings)
    assert b.states(A_ID) == [(LIST, "open"), (LIST, "retracted")]


# ══ 31–46: order and replay ══════════════════════════════════════════════════

@pytest.mark.parametrize("identity", ["pending", "failed"])
def test_an_earlier_message_whose_identity_is_not_settled_holds_nothing_back(b, identity) -> None:
    """Case 32."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)], decide=False)
    b.sends("m2", (ALICE,), 2, says=[Says(QUOTE)])
    assert b.write("m2", NoWriter()).status == "waiting"
    b.ask(lambda c: c.execute("UPDATE signal_resolution SET identity_status=? WHERE"
                              " signal_id='c:m1'", (identity,)))
    assert b.write("m2").status == "written"


def late_promise(b: Business, judged: str) -> None:
    """m3, already processed, sent the price list; m1, which promised it, arrives afterwards."""
    b.sends("m3", (ALICE,), 3, does=concerns(LIST, FULFILLED), promise=judged)
    b.write("m3")
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, due=FRIDAY)])


@pytest.mark.parametrize("judged", ["no_promise", "promise"])
def test_a_late_promise_a_processed_message_kept_ends_kept(b, judged) -> None:
    """Case 33: whether the later message's own writer had run or was never called for."""
    late_promise(b, judged)
    assert b.write("m1").status == "written"
    assert unsettled(b) == {A_ID}
    assert b.settle() == [("m3", "written")]
    [versions] = b.history(A_ID).values()
    assert [v[2:] for v in versions] == [("open", "m1"), ("fulfilled", "m3")]


def test_a_processed_message_whose_writer_was_never_evaluated_is_replayed_too(b) -> None:
    """Case 33 when nothing had yet noted that the later message's writer was not called for:
    the late change records that, and replays it, in its own transaction."""
    b.sends("m3", (ALICE,), 3, does=concerns(LIST, FULFILLED), promise="no_promise")
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    assert b.outcomes("m3") == []
    b.write("m1")
    assert b.outcomes("m3") == [("decision", "not_required")] and unsettled(b) == {A_ID}
    b.settle()
    assert b.states(A_ID) == [(LIST, "fulfilled")]


def test_a_late_message_that_changes_nothing_replays_nothing(b) -> None:
    """Case 34."""
    b.sends("m3", (ALICE,), 3, says=[Says(QUOTE)])
    b.write("m3")
    b.sends("m1", (ALICE,), 1, promise="cannot_tell")
    assert b.write("m1").status == "nothing"
    assert b.sql("SELECT COUNT(*) FROM commitment_replays") == [(0,)] and b.settle() == []


def test_a_replay_runs_each_later_message_once_in_order_and_resumes_after_a_stop(b) -> None:
    """Case 35: m1 late; m2, m3 and m4 replay in message order, once each, though the worker
    stops after the first."""
    for n in (4, 2, 3):
        b.sends(f"m{n}", (ALICE,), n, says=[Says(f"Promise {n}.")], decide=False)
    for n in (2, 3, 4):
        b.decide(f"m{n}")
    b.settle()
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.write("m1")
    b.writer.forget()
    assert b.write("m4", NoWriter()).status == "waiting"
    assert b.write("m2").status == "nothing"                       # … and the worker stops here
    assert b.settle() == [("m3", "nothing"), ("m4", "nothing")]
    assert [b.writer.message(r) for r in b.writer.extracts] == ["m2", "m3", "m4"]
    assert b.states(A_ID) == [("Promise 2.", "open"), ("Promise 3.", "open"),
                              ("Promise 4.", "open"), (LIST, "open")]
    assert unsettled(b) == frozenset() and b.settle() == []


def test_a_late_update_is_judged_as_of_its_own_time(b) -> None:
    """Case 36: it sees the commitment open, and after the replay it is kept, with the new
    date."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, due=FRIDAY)])
    b.sends("m3", (ALICE,), 3, does=FULFILLED)
    b.settle()
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], does=lambda c: (CHANGES, LIST))
    b.writer.forget()
    b.write("m2")
    assert b.writer.matchings[0].commitments[0].status == "open"
    assert b.states(A_ID) == [(LIST, "open")] and unsettled(b) == {A_ID}
    b.settle()
    [versions] = b.history(A_ID).values()
    assert versions[-1] == (LIST, DUE_MONDAY, "fulfilled", "m3")
    assert unsettled(b) == frozenset()


def test_a_late_update_a_later_one_overtook_does_not_stand(b) -> None:
    """C19.1: the later message's own terms are unchanged, yet the late one is now the latest
    version written, so the replay writes them again."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.sends("m3", (ALICE,), 3, says=[Says(LIST, due=MONDAY)], does=lambda c: (CHANGES, LIST))
    b.settle()
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=FRIDAY)], does=lambda c: (CHANGES, LIST))
    b.settle()
    [versions] = b.history(A_ID).values()
    assert [v[1:] for v in versions] == [
        (None, "open", "m1"), (DUE_MONDAY, "open", "m3"), (DUE_FRIDAY, "open", "m2"),
        (DUE_MONDAY, "open", "m3")]


def test_a_replayed_effect_already_current_writes_nothing(b) -> None:
    """Case 37."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.sends("m3", (ALICE,), 3, does=concerns(LIST, FULFILLED))
    b.settle()
    b.sends("m2", (ALICE,), 2, says=[Says(QUOTE)])
    b.write("m2")
    before = b.versions()
    assert b.settle() == [("m3", "nothing")]
    assert b.versions() == before


def test_a_replay_for_one_person_leaves_anothers_commitments_alone(b) -> None:
    """Case 38: no version of Bob's changes, and no matching pass runs for Bob."""
    b.sends("m3", (ALICE, BOB), 3, says=[Says(QUOTE)], does=concerns(LIST, FULFILLED))
    b.settle()

    def bobs():
        return b.sql("SELECT v.* FROM business_commitment_versions v JOIN business_commitments c"
                     " ON c.id=v.commitment_id WHERE c.contact_id=? ORDER BY v.id", (B_ID,))
    before = bobs()
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.write("m1")
    assert unsettled(b) == {A_ID}
    b.writer.forget()
    b.writer.says["m3"] = (Says(QUOTE), Says("Something new for both."))
    assert b.settle() == [("m3", "written")]
    assert bobs() == before
    assert b.writer.asked("m3") == (1, 1)
    assert {c.commitment_id for c in b.writer.matchings[0].commitments} <= set(b.history(A_ID))
    assert ("Something new for both.", "open") in b.states(A_ID)


def test_a_write_outside_the_replays_counterparty_is_refused(b) -> None:
    """Case 39: by an answer naming it, and by a plan holding it."""
    b.sends("m3", (ALICE, BOB), 3, says=[Says(QUOTE)])
    b.settle()
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.write("m1")
    [bobs] = b.history(B_ID)
    real = b.writer.match
    b.writer.match = lambda r: Matching((*real(r).matches, Match(bobs, "unchanged")))
    before = b.versions()
    assert b.write("m3").status == "undecided" and b.versions() == before
    b.writer.match = real

    def forced(c):
        run = ready(c, SOURCE, "m3", due(c, SOURCE, "m3"))
        assert run.contacts == {A_ID}
        work = gather_work(c, SOURCE, "m3", run)
        plan = judge(c, work, b.writer)
        rogue = Write(B_ID, bobs, CommitmentState(QUOTE, None, "fulfilled"), work.handle, "t")
        with pytest.raises(ValueError, match="outside the run"):
            apply(c, work, dataclasses.replace(plan, writes=(*plan.writes, rogue)), at(30))
    b.ask(forced)
    assert b.versions() == before


def test_a_due_commitment_does_not_fire_while_unsettled(b) -> None:
    """Case 41, as far as the clock's eligibility goes: once, under one identity, after the
    replay; and not at all once kept."""
    b.sends("m3", (ALICE,), 3, promise="no_promise")
    b.write("m3", NoWriter())
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, due=FRIDAY)])
    b.write("m1")
    later = "2024-04-01T00:00:00+00:00"
    assert unsettled(b) == {A_ID} and b.ask(due_commitments, later) == []
    b.settle()
    [found] = b.ask(due_commitments, later)
    assert (found.due_at, found.contact_id) == (DUE_FRIDAY, A_ID)
    assert b.ask(due_commitments, later) == [found]                # one identity (W8)
    assert b.ask(due_commitments, "2024-03-22T23:00:00+00:00") == []
    b.sends("m4", (ALICE,), 4, does=FULFILLED)
    b.settle()
    assert b.ask(due_commitments, later) == []


def test_unsettled_commitments_reach_no_discovery_context_yet_bar_jev(b) -> None:
    """Case 42: not stated; the signal still counts as having open work, which is all the judge
    is told; and a judgement made before they became unsettled is stale."""
    b.sends("m3", (ALICE,), 3, says=[Says(QUOTE)])
    b.settle()
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.receive(content("m5", sent=False, frm=ALICE, day=5))

    class During(Decider):
        def shared(self, request):
            if not self.requests:
                b.write("m1")
            return super().shared(request)
    judge_ = During()
    out = b.ask(lambda c: discover(c, SOURCE, "m5", judge_, at(20)))
    assert out.status == "stale" and QUOTE in dumped(judge_.requests[0])
    assert unsettled(b) == {A_ID}
    b.decide("m5", judge=judge_)
    asked = judge_.requests[-1]
    assert asked.jev_may_dismiss is False
    assert QUOTE not in dumped(asked) and LIST not in dumped(asked)
    assert "unsettled" not in dumped(asked)


def test_an_unsettled_commitment_is_withheld_from_memory_and_returns(b) -> None:
    """Case 43: not projected and not recalled, its document neither deleted nor rewritten
    meanwhile; projected again, in its settled form, afterwards."""
    from olo.memory.recall import recall_counterparty
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, due=FRIDAY)])
    b.sends("m3", (ALICE,), 3, does=concerns(LIST, FULFILLED))
    b.settle()
    b.p.run()
    doc = f"bc:{next(iter(b.history(A_ID)))}"
    held = b.p.hindsight.docs(b.p.bank)[doc]

    def recalled():
        return [r.document_id for r in b.ask(lambda c: recall_counterparty(
            c, Recaller([item(doc, A_ID)]), b.p.bank, A_ID, "x")).items]
    assert recalled() == [doc]
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], does=lambda c: (CHANGES, LIST))
    b.write("m2")
    assert recalled() == []
    b.p.run()
    assert b.p.hindsight.docs(b.p.bank)[doc] == held               # kept, as it was
    assert not any(doc in deleted for deleted in b.p.hindsight.deleted)
    b.settle()
    b.p.run()
    now = b.p.hindsight.docs(b.p.bank)[doc]
    assert "(fulfilled)" in now["content"] and "2024-03-25" in now["content"]
    assert recalled() == [doc]


def test_a_record_made_in_place_of_a_promise_not_yet_received_ends_retracted(b) -> None:
    """C7, C19.1: m2 repeats a promise whose own message, m1, has not arrived, and m3 keeps it.
    Once m1 is in, the promise is its commitment; m2's record is retracted, and no one is
    asked what m3 did to a record nothing had made."""
    b.sends("m2", (ALICE,), 2, says=[Says(LIST)])
    b.sends("m3", (ALICE,), 3, does=FULFILLED)
    b.settle()
    [stand_in] = b.history(A_ID)
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.write("m1")
    b.writer.forget()
    b.settle()
    assert b.states(A_ID) == [(LIST, "fulfilled"), (LIST, "retracted")]
    assert b.history(A_ID)[stand_in][-1][2] == "retracted"
    asked = {b.writer.message(r): {c.commitment_id for c in r.commitments}
             for r in b.writer.matchings}
    assert stand_in in asked["m2"] and stand_in not in asked["m3"]


def test_a_new_message_waits_for_the_replay(b) -> None:
    """Case 44."""
    late_promise(b, "no_promise")
    b.write("m1")
    b.sends("m5", (ALICE,), 5, says=[Says(QUOTE)])
    assert b.write("m5", NoWriter()).status == "waiting"
    assert b.settle() == [("m3", "written"), ("m5", "written")]
    assert b.states(A_ID) == [(LIST, "fulfilled"), (QUOTE, "open")]


def test_a_correction_of_the_late_message_replays_again_only_if_it_changes_something(b) -> None:
    """Case 45: each trigger is an outcome, so the second correction has its own replay."""
    b.sends("m3", (ALICE,), 3, does=concerns(LIST, FULFILLED))
    b.write("m3")
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, (ALICE,))])
    b.settle()
    triggers = "SELECT COUNT(DISTINCT trigger_outcome) FROM commitment_replays"
    assert b.sql(triggers) == [(1,)]
    redecided(b)
    assert b.write("m1").status == "nothing" and b.sql(triggers) == [(1,)]
    b.writer.says["m1"] = (Says(LIST, (ALICE,), due=MONDAY),)
    b.writer.does["m1"] = lambda c: (CHANGES, LIST)
    joins(b, "m1", B_ID)
    b.decide("m1")
    assert b.write("m1").status == "written" and b.sql(triggers) == [(2,)]
    b.settle()
    [versions] = b.history(A_ID).values()
    assert versions[-1] == (LIST, DUE_MONDAY, "fulfilled", "m3")


def test_two_late_messages_are_settled_by_one_run_of_each_later_one(b) -> None:
    """Case 46."""
    b.sends("m5", (ALICE,), 5, does=FULFILLED)
    b.write("m5")
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.write("m1")
    b.sends("m2", (ALICE,), 2, says=[Says(QUOTE)])
    b.write("m2")
    assert b.sql("SELECT COUNT(*) FROM commitment_replays WHERE canonical_id='m5'") == [(2,)]
    b.writer.forget()
    assert b.settle() == [("m5", "written")]
    assert b.writer.asked("m5") == (1, 1) and unsettled(b) == frozenset()
    assert b.states(A_ID) == [(LIST, "fulfilled"), (QUOTE, "fulfilled")]
    assert b.sql("SELECT DISTINCT o.canonical_id FROM commitment_replays_settled s JOIN"
                 " commitment_outcomes o ON o.id=s.outcome_id") == [("m5",)]


# ══ The record itself ════════════════════════════════════════════════════════

def test_the_database_refuses_a_second_outcome_and_any_rewrite(b) -> None:
    """C12, C19.4: uniqueness and append-only are the database's, not the caller's."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.write("m1")
    for statement in (
            "INSERT INTO commitment_outcomes SELECT NULL, source, canonical_id, seq, cause,"
            " result, contacts, unresolved, evidence, written_at FROM commitment_outcomes",
            "UPDATE commitment_outcomes SET result='nothing'",
            "DELETE FROM commitment_outcomes"):
        with pytest.raises(sqlite3.IntegrityError):
            b.sql(statement)


def test_two_workers_write_one_outcome(b) -> None:
    """C12, C13: a second worker finishing the same run first leaves this one stale."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.writer.during = lambda: b.write("m1", PromiseDouble({"m1": (Says(LIST),)}))
    assert b.write("m1").status == "stale"
    assert b.versions() == 1 and b.outcomes("m1") == [("decision", "written")]


def test_an_upgraded_database_keeps_its_commitments_and_admits_retraction(tmp_path) -> None:
    """The X1 table refused ``retracted``; its rows survive the rebuild unchanged."""
    from olo.memory import schema
    from olo.store import migrate
    c = connect(tmp_path / "old.db")
    migrate(c)
    c.execute("CREATE TABLE business_commitments (id TEXT NOT NULL PRIMARY KEY, contact_id TEXT"
              " NOT NULL, created_at TEXT NOT NULL)")
    c.execute("CREATE TABLE business_commitment_versions (id INTEGER PRIMARY KEY AUTOINCREMENT,"
              " commitment_id TEXT NOT NULL REFERENCES business_commitments (id), version INTEGER"
              " NOT NULL, promise TEXT NOT NULL, due_at TEXT, status TEXT NOT NULL CHECK (status"
              " IN ('open', 'fulfilled', 'withdrawn')), source_handle TEXT NOT NULL, provenance"
              " TEXT NOT NULL CHECK (provenance = 'derived'), derived_by TEXT NOT NULL,"
              " recorded_at TEXT NOT NULL, UNIQUE (commitment_id, version))")
    c.execute("INSERT INTO business_commitments VALUES ('bc1', 'cid_x', 't')")
    c.execute("INSERT INTO business_commitment_versions VALUES (7, 'bc1', 1, 'P', NULL, 'open',"
              " 'sig:gmail_biz:m1', 'derived', 'x', 't')")
    for _ in range(2):
        schema.migrate(c)
    [v] = commitments_of(c)
    assert (v.promise, v.status, v.version, v.outcome_id, v.restores) == ("P", "open", 1, None,
                                                                          None)
    c.execute("INSERT INTO business_commitment_versions (commitment_id, version, promise, status,"
              " source_handle, provenance, derived_by, recorded_at) VALUES ('bc1', 2, 'P',"
              " 'retracted', 's', 'derived', 'x', 't')")
    c.close()


def test_a_decision_from_before_the_direction_was_recorded_is_not_owed_again(b) -> None:
    """C10's trigger needs a recorded direction; the upgrade adds the column, and an older
    decision has none."""
    from olo.store import migrate
    b.sends("m1", (ALICE,), 1, promise="no_promise")
    b.ask(lambda c: c.execute("ALTER TABLE processed_signals DROP COLUMN direction"))
    b.ask(migrate)
    assert b.sql("SELECT direction FROM processed_signals") == [(None,)]
    assert b.ask(owed, SOURCE, "m1") is None


# ══ The whole ordering contract ══════════════════════════════════════════════

ORDERS = ((1, 2, 3, 4, 5), (5, 4, 3, 2, 1), (3, 1, 5, 2, 4), (2, 5, 1, 4, 3), (4, 3, 5, 1, 2),
          (1, 5, 4, 2, 3), (5, 1, 3, 4, 2), (3, 4, 1, 5, 2))


@pytest.mark.parametrize("order", ORDERS)
@pytest.mark.parametrize("each", [True, False], ids=["settled each time", "settled at the end"])
def test_every_arrival_order_ends_in_the_same_commitments(b, order, each) -> None:
    """C14, C18, C19: what a conversation comes to does not depend on when its messages arrived:
    two promises to both, one moved, one kept for Alice alone, and one taken back.  A record a
    message made because the promise it moved had not arrived yet ends retracted."""
    plan = "Send the plan."

    def fifth(c):
        return WITHDRAWN if c.promise == QUOTE else None
    script = {
        1: ((ALICE, BOB), dict(says=[Says(LIST, due=FRIDAY), Says(QUOTE)])),
        2: ((ALICE, BOB), dict(says=[Says(LIST, due=MONDAY)],
                               does=lambda c: (CHANGES, LIST) if c.promise == LIST else None)),
        3: ((ALICE,), dict(does=concerns(LIST, FULFILLED), promise="no_promise")),
        4: ((BOB,), dict(says=[Says(plan)])),
        5: ((ALICE, BOB), dict(does=fifth, promise="no_promise")),
    }
    for n in order:
        to, kw = script[n]
        b.sends(f"m{n}", to, n, **kw)
        if each:
            b.settle()
    b.settle()
    current = {who: sorted(v[-1][:3] for v in b.history(who).values() if v[-1][2] != "retracted")
               for who in (A_ID, B_ID)}
    assert current == {
        A_ID: [(LIST, DUE_MONDAY, "fulfilled"), (QUOTE, None, "withdrawn")],
        B_ID: [(plan, None, "open"), (LIST, DUE_MONDAY, "open"), (QUOTE, None, "withdrawn")]}
    assert unsettled(b) == frozenset() and b.settle() == []
