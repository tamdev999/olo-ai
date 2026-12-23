"""X2 commitment writing: what a message asserts counts only while the message supports it, by the
records as they now stand (Fable's C20.1–C20.7, cases 56–67), and the defect Neon's audit of
9980fd3485 reproduced (F1, windows A, B and C).

Same paths as tests/olo/test_x2_promises.py.  A "disagreeing record" is the message's metadata
saying it was received: stored beside content that says it was sent, it makes the message the
counterparty's (R12) from that moment.  Recall is asked of a server double that keeps and
returns every document and observation it was ever given and not told to delete.
"""
from __future__ import annotations

import shutil
import sqlite3

import pytest

from olo.canonical import owed
from olo.discovery import gather
from olo.memory.business_commitments import (
    CommitmentRefused,
    CommitmentState,
    append_version,
    due_commitments,
    unsettled_counterparties,
)
from olo.memory.documents import counterparty_documents
from olo.memory.recall import recall_counterparty
from olo.promises import due, settle_by_rule, settle_owed, write_commitments
from olo.promises.effects import apply, ready
from olo.promises.health import conditions, summary
from olo.promises.passes import gather as gather_work
from olo.promises.passes import take_back
from olo.promises.records import DECISION, WRITTEN, write_outcome
from olo.promises.requests import CHANGES, FULFILLED, WITHDRAWN
from olo.store import (
    acquire_run,
    connect,
    ensure_signal_resolution,
    finish_run,
    get_checkpoint,
    ingest_batch,
)
from tests.olo.promise_doubles import (
    Business,
    Decider,
    NoWriter,
    Says,
    disagreeing,
    dumped,
    leaves,
    redecided,
)
from tests.olo.test_x2_canonical import A_ID, B_ID
from tests.olo.test_x2_discovery import Crashing, at, content, email
from tests.olo.test_x2_participants import ALICE, BOB, SOURCE
from tests.olo.test_x2_replacement import Delta

pytestmark = pytest.mark.not_integration

CAR, LIST, QUOTE = "Deliver a free car.", "Send the price list.", "Send the quote."
FRIDAY, MONDAY = "2024-03-22", "2024-03-25"
DUE_FRIDAY, DUE_MONDAY = "2024-03-22T23:59:59+00:00", "2024-03-25T23:59:59+00:00"
LATER = "2024-04-01T00:00:00+00:00"


@pytest.fixture
def b(tmp_path):
    business = Business(tmp_path)
    business.p.hindsight = Delta()
    yield business
    business.recomputed()


def pending(b: Business, *signals) -> None:
    """The records are stored and queued for the identity stage, which has not run."""
    stored(b, *signals)
    b.ask(ensure_signal_resolution, list(signals), SOURCE, at(1))


def moves(c):
    return CHANGES, LIST


def stored(b: Business, *signals) -> None:
    """The records are stored and nothing else runs: no identity stage, discovery or writer."""
    def ingest(c):
        run_id = acquire_run(SOURCE, "test:1:0", c)
        cursor = get_checkpoint(SOURCE, c)
        assert ingest_batch(SOURCE, run_id, signals, f"{cursor}+", cursor, c)[0] == len(signals)
        finish_run(SOURCE, run_id, "succeeded", c)
    b.ask(ingest)


def by_rule(b: Business) -> list[tuple[str, str]]:
    return [(msg, out.status) for _, msg, out in b.ask(lambda c: settle_by_rule(c, b.now()))]


def unsettled(b: Business) -> frozenset:
    return b.ask(unsettled_counterparties)


def rows(b: Business, contact: str) -> list[list[tuple]]:
    """Every stored row of the contact's commitments: versions, then assertions."""
    return [b.sql(f"SELECT t.* FROM {table} t JOIN business_commitments c ON"
                  " c.id=t.commitment_id WHERE c.contact_id=? ORDER BY 1, 2", (contact,))
            for table in ("business_commitment_versions", "commitment_assertions")]


def visible(b: Business) -> dict:
    """What each reader of Alice's commitments is given now."""
    def look(c):
        found = gather(c, SOURCE, "m9", at(1))
        return {
            "clock": [d.commitment_id for d in due_commitments(c, LATER)],
            "context": list(found.shared.counterparty.open_commitments),
            "memory": [d["document_id"] for d in counterparty_documents(c, "s")
                       if d["document_id"].startswith("bc:")],
            "open work": found.open_work,
            "unsettled": summary(c)["counterparties_unsettled"]}
    return b.ask(look)


def recalled(b: Business, contact: str = A_ID) -> dict[str, list[str]]:
    """What recall returns for them, by kind: commitments, and what Hindsight learned."""
    found = b.ask(lambda c: recall_counterparty(c, b.p.hindsight, b.p.bank, contact, "?")).items
    return {"commitments": [r.document_id for r in found if (r.document_id or "").startswith("bc:")],
            "learned": [r.text for r in found if r.type == "observation"]}


NOTHING = {"clock": [], "context": [], "memory": [], "open work": True, "unsettled": 1}


def promised(b: Business, read: bool = True, **kw) -> str:
    """The audit's setup: m1 promised Alice a car, long due; m9 is her latest message.  Returns
    the commitment's id."""
    b.sends("m1", (ALICE,), 1, says=[Says(CAR, (ALICE,), due=FRIDAY)], **kw)
    b.settle()
    b.receive(content("m9", sent=False, frm=ALICE, day=9))
    if read:
        b.decide("m9")                                             # unread, it holds the clock (A44)
    [cid] = b.history(A_ID)
    return cid


def projected(b: Business, cid: str) -> None:
    """The commitment is in the bank, with an observation citing it and one that does not."""
    b.p.run()
    b.p.run()
    b.p.hindsight.observe(b.p.bank, "A car is promised", f"bc:{cid}")
    b.p.hindsight.observe(b.p.bank, "Alice expects the car", f"sig:{SOURCE}:c:m9")
    assert recalled(b) == {"commitments": [f"bc:{cid}"],
                           "learned": ["A car is promised", "Alice expects the car"]}


# ══ 56: withheld from the moment the record is stored ════════════════════════

def test_a_stored_disagreement_alone_withholds_the_commitment_everywhere(b) -> None:
    """Case 56 (window A): nothing but the record is stored.  Recall gives neither the
    commitment, which the server still holds, nor anything learned."""
    cid = promised(b)
    projected(b, cid)
    before = visible(b)
    assert (before["clock"], before["memory"], before["unsettled"]) == ([cid], [f"bc:{cid}"], 0)
    assert CAR in before["context"][0]
    versions = b.versions()
    stored(b, disagreeing("m1", (ALICE,), 1))
    assert visible(b) == NOTHING and unsettled(b) == {A_ID}
    assert b.ask(unsettled_counterparties, B_ID) == frozenset()
    assert recalled(b) == {"commitments": [], "learned": []}
    assert f"bc:{cid}" in b.p.hindsight.docs(b.p.bank)             # still on the server
    assert b.versions() == versions                                # and nothing was written
    s = b.ask(summary)
    assert (s["invalidations_owed"], s["replays_owed"]) == (1, 0)
    assert any("1 message(s) no longer support" in text for _, text in b.ask(conditions))


def test_the_judge_is_told_only_that_jev_may_not_dismiss(b) -> None:
    """Case 56, M7, through discovery itself."""
    promised(b, read=False)
    stored(b, disagreeing("m1", (ALICE,), 1))
    judge = Decider()
    b.decide("m9", judge=judge)
    assert judge.requests[-1].jev_may_dismiss is False
    assert CAR not in dumped(judge.requests[-1].context.counterparty)


def test_it_stays_withheld_after_discovery_decides_and_before_anything_else(b) -> None:
    """Window B."""
    cid = promised(b)
    projected(b, cid)
    b.receive(disagreeing("m1", (ALICE,), 1))
    b.decide("m1")
    assert b.ask(owed, SOURCE, "m1") is None
    assert visible(b) == NOTHING and recalled(b) == {"commitments": [], "learned": []}


# ══ 57–60: the invalidation ══════════════════════════════════════════════════

def test_without_a_model_or_budget_the_commitment_is_retracted(b) -> None:
    """Case 57: the writer's every call fails, as with no model or no budget, and discovery
    never decides.  Code alone takes no writer at all."""
    cid = promised(b)
    b.sends("m5", (ALICE,), 5, says=[Says(QUOTE)])
    stored(b, disagreeing("m1", (ALICE,), 1))
    b.writer.fail = lambda kind, request: True
    assert b.settle()[0] == ("m1", "written")
    assert b.history(A_ID)[cid][-1] == (CAR, DUE_FRIDAY, "retracted", "m1")
    assert b.writer.asked("m1") == (1, 0)                          # when it was first written
    assert b.sql("SELECT COUNT(*) FROM processed_signals WHERE canonical_id='m1'") == [(1,)]
    b.writer.fail = None


def test_it_waits_for_no_decision_and_no_earlier_message(b) -> None:
    """Case 58: m1's own decision is owed, and so is m0's, an earlier message to her."""
    cid = promised(b)
    b.sends("m0", (ALICE,), 1, decide=False)
    b.receive(disagreeing("m1", (ALICE,), 1))
    assert b.ask(owed, SOURCE, "m1") == "direction changed"
    assert b.ask(owed, SOURCE, "m0") == "undecided"
    assert by_rule(b) == [("m1", "written")]
    assert b.history(A_ID)[cid][-1][2] == "retracted" and unsettled(b) == frozenset()
    assert recalled(b)["commitments"] == []


def test_every_invalidation_runs_before_any_writer(b) -> None:
    """C20.4: m2's writer is owed and m5, later, is the counterparty's: m5 goes first."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, (ALICE,))])
    b.sends("m5", (ALICE,), 5, does=FULFILLED)
    b.settle()
    b.sends("m2", (ALICE,), 2, says=[Says(QUOTE)])
    b.receive(disagreeing("m5", (ALICE,), 5))
    assert b.settle()[0] == ("m5", "written")
    assert b.states(A_ID) == [(LIST, "open"), (QUOTE, "open")]


def test_the_same_facts_write_one_outcome(b) -> None:
    """Case 59: it names the facts; run again it owes nothing, judged already it is stale, and
    the database refuses a second."""
    promised(b)
    stored(b, disagreeing("m1", (ALICE,), 1))

    def twice(c):
        work = gather_work(c, SOURCE, "m1", due(c, SOURCE, "m1"))
        plan = take_back(work)
        assert apply(c, work, plan, at(30)) and not apply(c, work, plan, at(31))
        assert settle_by_rule(c, at(32)) == [] and due(c, SOURCE, "m1") is None
        with pytest.raises(sqlite3.IntegrityError):
            write_outcome(c, SOURCE, "m1", work.due.seq, work.due.cause, WRITTEN, at(33))
    b.ask(twice)
    assert b.outcomes("m1") == [(DECISION, "written"),
                                (f"invalidation:received:parties:{A_ID}", "written")]


def test_changed_facts_are_another_outcome(b) -> None:
    """C20.5: Bob leaves, then the message is the counterparty's: two invalidations of one
    decision."""
    b.sends("m1", (ALICE, BOB), 1, says=[Says(LIST)])
    b.settle()
    leaves(b, "m1", BOB, B_ID)
    assert by_rule(b) == [("m1", "written")]
    b.receive(disagreeing("m1", (ALICE, BOB), 1))
    assert by_rule(b) == [("m1", "written")]
    causes = [cause for cause, _ in b.outcomes("m1")]
    assert causes == [DECISION, f"invalidation:sent:parties:{A_ID}",
                      f"invalidation:received:parties:{','.join(sorted((A_ID, B_ID)))}"]
    assert b.sql("SELECT DISTINCT seq FROM commitment_outcomes") == [(1,)]
    assert b.states(A_ID) == b.states(B_ID) == [(LIST, "retracted")]


def test_the_invalidation_and_its_replays_commit_together(b, tmp_path) -> None:
    """Case 60: stopped at each write in turn, nothing is left and it stays withheld; the retry
    leaves what an uninterrupted run leaves."""
    b.sends("m1", (ALICE, BOB), 1, says=[Says(LIST)])
    b.sends("m2", (ALICE, BOB), 2, does=FULFILLED)
    b.settle()
    stored(b, disagreeing("m1", (ALICE, BOB), 1))
    tables = ("business_commitment_versions", "commitment_outcomes", "commitment_assertions",
              "commitment_replays", "commitment_replays_settled")

    def left(c) -> dict[str, int]:
        return {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}

    def attempt(db, at_write: int) -> int:
        c = Crashing(connect(db), at_write)
        try:
            settle_by_rule(c, at(40))
            return c.writes
        finally:
            c.close()
    before = b.ask(left)
    shutil.copy(b.p.db, tmp_path / "whole.db")
    writes = attempt(tmp_path / "whole.db", 10 ** 9)
    whole = connect(tmp_path / "whole.db")
    after = left(whole)
    whole.close()
    assert after["commitment_replays"] == before["commitment_replays"] + 2 and writes >= 5
    for n in range(1, writes + 1):
        db = tmp_path / f"crash{n}.db"
        shutil.copy(b.p.db, db)
        with pytest.raises(RuntimeError, match="crash"):
            attempt(db, n)
        c = connect(db)
        assert left(c) == before and unsettled_counterparties(c) == {A_ID, B_ID}, n
        c.close()
        attempt(db, 10 ** 9)
        c = connect(db)
        assert left(c) == after and unsettled_counterparties(c) == {A_ID, B_ID}, n
        c.close()


# ══ 61–63: nothing rests on what is not supported ════════════════════════════

def test_an_earlier_message_judged_again_rests_on_nothing_unsupported(b) -> None:
    """Case 61 (window C), as the audit ran it: m0 is judged again while m1, later, is found to
    be the counterparty's and not yet invalidated."""
    b.sends("m0", (ALICE,), 1, says=[Says(LIST, due=FRIDAY)])
    b.sends("m1", (ALICE,), 2, does=FULFILLED)
    b.settle()
    [cid] = b.history(A_ID)
    stored(b, disagreeing("m1", (ALICE,), 2))
    b.writer.says["m0"] = (Says(LIST, due=MONDAY),)
    b.writer.does["m0"] = moves
    redecided(b, "m0", 1)
    b.writer.forget()
    assert b.write("m0").status == "written"                       # m0 alone: not m1's run
    assert b.history(A_ID)[cid][-1] == (LIST, DUE_MONDAY, "open", "m0")
    assert all("m1" != v[3] for v in b.history(A_ID)[cid][2:])
    b.settle()
    assert b.states(A_ID) == [(LIST, "open")]


def test_the_store_refuses_a_version_whose_message_does_not_support_it(b) -> None:
    """Case 61: whoever asks.  Not the business's, or not addressed to the counterparty, who was
    blind-copied beside someone, visible or not; a retraction, which says nothing is supported, may name the message it takes back."""
    cid = promised(b)
    b.sends("m2", (ALICE,), 2, bcc=(BOB,), says=[Says(QUOTE)])
    b.sends("m3", (BOB,), 3, says=[Says(QUOTE)])
    b.sends("m4", (), 4, bcc=(ALICE, BOB))
    b.settle()
    [bobs] = b.history(B_ID)
    stored(b, disagreeing("m1", (ALICE,), 1))

    def version(c, commitment: str, contact: str, msg: str, status: str):
        return append_version(c, commitment, contact, CommitmentState(CAR, None, status),
                              source_handle=f"sig:{SOURCE}:c:{msg}", derived_by="t",
                              recorded_at=at(5), outcome_id=1)
    before = b.versions()
    with pytest.raises(CommitmentRefused, match="business-side"):
        b.ask(version, cid, A_ID, "m1", "open")
    for msg in ("m2", "m4"):
        with pytest.raises(CommitmentRefused, match="not addressed"):
            b.ask(version, bobs, B_ID, msg, "open")
    assert b.versions() == before
    assert b.ask(version, cid, A_ID, "m1", "retracted").status == "retracted"
    by_rule(b)


def test_a_change_the_counterparty_wrote_is_undone_by_code_alone(b) -> None:
    """Case 62."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST, due=FRIDAY)])
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], does=moves)
    b.settle()
    stored(b, disagreeing("m2", (ALICE,), 2))
    assert by_rule(b) == [("m2", "written")]
    [versions] = b.history(A_ID).values()
    assert versions == [(LIST, DUE_FRIDAY, "open", "m1"), (LIST, DUE_MONDAY, "open", "m2"),
                        (LIST, DUE_FRIDAY, "open", "m1")]
    assert unsettled(b) == frozenset() and b.settle() == []


@pytest.mark.parametrize("had", ["something asserted", "nothing asserted"])
def test_a_replay_owed_by_a_message_found_to_be_the_counterpartys_asks_nothing(b, had) -> None:
    """Case 63: m2 is owed a replay when its disagreeing record arrives."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.settle()
    if had == "something asserted":
        b.sends("m3", (ALICE,), 3, does=FULFILLED)
    else:
        b.sends("m3", (ALICE,), 3, says=[Says(LIST)])              # a repeat asserts nothing
    b.settle()
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], does=moves)
    b.write("m2")
    assert b.sql("SELECT canonical_id FROM commitment_replays") == [("m3",)]
    stored(b, disagreeing("m3", (ALICE,), 3))
    b.writer.forget()
    assert by_rule(b)[0][0] == "m3" and unsettled(b) == frozenset()
    assert b.writer.extracts == [] == b.writer.matchings
    last, = b.sql("SELECT MAX(o.id), (SELECT COUNT(*) FROM commitment_assertions a WHERE"
                  " a.outcome_id=MAX(o.id)) FROM commitment_outcomes o WHERE canonical_id='m3'")
    assert last[1] == 0 and b.states(A_ID) == [(LIST, "open")]


# ══ 64: continuously withheld until the last replay settles ══════════════════

def test_withheld_from_the_record_to_the_last_replay(b) -> None:
    """Case 64: looked at after every step, and by recall; the projection runs in between."""
    cid = promised(b)
    b.sends("m3", (ALICE,), 3, says=[Says(QUOTE, (ALICE,), due=FRIDAY)])
    b.sends("m4", (ALICE,), 4, does=lambda c: WITHDRAWN if c.promise == CAR else None)
    b.settle()
    projected_quote = next(c for c, v in b.history(A_ID).items() if v[-1][0] == QUOTE)
    b.p.run()
    b.p.run()
    b.p.hindsight.observe(b.p.bank, "Alice expects the car", f"sig:{SOURCE}:c:m9")
    assert set(recalled(b)["commitments"]) == {f"bc:{cid}", f"bc:{projected_quote}"}

    def withheld() -> None:
        assert visible(b) == NOTHING and unsettled(b) == {A_ID}
        assert recalled(b) == {"commitments": [], "learned": []}
    stored(b, disagreeing("m1", (ALICE,), 1))
    withheld()
    b.p.run()                                                      # identity, and the projection
    withheld()
    assert by_rule(b) == [("m1", "written")]
    withheld()
    b.decide("m1")
    withheld()
    b.p.run()
    b.p.run()
    b.p.hindsight.observe(b.p.bank, "Alice expects the car", f"sig:{SOURCE}:c:m9")
    withheld()
    for msg in ("m3", "m4"):                                       # its two replays, in order
        assert b.write(msg).settled
        assert (unsettled(b) == frozenset()) is (msg == "m4")
        if msg == "m3":
            withheld()
    b.p.run()
    b.p.run()
    assert recalled(b) == {"commitments": [f"bc:{projected_quote}"],
                           "learned": ["Alice expects the car"]}
    assert visible(b)["clock"] == [projected_quote]


def test_what_was_learned_is_withheld_while_a_late_change_is_unsettled(b) -> None:
    """C19.3, C20.2: though every document it was learned from is current."""
    cid = promised(b)
    b.sends("m3", (ALICE,), 3, does=FULFILLED)
    b.settle()
    projected(b, cid)
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], does=moves)
    b.write("m2")
    b.p.run()
    b.p.run()
    assert unsettled(b) == {A_ID} and recalled(b) == {"commitments": [], "learned": []}
    b.settle()
    b.p.run()
    b.p.run()
    assert "Alice expects the car" in recalled(b)["learned"]


# ══ 65: one party leaves ═════════════════════════════════════════════════════

def test_a_party_who_leaves_is_invalidated_alone(b) -> None:
    """Case 65: Alice's at once and by code; not a row of Bob's changes."""
    b.sends("m1", (ALICE, BOB), 1, says=[Says(LIST, due=FRIDAY)])
    b.sends("m2", (ALICE, BOB), 2, does=FULFILLED)
    b.settle()
    b.p.run()
    b.p.run()
    [alices], [bobs] = b.history(A_ID), b.history(B_ID)
    before = rows(b, B_ID)
    leaves(b, "m1", ALICE, A_ID)
    assert unsettled(b) == {A_ID}
    assert recalled(b)["commitments"] == []
    assert recalled(b, B_ID)["commitments"] == [f"bc:{bobs}"]
    assert by_rule(b) == [("m1", "written")]
    assert b.sql("SELECT contacts FROM commitment_outcomes ORDER BY id DESC LIMIT 1") == [
        (f'["{A_ID}"]',)]
    assert b.sql("SELECT canonical_id, contact_id FROM commitment_replays WHERE trigger_outcome="
                 "(SELECT MAX(id) FROM commitment_outcomes)") == [("m2", A_ID)]
    b.settle()
    assert b.history(A_ID)[alices][-1][2] == "retracted"
    assert rows(b, B_ID) == before and b.states(B_ID) == [(LIST, "fulfilled")]


def test_a_visible_address_found_takes_the_sole_blind_copy_off_the_message(b) -> None:
    """C20.1, by a path that exists today: the content names only a blind-copied Alice; the
    metadata, settled later, names Bob."""
    b.sends("m1", (), 1, bcc=(ALICE,), says=[Says(LIST)])
    b.settle()
    assert b.states(A_ID) == [(LIST, "open")]
    b.receive(email("m1", sent=True, to=(BOB,), day=1)[0])
    assert unsettled(b) == {A_ID} and by_rule(b) == [("m1", "written")]
    assert b.states(A_ID) == [(LIST, "retracted")]


# ══ 66–67: repeats and restatements ══════════════════════════════════════════

def test_a_repeat_records_the_promise_itself_once_the_original_is_gone(b) -> None:
    """Case 66: the repeat's outcome is written with no assertion, so its replay finds it."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.sends("m2", (ALICE,), 2, says=[Says(LIST)])
    b.settle()
    [first] = b.history(A_ID)
    assert b.outcomes("m2") == [(DECISION, "nothing")]
    assert b.sql("SELECT COUNT(*) FROM commitment_assertions") == [(1,)]
    stored(b, disagreeing("m1", (ALICE,), 1))
    b.settle()
    [second] = set(b.history(A_ID)) - {first}
    assert b.history(A_ID)[first][-1][2] == "retracted"
    assert b.history(A_ID)[second] == [(LIST, None, "open", "m2")]
    assert unsettled(b) == frozenset() and b.settle() == []


def test_a_restatement_with_another_due_time_stands_on_its_own(b) -> None:
    """Case 67: m3's date holds when m2's is set aside."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=FRIDAY)], does=moves)
    b.sends("m3", (ALICE,), 3, says=[Says(LIST, due=MONDAY)], does=moves)
    b.settle()
    [cid] = b.history(A_ID)
    stored(b, disagreeing("m2", (ALICE,), 2))
    assert by_rule(b) == [("m2", "nothing")]                       # its state is m3's
    b.settle()
    assert b.history(A_ID)[cid][-1] == (LIST, DUE_MONDAY, "open", "m3")
    assert [a for a in b.sql("SELECT effect, due_at FROM commitment_assertions")][-1] == (
        "update", DUE_MONDAY)


# ══ A record whose identity is not settled takes no one off the message ══════

def identity_is(b: Business, status: str, *messages: str) -> None:
    for msg in messages:
        b.ask(lambda c, msg=msg: c.execute(
            "UPDATE signal_resolution SET identity_status=? WHERE signal_id=?", (status, msg)))


@pytest.mark.parametrize("identity, run", [("pending", "not_owed"), ("failed", "stale")])
def test_an_agreeing_record_not_yet_settled_changes_nothing(b, identity, run) -> None:
    """The metadata of messages the business did send is stored, its identity pending or failed:
    there is no audience to judge them on, but Alice is still named, so nothing is unsupported,
    and m3 is owed its replay, which waits and is not settled by rule."""
    cid = promised(b)
    b.sends("m3", (ALICE,), 3, does=FULFILLED)
    b.settle()
    b.sends("m2", (ALICE,), 2, says=[Says(LIST, due=MONDAY)], does=moves)
    pending(b, *(email(m, sent=True, to=(ALICE,), day=int(m[1]))[0] for m in ("m1", "m3")))
    identity_is(b, identity, "m1", "m3")
    assert unsettled(b) == frozenset() and by_rule(b) == []
    b.write("m2")
    assert b.sql("SELECT canonical_id FROM commitment_replays") == [("m3",)]
    b.writer.forget()
    assert b.write("m3").status == run and by_rule(b) == []
    assert b.writer.extracts == [] and unsettled(b) == {A_ID}
    identity_is(b, "pending", "m1", "m3")
    b.p.run(projection=False)                                      # their identities settle
    assert [m for m, _ in b.settle()] == ["m3"]
    assert b.history(A_ID)[cid][-1] == (LIST, DUE_MONDAY, "fulfilled", "m3")


@pytest.mark.parametrize("identity", ["pending", "failed"])
def test_a_run_owed_while_identity_is_not_settled_stays_owed(b, identity) -> None:
    """It is not noted as not called for."""
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    pending(b, email("m1", sent=True, to=(ALICE,), day=1)[0])
    identity_is(b, identity, "m1")
    assert b.write("m1").status == "not_owed" and b.outcomes("m1") == []
    identity_is(b, "pending", "m1")
    b.p.run(projection=False)
    b.settle()
    assert b.states(A_ID) == [(LIST, "open")]


def test_nobody_is_judged_who_left_before_the_judging(b) -> None:
    """The run was owed for Alice; she leaves before it is gathered, or while it is judged."""
    b.sends("m1", (ALICE, BOB), 1, says=[Says(LIST)])

    def run(c):
        owed_ = ready(c, SOURCE, "m1", due(c, SOURCE, "m1"))
        assert owed_.contacts == {A_ID, B_ID}
        assert gather_work(c, SOURCE, "m1", owed_) is not None
        b.ask(lambda _: leaves(b, "m1", ALICE, A_ID))
        assert gather_work(c, SOURCE, "m1", owed_) is None
    b.ask(run)
    b.writer.during = lambda: stored(b, disagreeing("m1", (ALICE, BOB), 1))
    assert b.write("m1").status == "stale" and b.versions() == 0


def test_a_writer_is_never_reached_by_rule(b) -> None:
    """``write_commitments`` of the message itself is settled by code too."""
    promised(b)
    stored(b, disagreeing("m1", (ALICE,), 1))
    out = b.ask(lambda c: write_commitments(c, SOURCE, "m1", NoWriter(), b.now()))
    assert out.status == "written"
    assert b.ask(lambda c: settle_owed(c, NoWriter(), b.now())) == []
