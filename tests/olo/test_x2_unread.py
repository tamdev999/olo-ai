"""The clock waits for what Olo has not finished reading (Fable's A44, A44.1–A44.3): cases 217–223,
254–258, 269, 271 and 293–295.

217–219, 221, 223, 256 and 257 run through the worker's own entry point
(``olo.runner.main``); the others through discovery and the writer.  The boundary is 5 March 2024
and each commitment is due on 22 March.
"""
from __future__ import annotations

import json

import pytest

from olo import clock
from olo.clock.policy import approve_timing
from olo.clock.unread import across, holders
from olo.discovery import decision_owed
from olo.health import assess
from olo.memory.business_commitments import current_commitment, held_commitments
from olo.memory.timeline import read_scoped, timeline
from olo.promises.chronology import position
from olo.promises.requests import CHANGES, FULFILLED
from olo.store import purge_content
from olo.waits import gaps_of, tend
from olo.waits.records import waits
from tests.olo.activation import OWNER_ID, activate, use_policy
from tests.olo.promise_doubles import Business, Says
from tests.olo.test_x2_a36 import OTHER
from tests.olo.test_x2_boundary import LATER, LIST, NEW, PLAN, QUOTE
from tests.olo.test_x2_boundary import b as _business
from tests.olo.test_x2_canonical import A_ID, B_ID, C_ID, message
from tests.olo.test_x2_clock import DUE, decide_due, scan
from tests.olo.test_x2_discovery import Judge, at, content, crm_people, items
from tests.olo.test_x2_participants import ALICE, BOB, OWNER, SOURCE, pipeline, with_conn
from tests.olo.test_x2_work import got, says, sent
from tests.olo.test_x2_work import w as _worker

pytestmark = pytest.mark.not_integration

b, w = _business, _worker
DAY = 86400
WAITS = "a message of the counterparty's is not read yet"


def due_soon(b: Business) -> str:
    """Alice is promised the list by the 22nd, by a message read to the end."""
    b.sends("m6", (ALICE,), 6, says=[Says(LIST, due=NEW)])
    b.settle()
    [cid] = b.history(A_ID)
    return cid


def writes(b: Business, msg: str = "m7", frm: str = ALICE, day: int = 7, **kw) -> None:
    b.receive(content(msg, sent=False, frm=frm, day=day, **kw))


def attention(w, now: str) -> list[str]:
    from datetime import datetime
    return [c.message for c in w.b.ask(lambda c: assess(c, datetime.fromisoformat(now)))]


# ══ 217–219: a model outage across the due time ══════════════════════════════

def outage(w, *after) -> None:
    """The list is promised for the 22nd; the model goes down, *after* arrives, the day passes."""
    assert w.activated().run(sent("m6", body=says(LIST, "2024-03-22")))[0] == 0
    w.brain.down = True
    assert w.run(*after)[0] == 1
    w.at = LATER
    assert w.run()[0] == 1


def test_217_an_unread_message_holds_the_firing_and_health_counts_it(w) -> None:
    outage(w, got("m9", day=9))
    assert w.due_signals() == []
    [(_, oldest)] = held = w.b.ask(held_commitments, LATER)
    assert len(held) == 1 and oldest == "2024-03-22T23:59:59+00:00"
    [said] = [m for m in attention(w, LATER) if "past their due time" in m]
    assert said.startswith("1 commitment(s)") and oldest in said


def test_218_the_message_shows_the_promise_kept_and_it_never_fires(w) -> None:
    outage(w, sent("m9", day=9, body="KEPT"))
    w.brain.down = False
    for _ in range(2):
        assert w.run()[0] == 0
    assert w.b.states(A_ID) == [(LIST, FULFILLED)] and w.due_signals() == []
    assert w.b.sql("SELECT COUNT(*) FROM signals WHERE kind=?", (clock.KIND,)) == [(0,)]


def test_219_an_unrelated_message_releases_it_once_and_late(w) -> None:
    outage(w, got("m9", day=9, body="NOTHING much."))
    w.brain.down = False
    for _ in range(3):
        assert w.run()[0] == 0
    [(due, who, _, late)] = w.due_signals()
    assert who == A_ID and late and len(w.decisions()[due]) == 1


# ══ 220: what ends the hold without an answer ════════════════════════════════

def test_220_a_message_that_never_can_be_read_holds_it_no_more(b) -> None:
    """Its content never comes: the wait ends unresolved (A8) and the hold with it."""
    b.ask(use_policy)
    due_soon(b)
    b.receive(content("own0", sent=True, to=("owner@shop.example",), thread="own"))
    from tests.olo.test_x2_waits import GONE, TIMES, Mailbox, missing_content, move, wait
    missing_content(b, "m8", day=8)
    box = Mailbox(GONE)
    for t in TIMES:
        assert scan(b) == []
        move(b, t, box)
    assert wait(b, "m8").state == "unresolved"
    assert len(scan(b)) == 1 and scan(b) == []


def test_220_a_purged_message_holds_it_no_more(b) -> None:
    due_soon(b)
    writes(b)
    assert scan(b) == []
    b.ask(lambda c: purge_content(SOURCE, c))
    [found] = scan(b)
    assert scan(b) == [] and b.ask(decision_owed, SOURCE, found.canonical_id)


def test_220_a_message_whose_sender_is_never_settled_holds_it_no_more(b) -> None:
    from tests.olo.test_x2_participants import dispute
    from tests.olo.test_x2_waits import DAY as LONG
    from tests.olo.test_x2_waits import T0, when
    b.ask(use_policy)
    due_soon(b)
    dispute(b.p, BOB, A_ID)
    b.receive(content("m8", sent=False, frm=BOB, cc=(ALICE,), day=8))
    b.ask(lambda c: tend(c, when(0), None, clock=lambda: T0))
    assert scan(b) == []
    b.ask(lambda c: tend(c, when(30 * LONG), None, clock=lambda: T0))
    assert {x.state for x in b.ask(waits, SOURCE, "m8")} == {"unresolved"}
    b.decide("m8", judge=Judge())
    assert len(scan(b)) == 1


# ══ 221: a due signal waits its turn ═════════════════════════════════════════

def test_221_a_due_signal_is_decided_only_after_what_arrived_since(w) -> None:
    w.activated().run(sent("m6", body=says(LIST, "2024-03-22")))
    w.at = LATER
    w.brain.down = True
    assert w.run()[0] == 1
    [(due, *_)] = w.due_signals()
    assert due not in w.decisions()                       # fired, and not yet decided
    assert w.run(got("m9", day=9))[0] == 1
    assert w.health()["waiting"] == {WAITS: 1}
    w.brain.down = False
    w.asked()
    assert w.run()[0] == 0
    order = [m for (m,) in w.b.sql("SELECT canonical_id FROM processed_signals ORDER BY rowid")]
    assert order.index("m9") < order.index(due) and w.decisions()[due] == ["answered"]
    assert w.run()[0] == 0 and w.decisions()[due] == ["answered"]


def test_221_one_that_arrives_while_the_due_signal_is_judged_discards_the_answer(b) -> None:
    due_soon(b)
    [found] = scan(b)
    judge = Judge(during=lambda: writes(b))
    assert decide_due(b, found, judge).status == "stale" and items(b.p) == 0
    assert (out := decide_due(b, found)).status == "waiting" and out.why == WAITS
    b.decide("m7")
    assert decide_due(b, found).status == "decided"


def test_222_another_counterpartys_message_holds_nothing(b) -> None:
    due_soon(b)
    writes(b, frm=BOB)
    [found] = scan(b)
    assert not found.late and decide_due(b, found).status == "decided"
    assert b.ask(decision_owed, SOURCE, "m7")


def test_a_message_whose_commitments_are_not_written_holds_it_though_it_is_decided(b) -> None:
    due_soon(b)
    b.sends("m9", (ALICE,), 9, promise="promise")
    assert not b.ask(decision_owed, SOURCE, "m9")
    assert scan(b) == [] and len(b.ask(held_commitments, LATER)) == 1
    b.settle()
    assert len(scan(b)) == 1


# ══ 269, 271: a source the owner has not activated (A44.2) ═══════════════════

SECRET = "ZORVEX"


def elsewhere(w, *signals):
    """One run that collects from the other mailbox."""
    mine, w.source = w.source, OTHER
    try:
        return w.run(*signals)
    finally:
        w.source = mine


def there(msg: str, day: int = 8, **kw):
    return message(msg, source=OTHER, **{"sent": False, "frm": ALICE, "day": day,
                                         "body": f"About the {SECRET}.", **kw})


def told(w) -> list[dict]:
    """The gaps each of a party's own requests was told of; no other request has any."""
    asked = w.asked()
    assert not any("gaps" in p for p in asked if p["context"].get("candidates") is None)
    return [g for p in asked for g in p.get("gaps", ())]


def test_269_what_an_unactivated_source_holds_is_a_gap_and_the_commitment_fires(w) -> None:
    w.activated().run(sent("m6", body=says(LIST, "2024-03-22")))
    assert elsewhere(w, *there("n1"), *there("n2", day=9))[0] == 0
    assert set(w.decisions()) == {"m6"}
    w.at = "2024-03-23T00:00:00+00:00"
    w.asked(), w.asked("jev")
    assert w.run()[0] == 0
    [(due, who, _, late)] = w.due_signals()
    assert (who, late) == (A_ID, 0) and len(w.decisions()[due]) == 1
    [gap] = told(w)                                        # one, at the later of the two
    assert "14 days ago" in gap["sent"] and "has not been read, like 1 before it" in gap["missing"]
    assert SECRET not in str(gap) and OTHER not in str(gap)
    asked = str(w.asked("jev"))
    assert gap["ref"] not in asked and "not been read" not in asked and SECRET not in asked


def test_269_the_gap_is_in_their_record_alone_and_ends_with_activation(b) -> None:
    due_soon(b)
    b.p.adapter.source = OTHER
    b.receive(*there("n1"))
    b.receive(*there("n2", day=9, cc=(BOB,)))
    b.receive(*there("n3", day=10, frm=BOB))
    mine, bobs, carols = (b.ask(gaps_of, f"contact:{who}") for who in (A_ID, B_ID, C_ID))
    assert [(g.missing.canonical, g.more) for g in (*mine, *bobs)] == [("n2", 1), ("n3", 1)]
    assert carols == () and mine[0].state == "unread"
    assert b.ask(gaps_of, f"address:{ALICE}") == ()       # hers as a contact, not the address's
    # As of a place in the order of messages, only what comes before it (C19.1).
    [before] = b.ask(lambda c: gaps_of(c, f"contact:{A_ID}", position(c, OTHER, "n2")))
    assert (before.missing.canonical, before.more) == ("n1", 0)
    [entry] = [e for e in b.ask(timeline, A_ID) if e.kind == "information_gap"]
    assert entry.handle == mine[0].ref and SECRET not in entry.summary
    assert b.ask(lambda c: read_scoped(c, A_ID, entry.handle))["record"]["state"] == "unread"
    b.ask(lambda c: activate(c, OTHER, at="2024-03-05T00:00:00+00:00"))
    assert b.ask(gaps_of, f"contact:{A_ID}") == () and scan(b) == []       # and it holds now


def test_269_there_is_no_such_gap_before_the_owner_has_begun(tmp_path) -> None:
    """With no source activated nothing is decided, and a record reads as it did."""
    p = pipeline(tmp_path)
    crm_people(p)
    p.run(*message("m1", sent=False, frm=ALICE, day=6))
    assert with_conn(p, gaps_of, f"contact:{A_ID}") == ()
    with_conn(p, activate, OTHER)
    [gap] = with_conn(p, gaps_of, f"contact:{A_ID}")
    assert gap.state == "unread"


def test_271_once_activated_what_it_leaves_owed_holds_and_nothing_fires_again(w) -> None:
    w.activated().run(sent("m6", body=says(LIST, "2024-03-22")),
                      sent("m7", day=7, body=says(PLAN, "2024-03-24"), thread="t7"))
    elsewhere(w, *there("n1"))
    w.at = "2024-03-23T00:00:00+00:00"
    assert w.run()[0] == 0
    [(first, *_)] = w.due_signals()
    w.b.ask(lambda c: activate(c, OTHER, at="2024-03-05T00:00:00+00:00"))
    w.at, w.brain.down = LATER, True
    assert w.run()[0] == 1 and len(w.due_signals()) == 1
    assert len(w.b.ask(held_commitments, LATER)) == 1
    w.brain.down = False
    for _ in range(2):
        assert w.run()[0] == 0
    assert "n1" in w.decisions()
    assert [d for d, *_ in w.due_signals()].count(first) == 1 and len(w.due_signals()) == 2


def test_a_source_activated_after_the_due_time_did_not_hold_it_then(w) -> None:
    """So what fires is late only for what did."""
    w.activated().at = "2024-03-10T00:00:00+00:00"
    elsewhere(w, *there("n1"))
    w.b.ask(lambda c: activate(c, OTHER, at="2024-03-05T00:00:00+00:00",
                               now="2024-03-25T00:00:00+00:00"))
    w.at = LATER
    assert w.run()[0] == 0 and "n1" in w.decisions()

    def held(at: str) -> bool:
        return w.b.ask(lambda c: across(c, (OTHER, "n1"), at))
    assert not held(DUE) and held("2024-03-28T00:00:00+00:00")


# ══ 293–295: nor does it hold back later commitments (A44.3) ═════════════════

def written_there(msg: str = "n1", day: int = 8, body: str = f"About the {SECRET}.", **kw):
    """What the business wrote to Alice from the other mailbox."""
    return there(msg, day, **{"sent": True, "to": (ALICE,), "frm": OWNER, "body": body, **kw})


def writer_told(w) -> list[dict]:
    """The gaps the commitment writer was told of; nothing it was asked holds what they hide."""
    asked = [p for p in w.asked() if "commitments" in p]
    assert SECRET not in str(asked) and OTHER not in str(asked)
    return [g for p in asked for g in p.get("gaps", ())]


def test_293_a_later_messages_commitments_are_written_over_an_unactivated_source(w) -> None:
    w.activated()
    elsewhere(w, *written_there())
    w.asked()
    assert w.run(sent("m9", day=9, body=says(LIST, "2024-03-22")))[0] == 0
    assert w.b.states(A_ID) == [(LIST, "open")] and "n1" not in w.decisions()
    [gap] = writer_told(w)
    assert "has not been read" in gap["missing"]
    assert w.b.ask(holders, f"contact:{A_ID}") == []
    w.at = "2024-03-23T00:00:00+00:00"
    assert w.run()[0] == 0
    assert [(who, late) for _, who, _, late in w.due_signals()] == [(A_ID, 0)]


def test_294_once_activated_it_is_a_late_arrival_and_what_it_changes_is_replayed(w) -> None:
    """The later message was to Alice and Bob; the earlier one, to Alice, promises something too."""
    w.activated()
    elsewhere(w, *written_there(body=says(PLAN, "2024-03-24")))
    w.run(sent("m9", to=(ALICE, BOB), day=9, body=says(LIST, "2024-03-22")))
    w.at = "2024-03-23T00:00:00+00:00"
    assert w.run()[0] == 0 and {who for _, who, *_ in w.due_signals()} == {A_ID, B_ID}
    before, (own,) = w.due_signals(), w.b.outcomes("m9")
    w.b.ask(lambda c: activate(c, OTHER, at="2024-03-05T00:00:00+00:00"))
    assert w.run()[0] == 0 and "n1" in w.decisions()
    first, *replayed = w.b.outcomes("m9")
    assert first == own and own[0] == "decision"
    assert [cause.rpartition(":")[2] for cause, _ in replayed] == [A_ID]
    assert w.b.states(A_ID) == [(PLAN, "open"), (LIST, "open")]
    assert w.b.states(B_ID) == [(LIST, "open")] and w.due_signals() == before
    w.at = LATER
    for _ in range(2):
        assert w.run()[0] == 0
    fired = [f for f in w.due_signals() if f not in before]
    assert [who for _, who, *_ in fired] == [A_ID] and len(w.due_signals()) == 3


def test_294_while_it_is_unread_it_holds_later_commitments_from_activation(w) -> None:
    w.activated()
    elsewhere(w, *written_there(body=f"n1 {SECRET}"))
    w.b.ask(lambda c: activate(c, OTHER, at="2024-03-05T00:00:00+00:00"))
    w.brain.down = True
    w.run(sent("m9", day=9, body=says(LIST)))
    w.brain.down = False
    assert w.run()[0] == 0 and w.b.states(A_ID) == [(LIST, "open")]
    order = [m for (m,) in w.b.sql("SELECT canonical_id FROM commitment_outcomes ORDER BY id")]
    assert order == ["n1", "m9"]


def test_295_a_message_to_someone_else_is_told_of_no_gap(w) -> None:
    w.activated()
    elsewhere(w, *written_there())
    w.asked()
    assert w.run(sent("m9", to=(BOB,), day=9, body=says(LIST)),
                 sent("m10", to=(BOB,), day=10, body=says(PLAN)))[0] == 0
    assert w.b.states(B_ID) == [(PLAN, "open"), (LIST, "open")]
    asked = w.asked()
    assert any("commitments" in p for p in asked) and not any(p.get("gaps") for p in asked)


def test_no_other_hold_reads_an_unactivated_source_as_owed(w) -> None:
    """Later mail to the same item is decided (T5), and the item is queued (A50)."""
    from olo.dispatch import queue
    w.activated().run(got("m7", day=7))
    elsewhere(w, *there("n1"), *written_there("n2", day=9))
    assert w.run(got("m10", day=10))[0] == 0 and set(w.decisions()) == {"m7", "m10"}
    assert items(w.b.p) == 1 and len(w.b.ask(queue)) == 1


# ══ 223: an outage changes when, never what ══════════════════════════════════

MAIL = (sent("m6", body=says(LIST, "2024-03-22")), sent("m7", to=(BOB,), day=7,
                                                        body=says(PLAN, "2024-03-22")),
        got("m8", day=8), sent("m9", to=(BOB,), day=9, body="KEPT"), got("m10", frm=BOB, day=10))


def test_223_an_outage_and_an_in_order_run_leave_the_same(tmp_path, monkeypatch) -> None:
    from tests.olo.worker_rig import Worker
    left = []
    for name in ("in order", "outage"):
        home = tmp_path / name
        home.mkdir()
        w = Worker(home, monkeypatch)
        try:
            w.activated()
            w.brain.down = name == "outage"
            for signal in MAIL:
                w.run(signal)
            w.at = LATER
            w.run()
            w.brain.down = False
            for _ in range(3):
                w.run()
            fired = [(who, due) for _, who, due, _ in w.due_signals()]
            said = sorted((m.split(":")[0], d) for m, d in w.decisions().items())
            left.append((fired, said, w.b.states(A_ID), w.b.states(B_ID), items(w.b.p)))
        finally:
            w.close()
    assert left[0] == left[1]
    assert left[0][0] == [(A_ID, DUE)]


# ══ 254, 255: what a firing and its decision record ══════════════════════════

def clock_evidence(b: Business, canonical: str) -> dict:
    [(stored,)] = b.sql("SELECT evidence FROM decision_evidence WHERE canonical_id=? ORDER BY seq"
                        " DESC LIMIT 1", (canonical,))
    return json.loads(stored)["clock"]


def test_254_the_decision_records_the_version_its_words_came_from(b) -> None:
    cid = due_soon(b)
    [found] = scan(b)

    def moved() -> None:                                  # a new version while it is judged
        b.sends("m9", (ALICE,), 9, says=[Says(QUOTE)], does=lambda c: (CHANGES, QUOTE))
        b.settle()
    assert decide_due(b, found, Judge(during=moved)).status == "stale"
    assert decide_due(b, found).status == "decided"
    now = b.ask(current_commitment, cid)
    assert now.version == 2
    assert clock_evidence(b, found.canonical_id) == {"commitment": cid, "version": 2}


def timing(b: Business, **kw) -> None:
    b.ask(lambda c: approve_timing(c, SOURCE, **{
        "counterparty_last": DAY, "business_last": None, "effective_from": "2024-03-05T00:00:00Z",
        "approved_by": OWNER_ID, "approval": "test", "now": at(0), **kw}))


def test_255_one_record_holds_both_kinds_each_once(b) -> None:
    cid = due_soon(b)
    timing(b)
    writes(b, thread="t7")
    b.decide("m7")
    found = {f.kind: f for f in scan(b)}
    assert set(found) == {clock.COMMITMENT, clock.THREAD} and scan(b) == []
    assert b.sql("SELECT kind, thing, contact_id FROM clock_firings ORDER BY kind") == [
        ("commitment", cid, A_ID), ("thread", f"sig:{SOURCE}:m7", None)]
    rows = "INSERT INTO clock_firings SELECT kind, thing, ?, version, contact_id, source, ?, late," \
           " fired_at FROM clock_firings WHERE kind=?"
    import sqlite3
    for kind, due in (("commitment", DUE), ("thread", "2030-01-01T00:00:00Z")):
        with pytest.raises(sqlite3.IntegrityError):
            b.sql(rows, (due, "another", kind))


# ══ 256–258: a due signal holds nothing ══════════════════════════════════════

def test_256_with_nothing_else_unread_it_is_decided_in_the_pass_that_fired_it(w) -> None:
    w.activated().run(sent("m6", body=says(LIST, "2024-03-22")))
    w.at = LATER
    assert w.run()[0] == 0
    [(due, *_)] = w.due_signals()
    assert len(w.decisions()[due]) == 1


def test_257_two_due_together_are_both_fired_and_both_decided(w) -> None:
    w.activated().run(sent("m6", body=says(LIST, "2024-03-22")),
                      sent("m7", day=7, body=says(PLAN, "2024-03-21"), thread="t7"))
    w.at, w.brain.down = LATER, True
    w.run()                                               # both fired, neither decided
    assert len(w.due_signals()) == 2 and w.health()["waiting"] == {}
    w.brain.down = False
    assert w.run()[0] == 0
    first, second = (d for d, *_ in w.due_signals())      # in due-time order
    order = [m for (m,) in w.b.sql("SELECT canonical_id FROM processed_signals ORDER BY rowid")]
    assert order.index(first) < order.index(second)


def test_258_a_commitments_due_signal_neither_holds_nor_answers_a_thread(b) -> None:
    due_soon(b)
    writes(b, day=21)                                     # last in the thread, decided
    b.decide("m7")
    timing(b, counterparty_last=2 * DAY)
    [commitment] = scan(b, "2024-03-23T00:00:00+00:00")
    assert commitment.kind == clock.COMMITMENT and b.ask(decision_owed, SOURCE,
                                                         commitment.canonical_id)
    [thread] = scan(b)
    assert thread.kind == clock.THREAD and thread.message == (SOURCE, "m7")
    for f in (thread, commitment):                        # and neither waits for the other
        assert decide_due(b, f).status == "decided"
