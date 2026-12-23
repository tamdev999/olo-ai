"""A conversation whose last message nothing has followed (Fable's A45–A49): cases 224–237, 270 and
272.

Synthetic messages go through the worker and discovery; ``scan`` is one run of the clock.  The
boundary is 5 March 2024; messages are of March and the periods are days.
"""
from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from olo import clock
from olo.clock import threads
from olo.clock.policy import TimingRefused, approve_timing, timing
from olo.discovery import discover, restate
from olo.discovery.candidates import gather
from olo.discovery.items import ANSWERS, attach
from olo.memory.documents import counterparty_documents
from olo.memory.timeline import timeline
from olo.promises.stage import owed_signals
from olo.store import acquire_run, connect, purge_content
from olo.waits.health import escalated
from tests.olo.activation import DAY, OWNER_ID, activate, use_policy
from tests.olo.loopback_models import JevScript
from tests.olo.promise_doubles import Business
from tests.olo.test_x2_boundary import LATER
from tests.olo.test_x2_boundary import b as _business
from tests.olo.test_x2_canonical import A_ID, B_ID
from tests.olo.test_x2_clock import MUCH_LATER, decide_due, scan
from tests.olo.test_x2_discovery import (
    Crashing,
    Judge,
    Writer,
    advance,
    at,
    content,
    email,
    item,
    items,
    state,
)
from tests.olo.test_x2_model_discovery import CALIBRATED, decide_with, evidence, models, put
from tests.olo.test_x2_participants import ALICE, BOB, CAROL, OWNER, SOURCE, decide, dispute
from tests.olo.test_x2_waits import GONE, TIMES, Mailbox, move, wait
from tests.olo.test_x2_work import w as _worker

pytestmark = pytest.mark.not_integration

b, w = _business, _worker
WORDS = "ZORVEX"


def approve(b: Business, theirs=3 * DAY, ours=None, since="2024-03-05T00:00:00+00:00", **kw):
    return b.ask(lambda c: approve_timing(
        c, SOURCE, counterparty_last=theirs, business_last=ours, effective_from=since,
        approved_by=OWNER_ID, approval="test", now=kw.get("now", at(0))))


def hears(b: Business, msg: str = "m7", *, work: bool = False, judge=None, day: int = 7, **kw):
    """The counterparty writes, and it is decided."""
    b.receive(content(msg, sent=False, day=day, **{"frm": ALICE, **kw}))
    return decided(b, msg, work, judge)


def says(b: Business, msg: str = "m7", *, work: bool = False, judge=None, day: int = 7, **kw):
    b.receive(content(msg, sent=True, day=day, **{"to": (ALICE,), **kw}))
    return decided(b, msg, work, judge)


def decided(b: Business, msg: str, work: bool, judge=None):
    out = b.ask(lambda c: discover(c, SOURCE, msg, judge or Judge(work=work), b.now()))
    assert out.status == "decided", out
    return out


def only(b: Business, msg: str = "m7", now: str = LATER) -> clock.Firing:
    [found] = scan(b, now)
    assert found.kind == clock.THREAD and found.message == (SOURCE, msg)
    return found


# ══ 224, 225: once ═══════════════════════════════════════════════════════════

def test_224_a_silent_thread_fires_once_and_is_decided_once(b) -> None:
    approve(b)
    hears(b)
    assert scan(b, "2024-03-10T08:59:59+00:00") == []             # written on the 7th at nine
    found = only(b, now="2024-03-10T09:00:00+00:00")
    assert found.due_at.startswith("2024-03-10T09:00:00")
    for again in (LATER, MUCH_LATER, "2024-03-08T00:00:00+00:00", LATER):
        assert scan(b, again) == []                               # nor after the clock steps back
    assert decide_due(b, found).decision == "opened"
    assert decide_due(b, found).status == "not_owed" and scan(b) == [] and items(b.p) == 1


def running(b: Business, key: str) -> str:
    return b.ask(lambda c: acquire_run(key, "test", c))


def test_224_a_crash_at_any_write_leaves_the_whole_firing_or_none(b) -> None:
    approve(b)
    hears(b)

    run = running(b, "work:crash")

    def go(at_write: int):
        return b.ask(lambda c: clock.fire(Crashing(c, at_write), LATER, run))
    crashes = 0
    while True:
        try:
            found = go(crashes + 1)
            break
        except RuntimeError:
            crashes += 1
            assert b.sql("SELECT (SELECT COUNT(*) FROM clock_firings), (SELECT COUNT(*) FROM"
                         " signals WHERE kind=?)", (clock.KIND,)) == [(0, 0)]
    assert crashes >= 4 and len(found) == 1 and scan(b) == []


def test_224_two_scans_at_once_fire_it_once(b) -> None:
    approve(b)
    hears(b)

    runs = [running(b, f"work:{n}") for n in range(4)]

    def once(run: str) -> int:
        conn = connect(b.p.db)
        try:
            return len(clock.fire(conn, LATER, run))
        finally:
            conn.close()
    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(once, runs)) == 1
    assert b.sql("SELECT COUNT(*) FROM signals WHERE kind=?", (clock.KIND,)) == [(1,)]


def test_224_through_the_scheduled_run(w) -> None:
    """On time in a run that comes after the period; late where the message came only then."""
    from tests.olo.test_x2_work import got
    w.activated().at = "2024-03-08T00:00:00+00:00"
    approve(w.b, now=w.at)
    assert w.run(got("m7", day=7, body="NOTHING."))[0] == 0 and w.health()["fired"] == 0
    w.at = LATER
    assert w.run(got("m8", day=8, frm=BOB, thread="t8", body="NOTHING."))[0] == 0
    [(due, late), (_, later)] = w.b.sql("SELECT canonical_id, late FROM clock_firings ORDER BY"
                                        " due_at")
    assert w.health()["fired"] == 2 and (late, later) == (0, 1)
    assert w.decisions()["m7"] == ["no_work"] and w.decisions()[due] == ["opened"]
    assert w.run()[0] == 0 and w.decisions()[due] == ["opened"]


def test_225_the_business_wrote_last_and_waits_for_them(b) -> None:
    approve(b, theirs=None, ours=2 * DAY)
    out = hears(b, "m6", day=6, work=True)
    advance(b.p, out.item, "preparing", "awaiting_counterparty")
    says(b, "m7", work=True)                                      # Olo's own reply, read back
    assert item(b.p, "m7") == out.item
    found = only(b)
    assert decide_due(b, found).decision == "answered" and items(b.p) == 1
    assert scan(b, MUCH_LATER) == []


# ══ 226–230: what does not fire ══════════════════════════════════════════════

def test_226_no_policy_or_no_period_for_that_direction_fires_nothing(b) -> None:
    hears(b)
    says(b, "m8", day=8, thread="t8")
    assert scan(b, MUCH_LATER) == []
    approve(b, theirs=None, ours=None)
    assert scan(b, MUCH_LATER) == []
    approve(b, theirs=None, ours=DAY)
    only(b, "m8", MUCH_LATER)
    assert scan(b, MUCH_LATER) == []


def test_a_policy_is_the_owners_for_an_activated_source_and_never_before_its_boundary(b) -> None:
    def refused(source=SOURCE, who=OWNER_ID, since=None, theirs=DAY) -> str:
        with pytest.raises(TimingRefused) as why:
            b.ask(lambda c: approve_timing(c, source, counterparty_last=theirs, business_last=None,
                                           effective_from=since, approved_by=who, approval="x",
                                           now=at(0)))
        return str(why.value)
    assert "not activated" in refused(source="gmail_other")
    assert "boundary" in refused(since="2024-03-04T23:59:59+00:00")
    assert "seconds" in refused(theirs=0) and "offset" in refused(since="2024-03-06")
    assert refused(who="someone@else.example")
    assert b.ask(timing, SOURCE) is None
    made = b.ask(lambda c: approve_timing(c, SOURCE, counterparty_last=DAY, business_last=None,
                                          approved_by=OWNER_ID, approval="x", now=at(7)))
    assert made.version == 1 and made.effective_from == at(7)     # defaults to the approval


def test_227_a_later_message_is_an_answer_whatever_it_says(b) -> None:
    approve(b)
    hears(b)
    says(b, "m8", day=8, body="Noted.")
    assert scan(b, MUCH_LATER) == []                              # m8 is last, and has no period
    hears(b, "m9", day=9)
    assert only(b, "m9").message[1] == "m9"


@pytest.mark.parametrize("held", ["open", "preparing", "awaiting_approval", "handed_off"])
def test_228_an_item_in_hand_or_finished_since_fires_nothing(b, held) -> None:
    approve(b)
    out = hears(b, work=True)
    steps = {"open": (), "preparing": ("preparing",), "handed_off": ("handed_off",),
             "awaiting_approval": ("preparing", "awaiting_approval")}[held]
    advance(b.p, out.item, *steps)
    assert scan(b) == []
    advance(b.p, out.item, "done")
    assert scan(b, MUCH_LATER) == []                              # finished with no message in it


def test_229_only_from_the_boundary_and_the_effective_instant(b) -> None:
    approve(b, since=None, now="2024-03-12T00:00:00+00:00")
    hears(b)
    assert scan(b, MUCH_LATER) == []                              # written before the policy counts
    approve(b, now="2024-03-20T00:00:00+00:00")                   # the owner's explicit choice
    assert only(b).late
    b.receive(content("h1", sent=False, frm=BOB, day=2, thread="h"))
    decided(b, "h1", False)
    assert scan(b, MUCH_LATER) == []                              # before the boundary


def test_a_boundary_moved_past_it_since_the_policy_holds_it(b) -> None:
    approve(b)
    hears(b)
    b.ask(lambda c: activate(c, SOURCE, at="2024-03-08T00:00:00+00:00"))
    assert scan(b, MUCH_LATER) == []


def test_a_policy_changed_between_the_scan_and_its_write_is_the_one_that_counts(b) -> None:
    approve(b)
    hears(b)
    [found] = b.ask(threads.due, LATER)
    assert b.ask(threads.still, LATER, found) == found
    approve(b, since="2024-03-08T00:00:00+00:00")
    assert b.ask(threads.still, LATER, found) is None


def test_230_a_new_version_never_fires_it_again(b) -> None:
    approve(b)
    hears(b)
    only(b)
    approve(b, theirs=30 * DAY)
    assert scan(b, MUCH_LATER) == [] and b.ask(timing, SOURCE).version == 2


# ══ 231–233, 236: what must be known first ═══════════════════════════════════

def test_231_a_purged_last_message_fires_nothing(b) -> None:
    approve(b)
    hears(b)
    b.ask(lambda c: purge_content(SOURCE, c))
    assert scan(b, MUCH_LATER) == []


def test_231_an_earlier_one_purged_fires_and_jev_does_not_dismiss_it_alone(b, tmp_path) -> None:
    approve(b)
    hears(b, "m6", day=6, body=f"The {WORDS} order.")
    b.ask(lambda c: purge_content(SOURCE, c))
    hears(b)
    found = only(b)
    put(b.p, CALIBRATED)
    with models(tmp_path, JevScript({"work": 0.01})) as m:
        decide_with(b.p, found.canonical_id, m, at(30))
        assert evidence(b.p, found.canonical_id)[0] == "triage"
        [told] = [p for p in m.triage_requests("participant") if p.get("gaps")]
        assert "purged" in str(told["gaps"]).lower() or told["gaps"]
        assert WORDS not in str(m.triage_requests("shared"))


def test_232_a_last_message_still_waiting_or_never_read_fires_nothing(b) -> None:
    b.receive(content("own0", sent=True, to=(OWNER,), thread="own"))
    b.ask(use_policy)
    approve(b)
    md, ct = email("m7", sent=False, frm=ALICE, day=7)
    b.receive(md)
    assert scan(b) == []
    b.receive(ct)
    decided(b, "m7", False)
    only(b)                                                       # read and decided
    md, _ = email("m8", sent=False, frm=ALICE, day=8)
    b.receive(md)
    box = Mailbox(GONE)
    for t in TIMES:
        move(b, t, box)
    assert wait(b, "m8").state == "unresolved"
    decided(b, "m8", False)                                       # on its metadata (R3)
    assert scan(b, MUCH_LATER) == []
    assert [g.missing.canonical for g in b.ask(escalated)] == ["m8"]


def test_233_whose_it_is_must_be_settled(b) -> None:
    approve(b)
    dispute(b.p, ALICE, B_ID)
    hears(b)
    assert scan(b, MUCH_LATER) == []
    decide(b.p.db, SOURCE, "c:m7", A_ID)
    decided(b, "m7", False)
    assert only(b).message == (SOURCE, "m7")


def test_236_its_own_decision_owed_fires_nothing(b) -> None:
    approve(b)
    b.receive(content("m7", sent=False, frm=ALICE, day=7))
    assert scan(b) == []
    decided(b, "m7", False)
    only(b)


def test_an_earlier_message_of_someone_else_in_the_thread_is_read_first(b) -> None:
    """Nothing of Alice's is unread: it is the conversation that is."""
    approve(b)
    b.receive(content("m6", sent=False, frm=BOB, day=6))
    hears(b)
    assert scan(b) == []
    decided(b, "m6", False)
    assert only(b).message == (SOURCE, "m7")


def test_270_what_an_unactivated_source_holds_is_a_gap_and_the_thread_fires(w) -> None:
    from tests.olo.test_x2_unread import SECRET, elsewhere, there, told
    from tests.olo.test_x2_work import got
    w.activated().at = "2024-03-08T00:00:00+00:00"
    approve(w.b, now=w.at)
    w.run(got("m7", day=7, body="NOTHING."))
    elsewhere(w, *there("n1"))
    w.at = "2024-03-10T09:00:00+00:00"
    w.asked(), w.asked("jev")
    assert w.run()[0] == 0
    [(due, late)] = w.b.sql("SELECT canonical_id, late FROM clock_firings")
    assert not late and w.decisions()[due] == ["opened"]
    [gap] = told(w)
    assert "has not been read" in gap["missing"] and SECRET not in str(gap)
    assert gap["ref"] not in str(w.asked("jev"))


@pytest.mark.parametrize("joins", [False, True])
def test_272_an_earlier_message_that_arrives_late_holds_it_only_until_it_is_decided(
        b, joins) -> None:
    """Whether or not it joins the matter the last message is in."""
    approve(b)
    if joins:
        waiting_for_them(b)
    out = hears(b, work=joins)
    b.receive(content("m6", sent=False, frm=ALICE, day=6))
    assert scan(b) == []
    decided(b, "m6", joins)
    assert item(b.p, "m6") == out.item
    found = only(b, now=MUCH_LATER)
    assert found.late and scan(b, MUCH_LATER) == []


def test_272_one_that_arrives_and_is_decided_after_the_due_time_makes_it_late(w) -> None:
    from tests.olo.test_x2_work import got
    w.activated().at = "2024-03-08T00:00:00+00:00"
    approve(w.b, now=w.at)
    w.run(got("m7", day=7, body="NOTHING."))
    w.at = LATER
    w.run(got("m6", day=6, body="NOTHING."))
    assert w.b.sql("SELECT thing, late FROM clock_firings") == [(f"sig:{SOURCE}:m7", 1)]


def test_a_message_put_on_a_matter_after_its_decision_has_been_followed(b) -> None:
    approve(b)
    first = waiting_for_them(b)
    hears(b)
    assert [f.message[1] for f in b.ask(threads.due, LATER)] == ["m7"]

    def put_on(c) -> None:
        c.execute("BEGIN IMMEDIATE")
        attach(c, first, SOURCE, "m7", ANSWERS, at(50))
        c.execute("COMMIT")
    b.ask(put_on)
    assert b.ask(threads.due, LATER) == []


def waiting_for_them(b: Business) -> str:
    """A matter of hers, opened by an earlier message, in which the business waits for her."""
    first = hears(b, "m5", day=5, thread="t5", work=True).item
    advance(b.p, first, "preparing", "awaiting_counterparty")
    return first


def test_272_one_decided_before_the_period_ends_makes_it_no_later(w) -> None:
    from tests.olo.test_x2_work import got
    w.activated().at = "2024-03-08T00:00:00+00:00"
    approve(w.b, now=w.at)
    w.run(got("m7", day=7, body="NOTHING."))
    w.run(got("m6", day=6, body="NOTHING."))
    w.at = LATER
    w.run()
    assert w.b.sql("SELECT thing, late FROM clock_firings") == [(f"sig:{SOURCE}:m7", 0)]


def test_272_what_else_happens_to_the_matter_still_counts(b) -> None:
    """The earlier message joins it, and so does one of another thread: that is something new."""
    approve(b)
    first = waiting_for_them(b)
    hears(b, work=True)

    def due() -> set[str]:
        return {f.message[1] for f in b.ask(threads.due, LATER)}
    hears(b, "m6", day=6, work=True)
    assert "m7" in due()
    hears(b, "n1", day=6, thread="t9", work=True)
    assert item(b.p, "n1") == item(b.p, "m7") == first and "m7" not in due()


def test_a_message_that_joins_a_matter_a_person_already_has_fires_nothing(b) -> None:
    """Nothing has moved since its decision: the matter was handed off before it came."""
    approve(b)
    first = hears(b, "m6", day=6, work=True).item
    advance(b.p, first, "handed_off")
    assert hears(b, work=True).item == first and state(b.p, first).status == "handed_off"
    assert scan(b, MUCH_LATER) == []


def test_another_of_theirs_unread_holds_it_as_it_holds_a_commitment(b) -> None:
    approve(b)
    hears(b)
    b.receive(content("m8", sent=False, frm=ALICE, day=8, thread="t8"))
    assert scan(b) == []
    decided(b, "m8", False)
    assert {f.message[1] for f in scan(b)} == {"m7", "m8"}


# ══ 234, 235, 237: whose it is, and what it says ═════════════════════════════

def test_234_the_audience_is_the_messages_and_no_request_mixes_what_is_private(b) -> None:
    """Bob is blind-copied: he is in no shared view, and what only one of them wrote is in no
    request that serves the other."""
    approve(b, theirs=None, ours=DAY)
    hears(b, "p1", day=6, thread="pa", body="Alice's PRIVATE-A.")
    hears(b, "p2", day=6, thread="pb", frm=BOB, body="Bob's PRIVATE-B.")
    says(b, "m7", to=(ALICE,), cc=(CAROL,), bcc=(BOB,))
    found = only(b)
    of, due = b.ask(lambda c: (gather(c, SOURCE, "m7", at(1)).audience,
                               gather(c, SOURCE, found.canonical_id, at(1)).audience))
    assert (due.kind, due.members, due.hidden) == (of.kind, of.members, of.hidden) and due.hidden
    judge = Judge()
    assert decide_due(b, found, judge).status == "decided"
    for _, request in judge.requests:
        assert not ("PRIVATE-A" in request and "PRIVATE-B" in request)
    [shared] = judge.of("shared")
    assert BOB not in shared and "PRIVATE" not in shared


def test_235_what_it_says_is_codes_whatever_the_message_says(b) -> None:
    approve(b)
    hears(b, "m7", body=f"Could you send the {WORDS}?", thread="q")
    hears(b, "m8", frm=BOB, body=f"The {WORDS} is here.", thread="s")
    found = scan(b)
    assert {f.message[1] for f in found} == {"m7", "m8"} and len({f.due_at for f in found}) == 1
    texts = {f.message[1]: b.ask(lambda c, f=f: clock.says(c, f, LATER)) for f in found}
    assert WORDS not in str(texts)
    assert texts["m7"].replace(ALICE, "X") == texts["m8"].replace(BOB, "X")
    assert "wrote last" in texts["m7"] and "25 days ago" in texts["m7"]
    assert "Nothing has followed it" in texts["m7"]
    b.receive(content("m9", sent=False, frm=ALICE, day=9, thread="q"))
    [f] = [f for f in found if f.message[1] == "m7"]
    assert "has since been recorded" in b.ask(lambda c: clock.says(c, f, LATER))


def test_237_a_reply_in_another_thread_leaves_the_matter_to_the_model(b) -> None:
    approve(b)
    hears(b)
    says(b, "m8", day=8, thread="elsewhere")
    found = only(b)
    assert decide_due(b, found, Judge(work=False)).decision == "no_work"


# ══ What a due signal is not (A44.1, A48) ════════════════════════════════════

def test_it_is_no_interaction_timeline_entry_document_or_answer(b) -> None:
    approve(b)
    hears(b)
    found = only(b)
    before = b.ask(lambda c: gather(c, SOURCE, "m7", at(1)).shared.counterparty)
    assert "10 March" not in before.last_interaction
    assert found.canonical_id not in str(b.ask(lambda c: timeline(c, A_ID)))
    assert found.canonical_id not in str(b.ask(lambda c: counterparty_documents(c, "s")))
    assert b.ask(owed_signals) == []
    assert decide_due(b, found, Judge(work=False)).status == "decided"
    assert scan(b, MUCH_LATER) == []                              # nor a later message to wait on


def test_an_expanded_items_restatement_is_not_something_new(b) -> None:
    """Its own decision left a statement owed: written, or withheld by a purge of an earlier
    message, nothing has happened in the matter since."""
    approve(b)
    md, ct = email("m7", sent=False, frm=ALICE, cc=(CAROL,), day=7, metadata_cc=())
    b.receive(md)
    first = decided(b, "m7", True).item
    advance(b.p, first, "preparing", "awaiting_counterparty")
    b.receive(ct)
    decided(b, "m7", True)
    version = state(b.p, first).version
    assert state(b.p, first).statement is None
    assert b.ask(lambda c: restate(c, first, Writer(), b.now()))
    assert state(b.p, first).version == version + 1
    only(b)


def test_no_approved_version_is_ever_edited(b) -> None:
    approve(b)
    for change in ("UPDATE thread_timings SET counterparty_last=1", "DELETE FROM thread_timings"):
        with pytest.raises(sqlite3.IntegrityError):
            b.sql(change)
    assert b.ask(timing, SOURCE).counterparty_last == 3 * DAY
