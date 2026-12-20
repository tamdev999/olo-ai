"""Waiting for missing information, giving up on it, and the gap it leaves (Fable's A7–A15, A18,
A19; verification cases 80–83, 86, 87, 89–92, 94–97 and 105–109).

Messages go through the worker, discovery and the commitment writer with typed doubles; the source
asked again is a double that answers by script and counts every attempt.  Times are explicit: a
wait is moved on only by ``tend`` at the time the test gives it.
"""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from olo.canonical import Waiting, basis
from olo.discovery import discover
from olo.discovery.candidates import gather
from olo.health import assess, processing
from olo.memory.business_commitments import due_commitments, unsettled_counterparties
from olo.memory.recall import recall_counterparty
from olo.memory.timeline import read_scoped, timeline
from olo.promises.records import standing_signals
from olo.promises.requests import FULFILLED, Matching
from olo.waits import (
    Absent,
    Found,
    GmailContent,
    RetryPolicy,
    Unanswered,
    approve_policy,
    declare_lost,
    declare_restored,
    gaps_of,
    tend,
)
from olo.waits.gaps import find
from olo.waits.health import conditions, escalated, summary
from olo.waits.policy import PolicyRefused
from olo.waits.records import LossRefused, waits
from tests.olo.activation import A19, AT, DAY, HOUR, MINUTE, OWNER_ID, activate, use_policy
from tests.olo.promise_doubles import Business, NoWriter, Says, dumped
from tests.olo.test_x2_canonical import A_ID, B_ID, C_ID, lose_blob, raw, restore_blob
from tests.olo.test_x2_discovery import Judge, content, email, items
from tests.olo.test_x2_participants import (
    ALICE,
    BOB,
    CAROL,
    DAVE,
    OWNER,
    SOURCE,
    Recaller,
    decide,
    dispute,
)
from tests.olo.test_x2_promise_support import unresolved_dave

pytestmark = pytest.mark.not_integration

LIST, QUOTE = "Send the price list.", "Send the quote."
T0 = datetime(2024, 3, 20, 13, tzinfo=UTC)
#: A19's earliest times of the five counted attempts, from the first.
TIMES = (0, MINUTE, 7 * MINUTE, 6 * HOUR + 7 * MINUTE, 6 * DAY + 6 * HOUR + 7 * MINUTE)
ALICES, BOBS = f"contact:{A_ID}", f"contact:{B_ID}"


def when(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat()


class Mailbox:
    """A source asked again for content: *answers* in turn, the last one for good."""

    def __init__(self, *answers) -> None:
        self.answers, self.asked = list(answers), []

    def content(self, message_id: str):
        self.asked.append(message_id)
        said = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(said, Exception):
            raise said
        return said


GONE = Absent("not found")


@pytest.fixture
def b(tmp_path):
    business = Business(tmp_path)
    business.ask(use_policy)
    business.receive(content("own0", sent=True, to=(OWNER,), thread="own"))
    yield business                                  # the mailbox provides content (R3)
    business.recomputed()


def move(b: Business, seconds: float, box=None) -> None:
    b.ask(lambda c: tend(c, when(seconds), {SOURCE: box} if box else None, clock=lambda: T0))


def missing_content(b: Business, msg: str = "m1", to=(ALICE,), day: int = 2, cc=()) -> object:
    """*msg*'s metadata arrives and its content does not; returns the content."""
    md, ct = email(msg, sent=True, to=to, cc=cc, day=day)
    b.receive(md)
    return ct


def exhausted(b: Business, msg: str = "m1", **kw) -> object:
    """Its source says five times, on schedule, that the content is not there."""
    ct = missing_content(b, msg, **kw)
    box = Mailbox(GONE)
    for t in TIMES:
        move(b, t, box)
    assert wait(b, msg).state == "unresolved"
    b.decide(msg)                                   # on its metadata, as evidence allows (R3)
    return ct


def wait(b: Business, msg: str, what: str = "content"):
    return next(w for w in reversed(b.ask(waits, SOURCE, msg)) if w.missing == what)


def gaps(b: Business, member: str = ALICES) -> tuple:
    return b.ask(gaps_of, member)


def calls(b: Business) -> int:
    return b.sql("SELECT COUNT(*) FROM model_usage")[0][0]


# ══ 80–83: the ceiling, arrival, outages and promisees ═══════════════════════

def test_80_at_the_ceiling_the_wait_is_unresolved_retries_stop_and_later_writers_go_on(b) -> None:
    missing_content(b)
    b.sends("m2", (ALICE,), 3, says=[Says(QUOTE)])
    box = Mailbox(GONE)
    for t in TIMES[:4]:
        move(b, t, box)
        assert wait(b, "m1").state == "waiting"
        out = b.write("m2", NoWriter())
        assert out.status == "waiting" and "waits for its content" in out.why
    move(b, TIMES[4], box)
    w = wait(b, "m1")
    assert w.state == "unresolved" and w.missing == "content" and len(w.absences) == 5
    assert b.write("m2").status == "written" and b.states(A_ID) == [(QUOTE, "open")]
    for t in (TIMES[4] + DAY, TIMES[4] + 90 * DAY):
        move(b, t, box)
    assert len(box.asked) == 5


def test_81_what_arrives_after_all_closes_the_record_and_is_written_and_replayed(b) -> None:
    """A9: the unresolved record stays and is closed by a later one; the message is written as a
    late one, and each later message replayed once, in order."""
    ct = exhausted(b)
    b.sends("m2", (ALICE,), 3, does=FULFILLED)
    b.sends("m3", (ALICE,), 4, promise="no_promise")
    b.settle()
    assert b.states(A_ID) == []
    b.writer.says["m1"] = (Says(LIST),)
    b.receive(ct)
    move(b, TIMES[4] + DAY)
    w = wait(b, "m1")
    assert w.state == "arrived"
    assert [e.event for e in w.events][-2:] == ["unresolved", "arrived"]
    b.decide("m1")
    assert b.settle() == [("m1", "written"), ("m2", "written"), ("m3", "nothing")]
    assert b.states(A_ID) == [(LIST, "fulfilled")]
    move(b, TIMES[4] + DAY + 1)
    assert wait(b, "m1").state == "settled" and b.settle() == []


def test_82_a_model_outage_past_the_ceilings_time_leaves_the_message_owed(b) -> None:
    """A7: a failed model call is no missing information, however long it lasts."""
    b.sends("m1", (ALICE,), 2, says=[Says(LIST)])
    b.writer.fail = lambda kind, request: True
    for day in range(0, 30, 3):
        move(b, day * DAY)
        assert b.write("m1").status == "undecided"
    assert b.ask(waits, SOURCE, "m1") == [] and gaps(b) == ()
    b.writer.fail = None
    assert b.write("m1").status == "written"


def test_83_an_unresolved_promisee_leaves_the_others_untouched(b) -> None:
    unresolved_dave(b)
    b.sends("m1", (ALICE, DAVE), 2, says=[Says(LIST)])
    b.settle()
    before = b.history(A_ID)
    move(b, 0)
    assert wait(b, "m1", "promisee").state == "waiting"
    move(b, 6 * DAY)
    assert wait(b, "m1", "promisee").state == "unresolved"
    assert b.history(A_ID) == before and b.states(A_ID) == [(LIST, "open")]
    b.sends("m2", (ALICE,), 3, does=FULFILLED)                 # nothing waits for it
    assert b.write("m2").status == "written"


# ══ 86, 87, 89–91: the gap, who is told, and what no one may conclude ════════════════

def test_86_an_unresolved_signal_covers_no_one(b) -> None:
    """A10: no outcome at all, not even one that asserts nothing."""
    exhausted(b)
    assert b.write("m1", NoWriter()).status == "not_owed"
    assert b.outcomes("m1") == []
    assert b.ask(standing_signals) == []


def test_86_neither_does_one_whose_audience_is_undetermined(b) -> None:
    dispute(b.p, ALICE, B_ID)
    b.sends("m1", (ALICE,), 2, promise="no_promise")
    assert b.write("m1", NoWriter()).status == "not_owed" and b.outcomes("m1") == []


def test_87_the_next_passes_of_that_person_carry_the_gap_and_no_one_elses_do(b) -> None:
    """A12: a typed fact — a reference, when it was sent, what is missing — and no content."""
    exhausted(b)
    b.sends("m2", (ALICE, BOB), 3, says=[Says(QUOTE)])
    assert b.write("m2").status == "written"
    [matching] = b.writer.matchings                            # Alice's: Bob has nothing to match
    [gap] = matching.gaps
    assert gap.missing == "what it says" and gap.sent.startswith("Saturday 2 March 2024")
    assert gap.ref == gaps(b)[0].ref and "m1" not in dumped(matching.gaps[0])
    assert gap.ref not in dumped(b.writer.extracts[0])
    b.receive(content("m3", sent=False, frm=ALICE, cc=(BOB,), day=4))
    judge = Judge(work=False)
    b.ask(lambda c: discover(c, SOURCE, "m3", judge, b.now()))
    [told] = judge.of("participant")
    assert gap.ref in told and gap.ref not in judge.of("shared")[0]
    assert gaps(b, BOBS) == ()


def test_90_a_gap_is_not_unsettled(b) -> None:
    """A11: what is known stays visible and due, beside the marker."""
    b.sends("m0", (ALICE,), 1, says=[Says(LIST, due="2024-03-08")])
    b.settle()
    exhausted(b)
    later = "2024-04-01T00:00:00+00:00"
    assert b.ask(unsettled_counterparties) == frozenset()
    assert [d.contact_id for d in b.ask(due_commitments, later)] == [A_ID]
    [cid] = b.history(A_ID)
    b.p.run()
    found = b.ask(lambda c: recall_counterparty(c, Recaller([{
        "id": "x", "type": "world", "text": "t", "document_id": f"bc:{cid}",
        "tags": [f"ent:{A_ID}"]}]), b.p.bank, A_ID, "?"))
    assert [r.document_id for r in found.items] == [f"bc:{cid}"]
    [marker] = found.gaps
    assert marker.occurred_at.startswith("2024-03-02T09:00")
    assert marker.summary == "not known: what it says"
    assert b.ask(lambda c: recall_counterparty(c, Recaller([]), b.p.bank, B_ID, "?")).gaps == []


def test_90_the_timeline_marks_it_at_its_position_and_opens_to_no_content(b) -> None:
    b.sends("m0", (ALICE,), 1, says=[Says(LIST)])
    exhausted(b)
    b.sends("m2", (ALICE,), 3, promise="no_promise")
    entries = b.ask(timeline, A_ID)
    at = next(i for i, e in enumerate(entries) if e.kind == "information_gap")
    assert entries[at - 1].occurred_at <= entries[at].occurred_at < next(
        e.occurred_at for e in entries if e.handle.endswith(":c:m2"))
    opened = b.ask(read_scoped, A_ID, entries[at].handle)
    assert opened["record"] == {"occurred_at": entries[at].occurred_at,
                                "missing": "what it says", "state": "unresolved"}
    assert "content" not in opened and not any(
        e.kind == "information_gap" for e in b.ask(timeline, B_ID))


def test_89_a_reference_to_a_promise_olo_has_no_record_of_changes_nothing(b) -> None:
    """A13: matched to nothing and recorded as that; what is open stays open."""
    b.sends("m0", (ALICE,), 1, says=[Says(LIST)])
    b.settle()
    exhausted(b)
    real = b.writer.match
    b.writer.match = lambda r: Matching(real(r).matches, "double", "double", unknown_promise=True)
    b.sends("m2", (ALICE,), 3, body="As promised, here it is.")
    before = b.versions()
    assert b.write("m2").status == "nothing"
    assert b.versions() == before and b.states(A_ID) == [(LIST, "open")]
    assert b.sql("SELECT u.contact_id, o.canonical_id FROM commitment_unknown_promises u JOIN"
                 " commitment_outcomes o ON o.id=u.outcome_id") == [(A_ID, "m2")]
    assert b.sql("SELECT COUNT(*) FROM commitment_assertions a JOIN commitment_outcomes o ON"
                 " o.id=a.outcome_id WHERE o.canonical_id='m2'") == [(0,)]
    from olo.promises.health import summary as promises
    assert b.ask(promises)["unknown_promises"] == 1


def test_91_the_gap_ends_only_once_what_arrived_is_decided_written_and_replayed(b) -> None:
    ct = exhausted(b)
    b.sends("m2", (ALICE,), 3, does=FULFILLED)
    b.settle()
    ref = gaps(b)[0].ref

    def told() -> list[bool]:
        g = b.ask(lambda c: gather(c, SOURCE, "m9", b.now()))
        return [ALICES in g.gaps, any(e.handle == ref for e in b.ask(timeline, A_ID)),
                any(x["ref"] == ref for x in b.ask(summary)["gaps"])]
    b.receive(content("m9", sent=False, frm=ALICE, day=9))
    assert told() == [True] * 3
    b.writer.says["m1"] = (Says(LIST),)
    b.receive(ct)
    move(b, TIMES[4] + DAY)
    assert told() == [True] * 3 and gaps(b)[0].state == "arrived"      # here, not yet decided
    b.decide("m1")
    assert told() == [True] * 3                                        # not yet written
    b.write("m1")
    assert told() == [True] * 3                                        # its replay is owed
    b.settle()
    assert told() == [False] * 3 and b.ask(find, ref) is None
    move(b, TIMES[4] + DAY + 1)
    assert told() == [False] * 3


# ══ 92, 94–97: what counts, and what does not ════════════════════════════════

def test_92_twenty_retries_make_no_model_call(b) -> None:
    missing_content(b)
    box = Mailbox(TimeoutError("down"))
    for n in range(20):
        move(b, n * HOUR, box)
    assert len(box.asked) == 20 and calls(b) == 0
    assert b.sql("SELECT COUNT(*) FROM model_answers") == [(0,)]


def test_94_a_source_that_cannot_answer_never_ends_the_wait(b) -> None:
    """A15: past the ceiling's time and its count, C18 still holds and health names the source."""
    missing_content(b)
    b.sends("m2", (ALICE,), 3, says=[Says(QUOTE)])
    box = Mailbox(ConnectionError("unreachable"), Unanswered("rate limited"))
    for n in range(12):
        move(b, n * DAY, box)
    w = wait(b, "m1")
    assert w.state == "waiting" and w.absences == () and w.unanswered_since == when(0)
    assert len(w.events) == 1                                  # once per outage, not per attempt
    assert b.write("m2", NoWriter()).status == "waiting"
    said = [m for _, m in b.ask(conditions)]
    assert any(f"source {SOURCE} has not answered since {when(0)}" in m for m in said)
    assert b.ask(summary)["sources_unavailable"] == {SOURCE: when(0)}


def test_95_enough_absences_too_soon_do_not_end_the_wait(b) -> None:
    """The ceiling needs its least time too: the next attempt waits for it."""
    b.ask(lambda c: use_policy(c, RetryPolicy((1, 1, 1, 1), 6 * DAY, 6 * DAY)))
    missing_content(b)
    box = Mailbox(GONE)
    for n in range(12):
        move(b, n, box)
    w = wait(b, "m1")
    assert w.state == "waiting" and len(w.absences) == 5 and len(box.asked) == 5
    assert w.absences[-1].next_at == when(6 * DAY)
    move(b, 6 * DAY, box)
    assert wait(b, "m1").state == "unresolved" and len(box.asked) == 6


def test_96_a_model_outage_during_the_wait_changes_neither_count_nor_state(b) -> None:
    missing_content(b)
    b.sends("m2", (BOB,), 3, says=[Says(QUOTE)])
    b.writer.fail = lambda kind, request: True
    box = Mailbox(GONE)
    for n, t in enumerate(TIMES[:4], 1):
        assert b.write("m2").status == "undecided"
        move(b, t, box)
        assert (wait(b, "m1").state, len(wait(b, "m1").absences)) == ("waiting", n)


def test_97_only_the_owner_declares_a_source_lost(b) -> None:
    missing_content(b)
    b.sends("m2", (ALICE,), 3, says=[Says(QUOTE)])
    box = Mailbox(TimeoutError())
    move(b, 0, box)
    with pytest.raises(LossRefused):
        b.ask(lambda c: declare_lost(c, SOURCE, approved_by="ops@else.example", approval="x",
                                     now=AT))
    move(b, DAY, box)
    assert wait(b, "m1").state == "waiting"
    b.ask(lambda c: declare_lost(c, SOURCE, approved_by=OWNER_ID, approval="closed", now=AT))
    move(b, 2 * DAY, box)
    w = wait(b, "m1")
    assert (w.state, w.ended_by) == ("unresolved", "source lost")
    b.decide("m1")                                             # judged on what there is of it
    assert b.write("m2").status == "written"
    b.ask(lambda c: declare_restored(c, SOURCE, approved_by=OWNER_ID, approval="back", now=AT))
    move(b, 3 * DAY)
    assert wait(b, "m1").state == "waiting"


# ══ 105–109: the quiet period, and the approved schedule ═════════════════════

def undetermined(b: Business) -> None:
    dispute(b.p, ALICE, B_ID)
    b.receive(content("m1", sent=False, frm=ALICE, day=2))


def test_105_an_undetermined_audience_is_unresolved_after_six_quiet_days(b) -> None:
    """A18: nothing is asked of anyone; the last reading is made in the step that ends it."""
    undetermined(b)
    move(b, 0)
    move(b, 6 * DAY - 1)
    assert wait(b, "m1", "audience").state == "waiting"
    move(b, 6 * DAY)
    w = wait(b, "m1", "audience")
    assert (w.state, w.ended_by) == ("unresolved", "nothing relevant arrived")
    assert calls(b) == 0 and items(b.p) == 0


def test_105_the_final_evaluation_finds_what_has_just_settled(b) -> None:
    undetermined(b)
    move(b, 0)
    decide(b.p.db, SOURCE, "c:m1", A_ID)
    b.receive()
    move(b, 6 * DAY)
    assert wait(b, "m1", "audience").state == "arrived"


def claim(b: Business, email_: str, who: str) -> None:
    """Another source gives the address to *who*, decided as theirs or still in dispute."""
    def go(c):
        c.execute("INSERT INTO identifier_conflicts (identifier_type, identifier_value,"
                  " existing_contact_id, new_contact_id, source, detected_at)"
                  " VALUES ('email', ?, ?, ?, 'crm3', 'x')", (email_, A_ID, who))
        c.commit()
    b.ask(go)


def test_106_a_relevant_record_that_settles_nothing_starts_the_period_again(b) -> None:
    """On day five a third contact claims the address: unresolved no earlier than day eleven.
    A record about someone else on day eight changes nothing."""
    undetermined(b)
    move(b, 0)
    claim(b, ALICE, C_ID)
    move(b, 5 * DAY)
    move(b, 6 * DAY)
    assert wait(b, "m1", "audience").state == "waiting"
    claim(b, "nobody@else.example", C_ID)
    move(b, 8 * DAY)
    move(b, 11 * DAY - 1)
    assert wait(b, "m1", "audience").state == "waiting"
    move(b, 11 * DAY)
    assert wait(b, "m1", "audience").state == "unresolved"
    claim(b, ALICE, "cid_x0000000000000000009")                # A18: reversible
    move(b, 12 * DAY)
    assert wait(b, "m1", "audience").state == "waiting"


def failed_identity(b: Business, status: str, at: str) -> None:
    def go(c):
        c.execute("UPDATE signal_resolution SET identity_status=?, updated_at=? WHERE"
                  " signal_id='c:m1'", (status, at))
        c.commit()
    b.ask(go)


def test_107_a_failed_identity_run_suspends_the_period(b) -> None:
    """It ran two days, stopped for five, and needs four more once the run succeeds."""
    undetermined(b)
    move(b, 0)
    failed_identity(b, "failed", when(2 * DAY))
    move(b, 3 * DAY)
    move(b, 6 * DAY)
    assert wait(b, "m1", "audience").state == "waiting"
    failed_identity(b, "ambiguous", when(7 * DAY))
    move(b, 7 * DAY)
    move(b, 11 * DAY - 1)
    assert wait(b, "m1", "audience").state == "waiting"
    move(b, 11 * DAY)
    assert wait(b, "m1", "audience").state == "unresolved"


def test_107_so_does_an_unavailable_source(b) -> None:
    undetermined(b)
    move(b, 0)

    def ingest(status: str) -> None:
        def go(c):
            c.execute("UPDATE pipeline_health SET status=?, last_success_at=? WHERE"
                      " stage='ingest'", (status, when(DAY)))
            c.commit()
        b.ask(go)
    ingest("failed")
    move(b, 9 * DAY)
    assert wait(b, "m1", "audience").state == "waiting"
    ingest("ok")
    move(b, 10 * DAY)
    assert wait(b, "m1", "audience").state == "waiting"
    move(b, 15 * DAY)
    assert wait(b, "m1", "audience").state == "unresolved"


def test_108_the_fifth_absence_on_schedule_ends_it_and_the_fourth_does_not(b) -> None:
    missing_content(b)
    box = Mailbox(GONE)
    for n, t in enumerate(TIMES, 1):
        if n > 1:
            move(b, t - 1, box)                                # never asked early
            assert len(box.asked) == n - 1
        move(b, t, box)
        assert len(box.asked) == n
        assert wait(b, "m1").state == ("unresolved" if n == 5 else "waiting")


def test_109_an_outage_across_a_slot_uses_none(b) -> None:
    """The fourth counted attempt is made after recovery, and the fifth waits six days from it."""
    missing_content(b)
    box = Mailbox(GONE)
    for t in TIMES[:3]:
        move(b, t, box)
    box.answers = [TimeoutError()]
    for t in (TIMES[3], TIMES[3] + HOUR, TIMES[3] + DAY):
        move(b, t, box)
    assert len(wait(b, "m1").absences) == 3
    back = TIMES[3] + 2 * DAY
    box.answers = [GONE]
    move(b, back, box)
    w = wait(b, "m1")
    assert len(w.absences) == 4 and w.absences[-1].next_at == when(back + 6 * DAY)
    move(b, back + 6 * DAY - 1, box)
    assert wait(b, "m1").state == "waiting"
    move(b, back + 6 * DAY, box)
    assert wait(b, "m1").state == "unresolved"


# ══ The rest of A7–A9, A14, A15, and the operator ════════════════════════════

def test_the_collections_own_not_found_is_the_first_attempt(b) -> None:
    """The message may be judged on its metadata at once (R3); what it says is still asked for."""
    from olo.signals import NormalizedSignal
    missing_content(b)
    b.receive(NormalizedSignal(source=SOURCE, external_id="u:m1", kind="email.content_unavailable",
                               occurred_at=T0, subject=None,
                               payload={"message_id": "m1", "reason": "not found"}))
    assert b.ask(basis, SOURCE, "m1").representation == "metadata"
    move(b, 0)
    assert len(wait(b, "m1").absences) == 1 and len(gaps(b)) == 1


class Gmail:
    """The client's one read, as the real one answers: {} for a 404."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)

    def get_json(self, base: str, path: str, params: list):
        said = self.answers.pop(0)
        if isinstance(said, Exception):
            raise said
        return said


def test_what_the_mailbox_still_has_is_stored_and_the_message_goes_on(b) -> None:
    """A9, A14: through the Gmail reader: an error and a reply that is no message count for
    nothing, a 404 counts once, and what is found is an ordinary record of the mailbox."""
    from olo.adapters import SourceError
    missing_content(b)
    b.writer.says["m1"] = (Says(LIST),)
    box = GmailContent(SOURCE, Gmail(
        SourceError("google network"), {"kind": "odd"}, {},
        raw("m1", sent=True, to=(ALICE,), day=2, body="Please confirm the order.")))
    for t in (0, 1, 2):
        move(b, t, box)
    assert len(wait(b, "m1").absences) == 1
    move(b, 2 + MINUTE, box)
    cursor = b.sql("SELECT cursor FROM sync_checkpoints")
    b.receive()                                                # the worker settles its identity
    assert b.sql("SELECT COUNT(*) FROM signals WHERE external_id='c:m1'") == [(1,)]
    assert cursor != [] and b.ask(basis, SOURCE, "m1").representation == "content"
    b.decide("m1")
    b.settle()
    move(b, HOUR, box)
    assert wait(b, "m1").state == "settled" and gaps(b) == ()
    assert b.states(A_ID) == [(LIST, "open")]


def test_content_that_becomes_unreadable_is_a_new_wait(b) -> None:
    """Its written outcome stands for what was read (A10); the gap is the rest's."""
    ct = content("m1", sent=True, to=(ALICE,), day=2, body="A message.")
    b.sends("m1", (ALICE,), 2, says=[Says(LIST)])
    b.settle()
    lose_blob(b.p, "m1")
    move(b, 0)
    assert isinstance(b.ask(basis, SOURCE, "m1"), Waiting) and len(gaps(b)) == 1
    assert b.states(A_ID) == [(LIST, "open")]
    restore_blob(b.p, ct)
    move(b, 1)
    assert wait(b, "m1").state == "settled" and gaps(b) == ()
    lose_blob(b.p, "m1")
    move(b, 2)
    assert [w.state for w in b.ask(waits, SOURCE, "m1")] == ["settled", "waiting"]
    restore_blob(b.p, ct)


def test_a_damaged_copy_is_fetched_and_put_back(b) -> None:
    ct = content("m1", sent=True, to=(ALICE,), day=2, body="A message.")
    b.sends("m1", (ALICE,), 2, says=[Says(LIST)])
    b.settle()
    lose_blob(b.p, "m1")
    move(b, 0, Mailbox(Found((ct,))))
    assert b.ask(basis, SOURCE, "m1").representation == "content" and gaps(b) == ()
    lose_blob(b.p, "m1")
    other = content("m1", sent=True, to=(ALICE,), day=2, body="Another body.")
    move(b, 1, Mailbox(Found((other,))))                       # not the copy that was stored
    assert wait(b, "m1").unanswered_since == when(1) and len(gaps(b)) == 1


def test_content_the_owner_purged_is_never_fetched_back(b) -> None:
    from olo.store import purge_content
    b.sends("m1", (ALICE,), 2, says=[Says(LIST)])
    b.sends("m2", (ALICE,), 3, says=[Says(QUOTE)])
    b.ask(lambda c: purge_content(SOURCE, c))
    box = Mailbox(GONE)
    for n in range(3):
        move(b, n * DAY, box)
    assert box.asked == [] and wait(b, "m1").ended_by == "purged by the owner"
    assert len(gaps(b)) == 2 and b.ask(escalated) == []


def test_exhausted_information_since_activation_waits_on_a_person_and_makes_no_work(b) -> None:
    """Product policy: escalated to the operator, by opaque reference; history's is listed."""
    exhausted(b, "m1", day=2)
    missing_content(b, "m8", to=(CAROL,), day=8)               # still waited for: not escalated
    [ref] = [g.ref for g in b.ask(escalated)]
    assert b.ask(lambda c: processing(c)["awaiting_operator"])["information_gaps"] == 1
    said = [c for c in b.ask(assess, T0) if c.stage == "information"]
    assert any(ref in c.message and "need a person" in c.message for c in said)
    assert not any(ALICE in c.message or "m1" in c.message for c in said)
    assert items(b.p) == 0
    assert b.ask(find, ref).missing.canonical == "m1"          # the operator's way back to it
    b.ask(lambda c: activate(c, SOURCE, at="2024-03-05T00:00:00+00:00"))
    assert b.ask(escalated) == [] and b.ask(summary)["unresolved"] == 1


def test_the_operators_review_lists_what_never_arrived(b, monkeypatch, capsys) -> None:
    import argparse

    from olo.hermes_plugin import cli_operator
    from olo.store import connect
    exhausted(b)
    monkeypatch.setattr(cli_operator, "_conn", lambda: connect(b.p.db))
    cli_operator._cmd_review(argparse.Namespace())
    said = capsys.readouterr().out
    assert "never arrived: 1" in said and f"{SOURCE}/m1: not known: what it says" in said


def test_a_message_its_source_always_fails_on_holds_up_no_other(b) -> None:
    """Asked last once it went unanswered, so every other message still gets its attempts."""
    missing_content(b, "m1")
    missing_content(b, "m2", to=(BOB,))

    class Poisoned(Mailbox):
        def content(self, message_id: str):
            self.asked.append(message_id)
            if message_id == "m1":
                raise ValueError("a message it cannot return")
            return GONE
    box = Poisoned()
    for t in TIMES:
        move(b, t, box)
    move(b, TIMES[4] + DAY, box)
    move(b, TIMES[4] + 8 * DAY, box)
    assert wait(b, "m1").state == "waiting" and wait(b, "m2").state == "unresolved"


def test_without_an_approved_policy_nothing_is_retried_or_ended(tmp_path) -> None:
    b = Business(tmp_path)
    b.receive(content("own0", sent=True, to=(OWNER,), thread="own"))
    missing_content(b)
    box = Mailbox(GONE)
    for day in (0, 30):
        move(b, day * DAY, box)
    assert box.asked == [] and wait(b, "m1").state == "waiting"
    assert any("no approved retry policy" in m for _, m in b.ask(conditions))
    with pytest.raises(PolicyRefused):
        b.ask(lambda c: approve_policy(c, A19, approved_by="ops@else.example", approval="x",
                                       now=AT))


@pytest.mark.parametrize("bad", [((), 1, 1), ((2, 1), 1, 1), ((1,), 0, 1), ((1,), 1, 0),
                                 ((1.5,), 1, 1)])
def test_a_policy_is_whole_positive_seconds_that_lengthen(bad) -> None:
    with pytest.raises(PolicyRefused):
        RetryPolicy(*bad)


def test_the_record_of_a_wait_is_never_rewritten(b) -> None:
    exhausted(b)
    for table in ("information_waits", "information_wait_events", "wait_policies"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            b.ask(lambda c, t=table: c.execute(f"DELETE FROM {t}"))


def test_a_busy_source_stores_nothing_and_is_tried_again(b) -> None:
    from olo.store import acquire_run, finish_run
    ct = missing_content(b)
    run_id = b.ask(lambda c: acquire_run(SOURCE, "another", c, clock=lambda: T0))
    move(b, 0, Mailbox(Found((ct,))))
    assert b.sql("SELECT COUNT(*) FROM signals WHERE external_id='c:m1'") == [(0,)]
    assert wait(b, "m1").state == "waiting" and wait(b, "m1").events == ()
    b.ask(lambda c: finish_run(SOURCE, run_id, "succeeded", c, clock=lambda: T0))
    move(b, 1, Mailbox(Found((ct,))))
    assert b.sql("SELECT COUNT(*) FROM signals WHERE external_id='c:m1'") == [(1,)]
