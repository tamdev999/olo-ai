"""X2 commitment writing: what a message supports, and the state that follows from it (Fable's
C19.6), and the defects Neon's audit of 5155abecda reproduced (B1–B3, N1, N2).

Same paths as tests/olo/test_x2_promises.py: synthetic messages through the worker and
discovery, and a typed writer.  After every test here and there, each commitment's state
recomputed from the outcomes alone is its current version (``Business.recomputed``).
"""
from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

import pytest

from olo.memory.business_commitments import (
    CommitmentRefused,
    record_commitment,
    unsettled_counterparties,
)
from olo.promises import due
from olo.promises.effects import apply, ready
from olo.promises.health import summary
from olo.promises.passes import Asserted, judge
from olo.promises.passes import gather as gather_work
from olo.promises.records import Assertion, write_assertion
from olo.promises.requests import CHANGES, FULFILLED, NOT_IN_MESSAGE, WITHDRAWN
from tests.olo.promise_doubles import (
    Business,
    NoWriter,
    Says,
    dumped,
    found_received,
    leaves,
    redecided,
)
from tests.olo.test_x2_canonical import A_ID, B_ID, C_ID, message
from tests.olo.test_x2_discovery import D_ID, at, content
from tests.olo.test_x2_participants import ALICE, BOB, CAROL, DAVE, SOURCE, crm

pytestmark = pytest.mark.not_integration

LIST, QUOTE = "Send the price list.", "Send the quote."
FRIDAY, MONDAY = "2024-03-22", "2024-03-25"
DUE_FRIDAY, DUE_MONDAY = "2024-03-22T23:59:59+00:00", "2024-03-25T23:59:59+00:00"


@pytest.fixture
def b(tmp_path):
    business = Business(tmp_path)
    yield business
    business.recomputed()


def moves(c):
    """The message changes whatever commitment it is shown to its own promise."""
    return CHANGES, LIST


def replays(b: Business, msg: str) -> int:
    return b.sql("SELECT COUNT(*) FROM commitment_replays WHERE canonical_id=?", (msg,))[0][0]


def asserted(b: Business, msg: str) -> list[tuple]:
    """(contact, effect, promise, due) of everything *msg*'s outcomes assert, oldest first."""
    return b.sql("SELECT c.contact_id, a.effect, a.promise, a.due_at FROM commitment_assertions a"
                 " JOIN commitment_outcomes o ON o.id=a.outcome_id JOIN business_commitments c"
                 " ON c.id=a.commitment_id WHERE o.canonical_id=? ORDER BY o.id, c.contact_id",
                 (msg,))


# ══ The audit's defects ══════════════════════════════════════════════════════

def test_b1_a_promise_that_loses_its_maker_does_not_stay_kept(b) -> None:
    """B1, first scenario: m2 kept what m1 promised; m1 turns out to be the counterparty's."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.sends("m2", (ALICE,), 2, does=FULFILLED)
    b.settle()
    before = replays(b, "m2")
    found_received(b, "m1", (ALICE,), 1)
    b.settle()
    assert b.states(A_ID) == [(LIST, "retracted")]
    assert replays(b, "m2") == before + 1 and b.settle() == []


def test_b1_a_counterpartys_terms_do_not_survive_in_a_kept_promise(b) -> None:
    """B1, second scenario: m3 kept the promise on terms m2 gave it; m2 turns out to be the
    counterparty's."""
    b.sends("m1", (ALICE,), 1, says=[Says(QUOTE, due=FRIDAY)])
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], does=moves)
    b.sends("m3", (ALICE,), 3, does=FULFILLED)
    b.settle()
    before = replays(b, "m3")
    found_received(b, "m2", (ALICE,), 2)
    b.settle()
    [versions] = b.history(A_ID).values()
    assert versions[-1] == (QUOTE, DUE_FRIDAY, "fulfilled", "m3")
    assert replays(b, "m3") == before + 1


def test_b1_a_promise_no_longer_found_does_not_stay_kept(b) -> None:
    """B1, third scenario: m1 is judged again and no longer makes the promise m2 kept."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, (ALICE,))])
    b.sends("m2", (ALICE,), 2, does=FULFILLED)
    b.settle()
    before = replays(b, "m2")
    b.writer.says["m1"] = ()
    redecided(b)
    b.settle()
    assert b.states(A_ID) == [(LIST, "retracted")] and replays(b, "m2") == before + 1


def test_b1_a_late_change_equal_to_the_current_state_still_replays_what_follows(b) -> None:
    """B1's related check: the state before m3 changed, though the current one did not."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.settle()
    b.sends("m3", (ALICE,), 3, says=[Says(LIST, due=MONDAY)], does=moves)
    b.settle()
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], does=moves)
    b.write("m2")
    assert replays(b, "m3") == 1 and b.ask(unsettled_counterparties) == {A_ID}


def test_b2_a_party_who_left_holds_back_the_later_messages_to_them(b) -> None:
    """B2: while m1's retraction for Alice is owed, m2 waits; then it has nothing to keep."""
    b.sends("m1", (ALICE, BOB), 1, says=[Says(LIST)])
    b.write("m1")
    b.sends("m2", (ALICE,), 2, says=[Says(QUOTE)], does=lambda c: (
        FULFILLED if c.promise == LIST else None))
    leaves(b, "m1", ALICE, A_ID)
    out = b.write("m2", NoWriter())
    assert out.status == "waiting" and "owed its commitment outcome" in out.why
    b.settle()
    assert b.states(A_ID) == [(LIST, "retracted"), (QUOTE, "open")]
    assert b.states(B_ID) == [(LIST, "open")]


def test_b3_a_visible_persons_hidden_address_is_not_named_to_the_others(b) -> None:
    """B3: beside a visible address, a blind-copied one of the same person is in no request; on
    its own it is the audience, and names them."""
    hidden = "alice-private@home.example"
    crm(b.p.db, "crm1", datetime(2024, 2, 2, tzinfo=UTC), (A_ID, "Alice Able", (ALICE, hidden)),
        (B_ID, "Bob Baker", (BOB,)), (C_ID, "Carol Cole", (CAROL,)), snapshot=True)
    b.sends("m1", (ALICE, BOB), 1, bcc=(hidden,), says=[Says(LIST)])
    b.write("m1")
    [asked] = b.writer.extracts
    assert [p.who for p in asked.parties] == [ALICE, BOB]
    assert hidden not in dumped(asked)
    b.sends("m2", (), 2, bcc=(hidden,), says=[Says(QUOTE)])
    b.write("m2")
    assert [p.who for p in b.writer.extracts[-1].parties] == [hidden]
    assert (QUOTE, "open") in b.states(A_ID)


def unresolved_dave(b: Business) -> None:
    """Dave's address was held once and given up: it has no settled identity."""
    for month, address in ((2, DAVE), (3, "dave@elsewhere.example")):
        crm(b.p.db, "crm1", datetime(2024, month, 2, tzinfo=UTC),
            (A_ID, "Alice Able", (ALICE,)), (B_ID, "Bob Baker", (BOB,)),
            (C_ID, "Carol Cole", (CAROL,)), (D_ID, "Dave Dunn", (address,)), snapshot=True)


def test_n1_a_promisee_is_not_counted_once_the_message_is_the_counterpartys(b) -> None:
    """N1: nothing else would ever run for such a message, so its outcome stays the last one.
    It leaves the count as the direction is found, before the new decision."""
    unresolved_dave(b)
    b.sends("m1", (DAVE,), 1, says=[Says(LIST)])
    b.write("m1")
    assert b.ask(summary)["promisees_not_recorded"] == 1
    b.receive(message("m1", sent=True, to=(DAVE,), day=1, metadata_labels=["INBOX"])[0])
    assert b.ask(summary)["promisees_not_recorded"] == 0
    b.decide("m1")
    assert b.ask(due, SOURCE, "m1") is None
    assert b.ask(summary)["promisees_not_recorded"] == 0


def test_n1_a_promisee_is_not_counted_once_the_message_is_judged_to_promise_nothing(b) -> None:
    """N1's other form: judged again, and nothing calls for the writer."""
    unresolved_dave(b)
    b.sends("m1", (DAVE,), 1, says=[Says(LIST)])
    b.write("m1")
    redecided(b, to=(DAVE,), promise="cannot_tell")
    assert b.ask(summary)["promisees_not_recorded"] == 1           # its new run is still owed
    b.writer.says["m1"] = ()
    b.write("m1")
    assert b.ask(summary)["promisees_not_recorded"] == 0

    b.sends("m2", (DAVE,), 2, says=[Says(LIST)])
    b.write("m2")
    redecided(b, "m2", 2, "no_promise", to=(DAVE,))
    assert b.ask(summary)["promisees_not_recorded"] == 0


@pytest.mark.parametrize("day", ["2024-03-22", "20240322", "2024-W12-5"])
def test_n2_every_iso_form_of_a_day_is_due_by_its_end(b, day) -> None:
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, due=day)])
    b.write("m1")
    [[version]] = b.history(A_ID).values()
    assert version[1] == DUE_FRIDAY


def test_n2_a_compact_time_of_day_is_kept(b) -> None:
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, due="20240322T0900")])
    b.write("m1")
    [[version]] = b.history(A_ID).values()
    assert version[1] == "2024-03-22T09:00:00+00:00"


# ══ C19.6: the six cases ═════════════════════════════════════════════════════

def kept_twice(b: Business) -> None:
    """m1 makes a promise; m3 keeps it, and then m2, which arrived late, keeps it too."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, (ALICE,))])
    b.sends("m3", (ALICE,), 3, does=FULFILLED)
    b.settle()
    b.sends("m2", (ALICE,), 2, does=FULFILLED)
    b.settle()
    assert b.states(A_ID) == [(LIST, "fulfilled")]


def test_an_effect_already_current_is_recorded_without_a_version(b) -> None:
    """Case 1: m2's keeping, and m3's on its replay, change nothing and are on record."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.sends("m3", (ALICE,), 3, does=FULFILLED)
    b.settle()
    before = b.versions()
    b.sends("m2", (ALICE,), 2, does=FULFILLED)
    assert b.write("m2").status == "nothing"
    assert b.settle() == [("m3", "nothing")]
    assert b.versions() == before
    assert asserted(b, "m2") == [(A_ID, "fulfil", None, None)]
    assert asserted(b, "m3") == [(A_ID, "fulfil", None, None)] * 2


@pytest.mark.parametrize("first, second", [("m2", "m3"), ("m3", "m2")])
def test_a_promise_kept_twice_is_open_only_when_neither_keeping_stands(b, first, second) -> None:
    """Case 2."""
    kept_twice(b)
    before = b.versions()
    found_received(b, first, (ALICE,), int(first[1]))
    b.settle()
    assert b.states(A_ID) == [(LIST, "fulfilled")] and b.versions() == before
    found_received(b, second, (ALICE,), int(second[1]))
    b.settle()
    assert b.states(A_ID) == [(LIST, "open")]
    [versions] = b.history(A_ID).values()
    assert versions[-1] == (LIST, None, "open", "m1")


def test_a_message_whose_only_trace_is_an_assertion_must_still_account_for_it(b) -> None:
    """Case 3: no version names m2 and the commitment was already kept before it, yet judged
    again it is shown it, and an answer without it is refused."""
    kept_twice(b)
    b.sends("m1b", (ALICE,), 1, does=FULFILLED)                    # kept before m2, too
    b.settle()
    [versions] = b.history(A_ID).values()
    assert "m2" not in {v[3] for v in versions}
    redecided(b, "m2", 2, "no_promise")
    b.writer.forget()
    real, b.writer.match = b.writer.match, lambda r: dataclasses.replace(real(r), matches=())
    assert b.write("m2").status == "undecided"
    b.writer.match = real
    assert b.write("m2").status == "nothing"
    [shown] = b.writer.matchings[-1].commitments
    assert (shown.status, shown.recorded_from_this_message) == ("fulfilled", "kept it")


def test_a_second_outcome_that_drops_an_assertion_removes_its_effect(b) -> None:
    """Case 4: m2's new date is gone and m3's keeping stays."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, due=FRIDAY)])
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], does=moves)
    b.sends("m3", (ALICE,), 3, does=FULFILLED)
    b.settle()
    [cid] = b.history(A_ID)
    assert b.history(A_ID)[cid][-1] == (LIST, DUE_MONDAY, "fulfilled", "m3")
    b.writer.says["m2"], b.writer.does["m2"] = (), NOT_IN_MESSAGE
    redecided(b, "m2", 2, "no_promise")
    assert b.write("m2").status == "written"
    assert b.history(A_ID)[cid][-1] == (LIST, DUE_FRIDAY, "fulfilled", "m3")
    assert b.sql("SELECT derived_by FROM business_commitment_versions ORDER BY id DESC"
                 " LIMIT 1")[0][0].startswith("olo rule")


def test_the_outcomes_alone_reproduce_every_current_version(b) -> None:
    """Case 5, on one long history (and after every test: the fixture)."""
    kept_twice(b)
    b.sends("m4", (ALICE, BOB), 4, says=[Says(QUOTE, due=FRIDAY)])
    b.sends("m5", (ALICE, BOB), 5, says=[Says(LIST, due=MONDAY)],
            does=lambda c: (CHANGES, LIST) if c.promise == QUOTE else None)
    b.sends("m6", (BOB,), 6, does=WITHDRAWN)
    b.settle()
    found_received(b, "m5", (ALICE, BOB), 5)
    b.settle()
    redecided(b, "m1", 1)
    b.settle()
    assert b.recomputed() == {
        (A_ID, LIST, None, "fulfilled"), (A_ID, QUOTE, DUE_FRIDAY, "open"),
        (B_ID, QUOTE, DUE_FRIDAY, "withdrawn")}


def test_without_its_maker_a_commitment_is_retracted_and_takes_no_assertion(b) -> None:
    """Case 6."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.sends("m2", (ALICE,), 2, does=FULFILLED)
    b.settle()
    [cid] = b.history(A_ID)
    found_received(b, "m1", (ALICE,), 1)
    b.write("m1", NoWriter())
    assert b.history(A_ID)[cid][-1][2:] == ("retracted", "m1")     # m2's keeping still stands
    b.sends("m3", (ALICE,), 3, says=[Says(QUOTE)])

    def forced(c):
        owed = due(c, SOURCE, "m2")
        work = gather_work(c, SOURCE, "m2", ready(c, SOURCE, "m2", owed))
        plan = judge(c, work, b.writer)
        rogue = Asserted(A_ID, cid, Assertion("fulfil", None, None, "t"))
        with pytest.raises(CommitmentRefused, match="retracted"):
            apply(c, work, dataclasses.replace(plan, asserted=(*plan.asserted, rogue)), at(30))
    b.ask(forced)
    b.settle()
    assert b.states(A_ID) == [(LIST, "retracted"), (QUOTE, "open")]


def test_a_change_without_its_maker_becomes_a_promise_of_its_own(b) -> None:
    """C19.6c: m2's new terms do not stand in for the making of it.  The commitment is retracted
    at once, and m2's replay records what it promised as its own."""
    b.sends("m1", (ALICE,), 1, says=[Says(QUOTE)])
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], does=moves)
    b.settle()
    [first] = b.history(A_ID)
    found_received(b, "m1", (ALICE,), 1)
    b.write("m1", NoWriter())
    assert b.history(A_ID)[first][-1] == (LIST, DUE_MONDAY, "retracted", "m1")
    b.settle()
    [second] = set(b.history(A_ID)) - {first}
    assert b.history(A_ID)[second] == [(LIST, DUE_MONDAY, "open", "m2")]


# ══ C19.6b: per signal and counterparty ══════════════════════════════════════

def joint(b: Business) -> None:
    """m3 moves both people's promise to Monday."""
    b.sends("m1", (ALICE, BOB), 1, says=[Says(LIST, (ALICE, BOB), due=FRIDAY)])
    b.sends("m3", (ALICE, BOB), 3, says=[Says(LIST, (ALICE, BOB), due=MONDAY)],
            does=lambda c: moves(c) if c.promise == LIST else None)
    b.settle()


def standing(b: Business, msg: str, contact: str) -> list[tuple]:
    """What *msg* asserts on *contact*'s commitments now: those of its last outcome to cover
    them."""
    return b.sql(
        "SELECT a.effect, a.due_at FROM commitment_assertions a JOIN business_commitments c ON"
        " c.id=a.commitment_id WHERE c.contact_id=? AND a.outcome_id=(SELECT MAX(o.id) FROM"
        " commitment_outcomes o, json_each(o.contacts) k WHERE o.canonical_id=? AND"
        " k.value=c.contact_id)", (contact, msg))


@pytest.mark.parametrize("again", ["the same", "nothing"])
def test_a_replay_for_one_person_replaces_only_their_assertions(b, again) -> None:
    """Cases 1 and 2 of the clarification: Alice's are asserted anew, or dropped when the
    replay finds nothing; Bob's stand as they were, and so do his commitments."""
    joint(b)
    bobs = b.history(B_ID)
    b.sends("m2", (ALICE,), 2, says=[Says(QUOTE)])
    if again == "nothing":
        b.writer.says["m3"], b.writer.does["m3"] = (), NOT_IN_MESSAGE
    b.write("m2")
    b.settle()
    [covered] = b.sql("SELECT contacts FROM commitment_outcomes WHERE canonical_id='m3'"
                      " ORDER BY id DESC LIMIT 1")
    assert covered == (f'["{A_ID}"]',)
    moved = [("update", DUE_MONDAY)]
    assert standing(b, "m3", A_ID) == ([] if again == "nothing" else moved)
    assert standing(b, "m3", B_ID) == moved and b.history(B_ID) == bobs
    [alices] = [v[-1] for v in b.history(A_ID).values() if v[0][0] == LIST]
    assert alices[1] == (DUE_FRIDAY if again == "nothing" else DUE_MONDAY)


def test_a_full_rederivation_replaces_everyones_assertions(b) -> None:
    """Case 3 of the clarification, after a replay that covered Alice alone."""
    joint(b)
    b.sends("m2", (ALICE,), 2, says=[Says(QUOTE)])
    b.settle()
    b.writer.says["m3"], b.writer.does["m3"] = (), NOT_IN_MESSAGE
    redecided(b, "m3", 3, "no_promise", to=(ALICE, BOB))
    b.settle()
    assert standing(b, "m3", A_ID) == standing(b, "m3", B_ID) == []
    assert [v[-1][1] for v in b.history(B_ID).values()] == [DUE_FRIDAY]


def test_a_repeat_asserts_nothing_and_a_change_to_the_same_terms_does(b) -> None:
    """C19.6a: a repeat makes, changes, keeps and takes back nothing; a change stands on its
    own, even one that comes to the terms the commitment has."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.sends("m2", (ALICE,), 2, says=[Says(LIST)])
    b.sends("m3", (ALICE,), 3, says=[Says(LIST)], does=moves)
    b.settle()
    assert b.versions() == 1
    assert asserted(b, "m2") == [] and asserted(b, "m3") == [(A_ID, "update", LIST, None)]


def test_a_message_read_again_as_a_repeat_no_longer_keeps_the_promise(b) -> None:
    """C16, C19.6b: "repeats" replaces what the message was recorded as doing."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.sends("m2", (ALICE,), 2, does=FULFILLED)
    b.settle()
    b.writer.says["m2"], b.writer.does["m2"] = (Says(LIST, (ALICE,)),), None
    redecided(b, "m2", 2)
    b.settle()
    assert b.states(A_ID) == [(LIST, "open")]


def test_only_the_businesss_own_message_to_them_may_assert_anything(b) -> None:
    """I7: refused where it is recorded, whatever the writer was asked."""
    b.sends("m1", (ALICE, BOB), 1, says=[Says(LIST, (ALICE,))])
    b.write("m1")
    b.receive(content("m2", sent=False, frm=ALICE, day=2), content("m3", sent=True, to=(BOB,),
                                                                   day=3))
    [cid] = b.history(A_ID)
    for handle, contact, why in (("c:m2", A_ID, "business-side"), ("c:m3", A_ID, "verified"),
                                 ("c:m1", B_ID, "counterparty does not change")):
        with pytest.raises(CommitmentRefused, match=why):
            b.ask(write_assertion, 1, cid, contact, Assertion("fulfil", None, None, "t"),
                  f"sig:{SOURCE}:{handle}")


def test_a_message_that_turns_out_to_be_the_counterpartys_does_not_stop_an_earlier_one(
        b) -> None:
    """C20.6, case 61 (the audit's window C): m2 is settled before m3's invalidation, sees
    nothing of m3's keeping, and writes no version that rests on it."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, due=FRIDAY)])
    b.sends("m3", (ALICE,), 3, does=FULFILLED)
    b.settle()
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], does=moves)
    found_received(b, "m3", (ALICE,), 3)
    assert b.write("m2").status == "written"
    [versions] = b.history(A_ID).values()
    assert versions[-1] == (LIST, DUE_MONDAY, "open", "m2")
    b.settle()
    assert list(b.history(A_ID).values()) == [versions]


def test_a_commitment_recorded_directly_is_not_the_writers_nor_the_reverse(b) -> None:
    """It has no assertions to derive a state from: it is neither shown nor changed, and one of
    the writer's takes no direct version."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.write("m1")
    [written] = b.history(A_ID)

    def record(c, cid: str, status: str):
        return record_commitment(c, cid, contact_id=A_ID, promise=QUOTE, status=status,
                                 source_handle=f"sig:{SOURCE}:c:m1", derived_by="t",
                                 recorded_at=at(5))
    b.ask(record, "bc_direct", "open")
    with pytest.raises(CommitmentRefused, match="writer's"):
        b.ask(record, written, "withdrawn")
    b.sends("m2", (ALICE,), 2, does=FULFILLED)
    b.settle()
    assert [c.commitment_id for r in b.writer.matchings for c in r.commitments] == [written]
    assert b.states(A_ID) == [(LIST, "fulfilled"), (QUOTE, "open")]


def test_a_replay_that_changes_a_commitment_causes_no_other(b) -> None:
    """C19.4: m3 no longer keeps the promise on its replay; m4 was owed one already, by m2."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.sends("m3", (ALICE,), 3, does=FULFILLED)
    b.sends("m4", (ALICE,), 4)
    b.settle()
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], does=moves)
    b.write("m2")
    owed = b.sql("SELECT * FROM commitment_replays")
    b.writer.does["m3"] = None
    assert b.settle() == [("m3", "written"), ("m4", "nothing")]
    assert b.sql("SELECT * FROM commitment_replays") == owed
    assert b.states(A_ID) == [(LIST, "open")]
