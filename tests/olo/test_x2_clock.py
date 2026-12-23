"""The clock fires (Fable's W8, A6, A20, A30, C8, C19.3, C20.2): cases 17, 41, 74–79, 90, 111 and
178 by firing.

Synthetic messages go through the worker, discovery and the commitment writer; ``scan`` is one run
of the clock.  The boundary is 5 March 2024.  That the scheduled worker runs it, in its place among
the other steps, is ``tests/olo/test_x2_work.py``'s to show.
"""
from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from olo import clock
from olo.discovery import decision_owed, discover
from olo.discovery.candidates import gather, shared_signals
from olo.memory import business_commitments
from olo.memory.documents import counterparty_documents
from olo.memory.timeline import timeline
from olo.promises.requests import CHANGES, FULFILLED, WITHDRAWN
from olo.promises.stage import owed_signals
from olo.store import acquire_run, connect, finish_run
from olo.waits import tend
from olo.waits.records import waits
from tests.olo.activation import activate, use_policy
from tests.olo.loopback_models import JevScript
from tests.olo.promise_doubles import Business, Decider, Says, disagreeing
from tests.olo.test_x2_a20_a21 import withheld as _withheld
from tests.olo.test_x2_a36 import NOW, OTHER, owes_a_replay, purge
from tests.olo.test_x2_a36 import b as _two_mailboxes
from tests.olo.test_x2_boundary import (
    LATER,
    LIST,
    NEW,
    PLAN,
    QUOTE,
    not_asked,
    overdue,
    promised,
)
from tests.olo.test_x2_boundary import b as _business
from tests.olo.test_x2_canonical import A_ID, B_ID
from tests.olo.test_x2_discovery import Judge, at, content, item, items, state
from tests.olo.test_x2_model_discovery import CALIBRATED, decide_with, evidence, models, put
from tests.olo.test_x2_participants import ALICE, BOB, SOURCE
from tests.olo.test_x2_waits import exhausted

pytestmark = pytest.mark.not_integration

# Fixtures of the files whose settings these are.
b, withheld, two_mailboxes = _business, _withheld, _two_mailboxes

#: As stored: one instant, one text.
DUE = "2024-03-22T23:59:59.000000Z"
MUCH_LATER = "2025-01-01T00:00:00+00:00"


def scan(b: Business, now: str = LATER) -> list[clock.Firing]:
    def once(c):
        run = acquire_run("work:test", "test", c)
        try:
            return clock.fire(c, now, run)
        finally:
            finish_run("work:test", run, "succeeded", c)
    return b.ask(once)


def fires_once(b: Business, now: str = LATER) -> clock.Firing:
    """One firing now, and none over repeated scans, at any later time or after a step back."""
    [found] = scan(b, now)
    for again in (now, MUCH_LATER, at(1), now):
        assert scan(b, again) == []
    assert b.sql("SELECT COUNT(*) FROM signals WHERE kind=?", (clock.KIND,)) == [(1,)]
    return found


def decide_due(b: Business, f: clock.Firing, judge=None):
    return b.ask(lambda c: discover(c, f.source, f.canonical_id, judge or Judge(), at(40)))


# ══ 17, 41, 74: once, under one identity ═════════════════════════════════════

def test_74_history_due_after_the_boundary_fires_once(b) -> None:
    """Case 17's identity: the commitment and its due time, whose decision is recorded as any
    signal's is and opens one item for its counterparty."""
    promised(b, "h1", 1, [Says(LIST, due=NEW)])
    not_asked(b, "h1")
    b.settle()
    assert scan(b, "2024-03-22T12:00:00+00:00") == []                      # not yet due
    found = fires_once(b)
    [cid] = b.history(A_ID)
    assert (found.commitment_id, found.due_at, found.contact_id, found.source, found.late) == (
        cid, DUE, A_ID, SOURCE, False)
    assert b.ask(decision_owed, SOURCE, found.canonical_id)
    judge = Judge()
    out = decide_due(b, found, judge)
    assert (out.status, out.decision) == ("decided", "opened")
    [shared] = judge.of("shared")
    assert "has reached its due time" in shared and LIST in shared
    assert item(b.p, found.canonical_id) == out.item and items(b.p) == 1
    assert decide_due(b, found).status == "not_owed" and scan(b) == [] and items(b.p) == 1


def test_41_the_identity_survives_the_message_that_states_the_time(b) -> None:
    """Restated by a second message, the same commitment at the same instant is the same thing."""
    b.sends("m6", (ALICE,), 6, says=[Says(LIST, due=NEW)])
    b.settle()
    fires_once(b)
    b.sends("m7", (ALICE,), 7, says=[Says(LIST, due="2024-03-22T23:59:59Z")])
    b.settle()
    assert scan(b) == [] and len(b.history(A_ID)) == 1


def test_two_promises_due_together_fire_once_each(b) -> None:
    b.sends("m6", (ALICE, BOB), 6, says=[Says(LIST, (ALICE,), NEW), Says(QUOTE, (BOB,), NEW)])
    b.settle()
    found = scan(b)
    assert {f.contact_id for f in found} == {A_ID, B_ID} and scan(b) == []


# ══ 75, 76: due before activation ════════════════════════════════════════════

def test_75_history_due_before_the_boundary_never_fires(b) -> None:
    overdue(b)
    for now in ("2024-03-05T00:00:00+00:00", LATER, MUCH_LATER, LATER):
        assert scan(b, now) == []
    b.receive(content("m6", sent=False, frm=ALICE, day=6))
    [line] = b.ask(lambda c: gather(c, SOURCE, "m6", at(1))).shared.counterparty.open_commitments
    assert line.endswith("; due before activation)")


def test_76_neither_a_due_signal_nor_a_later_message_is_jevs_alone_to_dismiss(b, tmp_path) -> None:
    b.sends("m6", (ALICE,), 6, says=[Says(LIST, due=NEW)])
    b.settle()
    found = fires_once(b)
    put(b.p, CALIBRATED)
    b.receive(content("m7", sent=False, frm=ALICE, day=7))
    with models(tmp_path, JevScript({"work": 0.01})) as m:
        for msg in ("m7", found.canonical_id):                 # what they wrote first (A44)
            assert decide_with(b.p, msg, m, at(2)).decision in ("opened", "answered")
            assert evidence(b.p, msg)[0] == "triage"
        assert not any(p["jev_may_dismiss"] for p in m.triage_requests("shared"))


# ══ 77: a due time that moves ════════════════════════════════════════════════

def test_77_a_due_time_moved_past_the_boundary_fires_once_at_the_new_time(b) -> None:
    overdue(b)
    assert scan(b) == []
    b.sends("m7", (ALICE,), 7, says=[Says(LIST, due=NEW)], does=lambda c: (CHANGES, LIST))
    b.settle()
    assert fires_once(b).due_at == DUE


def test_a_due_time_moved_on_fires_again_and_moved_back_does_not(b) -> None:
    """W8: each due time once.  A → B → A is A again."""
    b.sends("m6", (ALICE,), 6, says=[Says(LIST, due="2024-03-10")])
    b.settle()
    first = fires_once(b)
    b.sends("m7", (ALICE,), 7, says=[Says(LIST, due=NEW)], does=lambda c: (CHANGES, LIST))
    b.settle()
    [second] = scan(b)
    assert (second.commitment_id, second.due_at) == (first.commitment_id, DUE)
    b.sends("m8", (ALICE,), 8, says=[Says(LIST, due="2024-03-10")], does=lambda c: (CHANGES, LIST))
    b.settle()
    assert scan(b) == []


# ══ 78, 111: late ════════════════════════════════════════════════════════════

def test_78_one_settled_by_a_replay_after_its_due_time_fires_once_and_late(b) -> None:
    b.minute = 30                                  # everything below is recorded on 20 March
    b.sends("m7", (ALICE,), 7, promise="no_promise")
    b.settle()
    promised(b, "h1", 1, [Says(LIST, due="2024-03-08")])
    not_asked(b, "h1")
    b.write("h1")
    assert scan(b) == []                                       # its replay is still owed
    b.settle()
    found = fires_once(b)
    assert found.late and found.due_at == DUE.replace("22T", "08T")
    promised(b, "h2", 2, [Says(QUOTE)])                        # a second late message and replay
    not_asked(b, "h2")
    b.settle()
    assert b.outcomes("m7")[-1][0].startswith("replay:") and scan(b) == []


def test_a_timely_firing_supersedes_the_late_flag(b) -> None:
    """A20: withheld and released after it fired on time, it is not late: the record says so."""
    b.now = lambda: "2024-03-07T12:00:00+00:00"
    b.sends("m7", (ALICE,), 7, says=[Says(LIST, due="2024-03-08")])
    b.settle()
    assert not fires_once(b, "2024-03-09T00:00:01+00:00").late
    b.now = lambda: "2024-03-20T12:00:00+00:00"
    promised(b, "h1", 1, [Says(QUOTE)])                        # a replay settled long after
    not_asked(b, "h1")
    b.settle()
    [due] = b.ask(business_commitments.due_commitments, LATER)
    assert not due.late and scan(b) == []
    assert b.ask(clock.summary) == {"fired": 1, "late_at_most": 0}


def test_111_one_marked_late_fires_exactly_once_as_an_unmarked_one_does(
        withheld, monkeypatch) -> None:
    """The flag is attribution: forced either way afterwards, nothing fires again."""
    first = scan(withheld)
    assert any(f.late for f in first)
    assert len({(f.commitment_id, f.due_at) for f in first}) == len(first)
    for forced in (False, True):
        monkeypatch.setattr(business_commitments, "_late", lambda conn, c, v=forced: v)
        assert scan(withheld) == scan(withheld, MUCH_LATER) == []


# ══ 79, 90, 178: what holds a firing back, and what does not ═════════════════

def test_79_an_unsettled_or_unsupported_one_fires_only_once_settled(b) -> None:
    b.sends("m7", (ALICE,), 7, promise="no_promise")
    b.settle()
    promised(b, "h1", 1, [Says(LIST, due=NEW)])
    not_asked(b, "h1")
    b.write("h1")
    assert scan(b) == []                                       # a replay is owed (C19.3)
    b.settle()
    fires_once(b)


def test_79_a_commitment_no_message_supports_never_fires(b) -> None:
    promised(b, "h1", 1, [Says(LIST, due=NEW)])
    not_asked(b, "h1")
    b.settle()
    b.receive(disagreeing("h1", (ALICE,), 1))
    assert scan(b) == []                                       # no longer supported (C20)
    not_asked(b, "h1")
    b.settle()
    assert b.states(A_ID) == [(LIST, "retracted")] and scan(b) == []


def test_90_a_gap_in_the_record_holds_nothing_back(b) -> None:
    b.sends("m6", (ALICE,), 6, says=[Says(LIST, due="2024-03-08")])
    b.settle()
    b.ask(use_policy)
    exhausted(b, day=7)
    fires_once(b)


def test_178_once_a_purge_has_closed_the_replay_its_counterpartys_fire(two_mailboxes) -> None:
    b = two_mailboxes
    owes_a_replay(b)
    assert scan(b, NOW) == []
    purge(b)
    found = scan(b, NOW)
    assert len(found) == 2 and scan(b, NOW) == []
    purged = next(f for f in found if f.source != OTHER)       # A30: who and when, by code
    said = b.ask(lambda c: clock.says(c, purged, NOW))
    assert "has reached its due time" in said and "Marlow" not in said


# ══ What has changed by the time it is decided ═══════════════════════════════

@pytest.mark.parametrize("does,said", [
    (FULFILLED, "recorded as having kept it"), (WITHDRAWN, "taken it back")])
def test_a_due_signal_says_what_has_been_recorded_since(b, does, said) -> None:
    b.sends("m6", (ALICE,), 6, says=[Says(LIST, due="2024-03-08")])
    b.settle()
    found = fires_once(b)
    b.sends("m7", (ALICE,), 9, does=lambda c: does)
    b.settle()
    judge = Judge(work=False)
    assert decide_due(b, found, judge).decision == "no_work"
    assert said in judge.of("shared")[0]


def test_while_its_counterparty_is_unsettled_a_due_signal_waits(b) -> None:
    """C19.3: nothing of an unsettled commitment is in a request, and the decision stays owed."""
    b.sends("m6", (ALICE,), 6, says=[Says(LIST, due=NEW)])
    b.settle()
    found = fires_once(b)
    b.receive(disagreeing("m6", (ALICE,), 6))
    out = decide_due(b, found, judge := Judge())
    assert out.status == "waiting" and judge.requests == []
    assert b.ask(gather, found.source, found.canonical_id, at(3)) is None
    b.decide("m6")
    b.settle()
    assert decide_due(b, found, judge).status == "decided"
    assert "No message supports it any longer" in judge.of("shared")[0]


def test_a_promise_found_again_after_a_retraction_is_another_commitment(b) -> None:
    b.sends("m6", (ALICE,), 6, says=[Says(LIST, due=NEW)])
    b.settle()
    first = fires_once(b)
    b.receive(disagreeing("m6", (ALICE,), 6))
    b.decide("m6")
    b.settle()
    b.sends("m7", (ALICE,), 7, says=[Says(LIST, due=NEW)])
    b.settle()
    [second] = scan(b)
    assert second.commitment_id != first.commitment_id and second.due_at == first.due_at


# ══ Crash, concurrency ═══════════════════════════════════════════════════════

@pytest.mark.parametrize("table", ["signals", "signal_resolution", "signal_participants",
                                   "clock_firings"])
def test_a_crash_at_any_write_leaves_nothing_and_the_next_scan_fires_it(b, table) -> None:
    b.sends("m6", (ALICE,), 6, says=[Says(LIST, due=NEW)])
    b.settle()
    b.ask(lambda c: c.execute(f"CREATE TRIGGER crash BEFORE INSERT ON {table} BEGIN"
                              " SELECT RAISE(ABORT, 'crash'); END"))
    with pytest.raises(sqlite3.IntegrityError, match="crash"):
        scan(b)
    b.ask(lambda c: c.execute("DROP TRIGGER crash"))
    assert b.sql("SELECT (SELECT COUNT(*) FROM clock_firings), (SELECT COUNT(*) FROM signals"
                 " WHERE kind=?)", (clock.KIND,)) == [(0, 0)]
    fires_once(b)


def test_scans_at_once_fire_it_once_between_them(b) -> None:
    b.sends("m6", (ALICE,), 6, says=[Says(LIST, due=NEW), Says(PLAN, due="2024-03-21")])
    b.settle()
    run = b.ask(lambda c: acquire_run("work:test", "test", c))

    def one(_):
        c = connect(b.p.db)
        try:
            return clock.fire(c, LATER, run)
        finally:
            c.close()
    with ThreadPoolExecutor(6) as pool:
        found = [f for fired in pool.map(one, range(6)) for f in fired]
    assert sorted(f.due_at for f in found) == [DUE.replace("22T", "21T"), DUE]


def test_what_changes_between_the_scan_and_its_transaction_does_not_fire(b, monkeypatch) -> None:
    b.sends("m6", (ALICE,), 6, says=[Says(LIST, due=NEW)])
    b.settle()
    found, real = b.ask(business_commitments.due_commitments, LATER), \
        business_commitments.due_commitments
    b.sends("m7", (ALICE,), 9, does=lambda c: FULFILLED)
    b.settle()
    monkeypatch.setattr(business_commitments, "due_commitments",
                        lambda c, now, who=None: real(c, now, who) if who else found)
    assert scan(b) == []


# ══ Isolation: a due signal is no message ════════════════════════════════════

def test_a_due_signal_is_its_counterpartys_alone_and_no_interaction(b) -> None:
    b.sends("m6", (ALICE, BOB), 6, says=[Says(LIST, (ALICE,), NEW)])
    b.settle()
    b.p.run()

    def read(c) -> list:
        return [[timeline(c, who), counterparty_documents(c, "s")] for who in (A_ID, B_ID)]
    before, documents = b.ask(read), dict(b.p.hindsight.docs(b.p.bank))
    found = fires_once(b)
    b.p.run()
    assert b.ask(read) == before and b.p.hindsight.docs(b.p.bank) == documents
    decide_due(b, found)
    b.receive(content("m9", sent=False, frm=BOB, day=9), content("m10", sent=False, frm=ALICE,
                                                                 day=10))
    bobs, alices = (b.ask(gather, SOURCE, m, at(5)) for m in ("m9", "m10"))
    assert LIST not in str(bobs) and "due time" not in str(bobs)
    assert item(b.p, found.canonical_id) in {c.item_id for c in alices.shared.candidates}
    opened = item(b.p, found.canonical_id)
    [said] = b.ask(shared_signals, opened, at(5))
    assert "has reached its due time" in said.text and state(b.p, opened).kind.value


def test_a_due_signal_lacks_nothing_and_has_nothing_to_write(b) -> None:
    b.sends("m6", (ALICE,), 6, says=[Says(LIST, due=NEW)])
    b.settle()
    found = fires_once(b)
    decide_due(b, found, Decider())
    b.ask(lambda c: tend(c, at(6), {}))
    assert not b.ask(waits, SOURCE, found.canonical_id)
    assert b.ask(owed_signals) == [] and b.write(found.canonical_id).status == "not_owed"


def test_a_source_the_owner_has_not_activated_fires_nothing(tmp_path) -> None:
    b = Business(tmp_path)
    b.ask(lambda c: activate(c, SOURCE))
    b.sends("m6", (ALICE,), 6, says=[Says(LIST, due=NEW)])
    b.settle()
    b.ask(lambda c: c.execute("DROP TRIGGER IF EXISTS source_activations_no_delete"))
    b.ask(lambda c: c.execute("DELETE FROM source_activations"))
    assert scan(b) == []
