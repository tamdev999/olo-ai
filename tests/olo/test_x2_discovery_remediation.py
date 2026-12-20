"""X2 work items and candidate gathering, remediation of c45d7d9c12: the defects both Neon
reviews established, and Fable's rulings P1–P5 (linked provider records with no counterparty)
and T1–T6 (K3 matching in the reconsideration decision), each through Olo's own paths with
deterministic typed judge doubles.

Every test here failed on c45d7d9c12 or demonstrates a ruling made after it.  Messages and
calendar events are ingested and settled by the real worker on synthetic data.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

import pytest

from olo.discovery import Kind, discover, restate, signal_audience
from olo.discovery.candidates import gather, linked, words
from olo.discovery.items import (
    STOPPED_REASON,
    answering_item,
    current,
    merge,
    readable,
    transition,
)
from olo.discovery.passes import (
    EQUALLY_APPLICABLE,
    ParticipantAnswer,
    SelectionAnswer,
    SharedAnswer,
)
from olo.store import connect
from tests.olo.activation import activate
from tests.olo.test_calendar_commitments import ALICE as CAL_A
from tests.olo.test_calendar_commitments import BOB as CAL_B
from tests.olo.test_calendar_commitments import CAROL as CAL_C
from tests.olo.test_calendar_commitments import OWNER as CAL_OWNER
from tests.olo.test_calendar_commitments import event
from tests.olo.test_x2_canonical import A_ID, AT, B_ID
from tests.olo.test_x2_discovery import (
    NOISY,
    Crashing,
    Judge,
    Writer,
    A,
    B,
    advance,
    at,
    content,
    dumped,
    email,
    item,
    items,
    judge_signal,
    opened,
    people,
    run,
    state,
    tables,
)
from tests.olo.test_x2_participants import (
    ALICE,
    BOB,
    CAROL,
    OWNER,
    SOURCE,
    crm,
    decide,
    dispute,
    pipeline,
    resolve,
    with_conn,
)

pytestmark = pytest.mark.not_integration


def _owed(conn, source: str, canonical: str):
    from olo.discovery import decision_owed
    return decision_owed(conn, source, canonical)


def merged_into(p, gone: str, keep: str) -> None:
    def go(c):
        c.execute("BEGIN IMMEDIATE")
        merge(c, keep, gone, True, at(20))
        c.execute("COMMIT")
    with_conn(p, go)


def relation(p, item_id: str, msg: str) -> str:
    row = with_conn(p, lambda c: c.execute(
        "SELECT relation FROM work_item_signals WHERE item_id=? AND canonical_id=?",
        (item_id, msg)).fetchone())
    return row[0] if row else ""


# ══ Merge trees (Neon technical B1, architectural NB1) ═══════════════════════

def test_a_survivor_is_restated_from_the_signals_of_the_item_merged_into_it(tmp_path) -> None:
    """E4, W7: m2's item merged into m1's; m2's content then names Bob.  The survivor answers
    m2 through its merge tree, expands, and is restated from m2 — which only it holds."""
    p = pipeline(tmp_path)
    people(p)
    md1, _ = email("m1", sent=False, frm=ALICE, thread="t1")
    md2, ct2 = email("m2", sent=False, frm=ALICE, cc=(BOB,), metadata_cc=(), thread="t2")
    run(p, md1, md2)                               # no content from this mailbox yet
    first, second = opened(p, "m1", at(0)), opened(p, "m2", at(1), confirm=())
    merged_into(p, second, first)
    run(p, ct2)
    out = judge_signal(p, "m2", Judge(), at(3))
    assert out.item == first and state(p, first).audience == frozenset({A, B})
    assert state(p, first).statement is None
    writer = Writer()
    assert with_conn(p, lambda c: restate(c, first, writer, at(4)))
    [request] = writer.requests
    assert "sig:gmail_biz:m2" in request and BOB in request
    assert "sig:gmail_biz:m1" not in request                # Alice's alone: withheld


def test_a_merged_items_thread_still_links_notices_to_the_survivor(tmp_path) -> None:
    """K2, W7: two linked notices' items merge; a third notice in the absorbed item's thread is
    linked to the survivor and is its candidate."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("n1", sent=False, frm=NOISY, thread="x1"),
        content("n2", sent=False, frm=NOISY, thread="x2"),
        content("n3", sent=False, frm=NOISY, thread="x2"))
    first, second = opened(p, "n1", at(0)), opened(p, "n2", at(1), confirm=())
    merged_into(p, second, first)                 # the K5 link is the caller's judgement
    assert with_conn(p, lambda c: linked(c, SOURCE, "n3", first))
    g = with_conn(p, lambda c: gather(c, SOURCE, "n3", at(2)))
    assert {i for i, _ in g.snapshot} == {first}
    from olo.discovery.items import merged_tree
    assert with_conn(p, lambda c: merged_tree(c, first)) == tuple(sorted((first, second)))


def test_a_survivor_keeps_the_identified_addresses_of_the_item_merged_into_it(tmp_path) -> None:
    """E2, W7: Dave's address settles on one item only; after the merge the survivor's early
    versions are readable by Dave's contact."""
    dave, d_id = "dave@w.com", "cid_da7e0000000000000004"
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m1", sent=False, frm=ALICE, to=(dave,), bcc=(OWNER,), thread="t1"),
        content("m2", sent=False, frm=ALICE, to=(dave,), bcc=(OWNER,), thread="t2"))
    first, second = opened(p, "m1", at(0)), opened(p, "m2", at(1), confirm=())
    crm(p.db, "crm1", AT, (d_id, "Dave Dunn", (dave,)))
    run(p)
    assert judge_signal(p, "m2", Judge(confirm=()), at(2)).item == second   # identified
    merged_into(p, second, first)
    d = f"contact:{d_id}"
    assert with_conn(p, lambda c: readable(c, first, 1, frozenset({A, d})))
    assert with_conn(p, lambda c: readable(c, second, 1, frozenset({A, d})))


def test_attaching_never_moves_an_answer_out_of_another_items_tree(tmp_path) -> None:
    """W3: only an item of the answering item's own merge tree takes the answer."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m1", sent=False, frm=ALICE, thread="t1"),
        content("m2", sent=False, frm=ALICE, thread="t2"))
    first, second = opened(p, "m1", at(0)), opened(p, "m2", at(1), confirm=())

    def steal(c):
        from olo.discovery.items import ANSWERS, attach
        c.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.IntegrityError):
            attach(c, second, SOURCE, "m1", ANSWERS, at(2))
        c.execute("ROLLBACK")
    with_conn(p, steal)
    assert item(p, "m1") == first


# ══ Reconsideration matches (Neon architectural B2, technical B2) ════════════

def bcc_upgrade(tmp_path):
    """The business wrote to Alice with Bob in Bcc, decided on metadata (no Bcc there).  Bob
    has his own item; Alice and Bob have a joint one."""
    p = pipeline(tmp_path)
    people(p)
    md0, _ = email("m0", sent=False, frm=BOB, thread="tb")
    md5, _ = email("m5", sent=False, frm=ALICE, cc=(BOB,), thread="tab")
    md1, ct1 = email("m1", sent=True, to=(ALICE,), bcc=(BOB,), thread="ta",
                     body="We are cancelling the joint order.")
    run(p, md0, md5, md1)
    bobs = opened(p, "m0", at(0))
    joint = opened(p, "m5", at(1), confirm=())
    mine = opened(p, "m1", at(2), confirm=())
    run(p, ct1)
    return p, bobs, joint, mine


def test_an_upgrade_informs_the_bcc_recipients_item_and_stops_the_shared_one(tmp_path) -> None:
    """M3, K4, M4: content shows Bob in Bcc and a body about the joint order.  Alice's item
    keeps the message; Bob's own item is informed in Bob's own pass; the joint item is stopped
    with the neutral reason."""
    p, bobs, joint, mine = bcc_upgrade(tmp_path)
    judge = Judge(confirm={bobs, joint})
    out = judge_signal(p, "m1", judge, at(3))
    assert out.status == "decided" and out.item == mine and items(p) == 3
    assert {k for k, _ in judge.requests} == {"shared", "participant"}
    assert relation(p, bobs, "m1") == "informs" and state(p, bobs).version == 2
    stopped = state(p, joint)
    assert stopped.status == "handed_off" and stopped.reason == STOPPED_REASON
    [shared] = judge.of("shared")
    assert BOB not in shared and bobs not in shared
    assert judge_signal(p, "m1", Judge(), at(4)).status == "not_owed"


def test_a_jev_dismissal_of_a_finished_items_signal_is_no_answer(tmp_path) -> None:
    """M7: reconsidering a finished item, Jev may not dismiss; nothing is written."""
    p = pipeline(tmp_path)
    people(p)
    md, ct = email("m1", sent=False, frm=ALICE)
    run(p, md)
    mine = opened(p, "m1", at(0))
    advance(p, mine, "done")
    run(p, ct)
    before = tables(p)
    out = judge_signal(p, "m1", Judge(work=False, by="jev"), at(2))
    assert out.status == "undecided" and tables(p) == before
    assert judge_signal(p, "m1", Judge(work=False, by="triage"), at(3)).decision == "kept"
    assert state(p, mine).status == "done"


def test_an_upgrade_whose_body_shows_another_items_matter_merges_them(tmp_path) -> None:
    """R5, S1, W7: decided on metadata as new work; its content shows it is Alice's earlier
    matter.  Selection merges the two; the earlier-opened survives and answers the message."""
    p = pipeline(tmp_path)
    people(p)
    md0, _ = email("m0", sent=False, frm=ALICE, thread="t0")
    md1, ct1 = email("m1", sent=False, frm=ALICE, thread="t1")
    run(p, md0, md1)
    older, mine = opened(p, "m0", at(0)), opened(p, "m1", at(1), confirm=())
    run(p, ct1)
    judge = Judge(select=lambda r: SelectionAnswer(((mine, older),), mine))
    out = judge_signal(p, "m1", judge, at(2))
    assert out.status == "decided" and out.item == older and state(p, mine).merged
    assert item(p, "m1") == older and items(p) == 2
    [selection] = judge.of("select")
    assert mine in selection and older in selection


# ══ Merges and malformed answers (Neon technical B3) ═════════════════════════

def three_alice_items(tmp_path):
    p = pipeline(tmp_path)
    people(p)
    run(p, *(content(f"m{n}", sent=False, frm=ALICE, thread=f"t{n}") for n in range(4)))
    w = [opened(p, f"m{n}", at(n), confirm=()) for n in range(3)]
    return p, w


@pytest.mark.parametrize("pairs", ["chain", "duplicate", "reversed"])
def test_a_merge_chain_or_a_repeated_pair_is_written_once(tmp_path, pairs) -> None:
    p, (w1, w2, w3) = three_alice_items(tmp_path)
    merges = {"chain": ((w1, w2), (w2, w3)), "duplicate": ((w1, w2), (w1, w2)),
              "reversed": ((w2, w3), (w1, w2), (w3, w1))}[pairs]
    out = judge_signal(p, "m3", Judge(select=lambda r: SelectionAnswer(merges, w2)), at(5))
    assert out.status == "decided" and out.item == w1
    gone = (w2, w3) if pairs != "duplicate" else (w2,)
    assert all(state(p, g).merged for g in gone)
    assert not state(p, w1).merged


class Malformed(Judge):
    """Answers of the right type with a field of the wrong shape."""

    def __init__(self, field: str, **kw):
        super().__init__(**kw)
        self.field = field

    def shared(self, request):
        good = super().shared(request)
        bad = {"statement": {"statement": None}, "urgency": {"urgency": "high"},
               "same_matter": {"same_matter": set(good.same_matter)},
               "work": {"work": "yes"}}.get(self.field)
        return SharedAnswer(**{**good.__dict__, **bad}) if bad else good

    def participant(self, request):
        good = super().participant(request)
        return ParticipantAnswer(list(good.same_matter)) if self.field == "private" else good

    def select(self, request):
        if self.field == "merges":
            return SelectionAnswer((("a", "b", "c"),), EQUALLY_APPLICABLE)
        if self.field == "answers":
            return SelectionAnswer((), None)
        return super().select(request)


@pytest.mark.parametrize("field", ["statement", "urgency", "same_matter", "work", "merges",
                                   "answers"])
def test_a_malformed_answer_writes_nothing_and_is_retried(tmp_path, field) -> None:
    p, (w1, w2, _) = three_alice_items(tmp_path)
    before = tables(p)
    out = judge_signal(p, "m3", Malformed(field, confirm={w1, w2}), at(5))
    assert out.status == "undecided" and tables(p) == before
    assert judge_signal(p, "m3", Judge(confirm={w1, w2}), at(6)).status == "decided"


def test_a_malformed_participant_answer_writes_nothing(tmp_path) -> None:
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=BOB, thread="tb"),
        content("m1", sent=True, to=(ALICE,), bcc=(BOB,), thread="tc"))
    opened(p, "m0", at(0))
    before = tables(p)
    assert judge_signal(p, "m1", Malformed("private"), at(1)).status == "undecided"
    assert tables(p) == before


# ══ Identity of every record (Neon technical B4) ═════════════════════════════

def test_a_message_whose_other_record_failed_identity_gets_no_decision(tmp_path,
                                                                       monkeypatch) -> None:
    """Obligation 6: the metadata settled; settling the content, which names Bob in Bcc,
    failed.  The message has no audience and no decision until it is settled."""
    from olo import runner
    p = pipeline(tmp_path)
    people(p)
    md, ct = email("m1", sent=True, to=(ALICE,), bcc=(BOB,))
    run(p, md)
    mine = opened(p, "m1", at(0))
    real = runner._participant_outcome

    def failing(conn, sig, *a, **kw):
        if sig.external_id == "c:m1":
            raise RuntimeError("settlement failed")
        return real(conn, sig, *a, **kw)
    monkeypatch.setattr(runner, "_participant_outcome", failing)
    run(p, ct)
    assert with_conn(p, lambda c: c.execute(
        "SELECT identity_status FROM signal_resolution WHERE signal_id='c:m1'").fetchone()[0]
    ) == "failed"
    assert with_conn(p, lambda c: signal_audience(c, SOURCE, "m1")) is None
    before = tables(p)
    judge = Judge()
    assert judge_signal(p, "m1", judge, at(1)).status == "not_owed"
    assert tables(p) == before and judge.requests == [] and state(p, mine).version == 1


# ══ Guards and dates (Neon architectural NB2, NB3) ═══════════════════════════

def test_a_handoff_only_item_takes_no_preparation_status(tmp_path) -> None:
    """K1: an undetermined or hidden item may only be handed off, done or dismissed."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m1", sent=True, to=(OWNER,), bcc=(ALICE, BOB), thread="tz"))
    hidden = opened(p, "m1", at(0))
    assert state(p, hidden).kind == Kind.HIDDEN

    def go(c, status):
        c.execute("BEGIN IMMEDIATE")
        done = transition(c, hidden, current(c, hidden).version, status, "", at(1))
        c.execute("COMMIT")
        return done
    for status in ("preparing", "awaiting_approval", "awaiting_counterparty"):
        assert not with_conn(p, go, status)
    assert with_conn(p, go, "handed_off")


@pytest.mark.parametrize("value,now,said", [
    ("2024-03-20T23:30:00+00:00", "2024-03-21T05:00:00+00:00", "1 day ago"),   # 5½ hours
    ("2024-03-20T14:00:00+00:00", "2024-03-20T08:00:00+00:00", "today"),       # same day
    ("2024-03-22T00:30:00+00:00", "2024-03-21T23:00:00+00:00", "1 day ahead"),
])
def test_relative_days_are_the_business_calendars(value, now, said) -> None:
    """§6: time facts in words count calendar days in the business's time zone."""
    conn = sqlite3.connect(":memory:")
    try:
        assert words(conn, value, now).endswith(f", {said}")
    finally:
        conn.close()


# ══ K3 matching in the identifying decision (Fable's T1–T6) ══════════════════

def ambiguous(p, msg: str, n: int, **kw) -> str:
    """Alice's address is disputed: her message *msg* is ambiguous and opens an undetermined
    item; returns it."""
    run(p, content(msg, sent=False, frm=ALICE, thread=f"u{msg}", **kw))
    mine = opened(p, msg, at(n), statement=f"MARK-OLD-{msg}")
    assert state(p, mine).kind == Kind.UNDETERMINED
    return mine


def settled(p, *msgs: str) -> None:
    for m in msgs:
        decide(p.db, SOURCE, f"c:{m}", A_ID)
    run(p)


def alice_item(p, msg: str, n: int, *, disputed: bool = False, **kw) -> str:
    run(p, content(msg, sent=False, frm=ALICE, thread=f"h{msg}", **kw))
    if disputed:
        settled(p, msg)
    return opened(p, msg, at(n), confirm=(), statement=f"Alice's {msg}")


def test_settling_beside_alices_item_merges_in_that_decision(tmp_path) -> None:
    """T1–T3: Alice's item first; then her disputed message opens an undetermined item; once
    settled, they merge in the decision that identifies it — no third message.  The earlier
    item survives with its statement, unblocked."""
    p = pipeline(tmp_path)
    people(p)
    hers = alice_item(p, "m0", 0)
    dispute(p, ALICE, B_ID)
    mine = ambiguous(p, "m1", 1)
    settled(p, "m1")
    from olo.canonical import owed
    assert with_conn(p, lambda c: owed(c, SOURCE, "m1")) is not None
    judge = Judge(echo=True)
    out = judge_signal(p, "m1", judge, at(2))
    assert out.status == "decided" and out.item == hers
    assert state(p, mine).merged and item(p, "m1") == hers
    now = state(p, hers)
    assert now.statement == "Alice's m0" and now.status == "open"
    assert not with_conn(p, lambda c: restate(c, hers, Writer(), at(3)))   # nothing blocked
    for _, request in judge.requests:
        assert "MARK-OLD-m1" not in request


def test_the_undetermined_item_opened_first_survives_blocked_and_is_restated_from_both(
        tmp_path) -> None:
    """T4: the newly identified item opened first survives; it stays blocked until restated
    from both items' shared signals; its old statement reaches no request."""
    p = pipeline(tmp_path)
    people(p)
    dispute(p, ALICE, B_ID)
    mine = ambiguous(p, "m1", 0)
    hers = alice_item(p, "m2", 1, disputed=True)
    settled(p, "m1")
    out = judge_signal(p, "m1", Judge(), at(2))
    assert out.item == mine and state(p, hers).merged
    now = state(p, mine)
    assert now.kind == Kind.PARTIES and now.audience == frozenset({A})
    assert now.statement is None and now.status == "open"
    assert not with_conn(p, lambda c: restate(c, mine, Writer(fail=True), at(3)))
    assert state(p, mine).statement is None and state(p, hers).merged   # the merge stands
    writer = Writer()
    assert with_conn(p, lambda c: restate(c, mine, writer, at(4)))
    [request] = writer.requests
    assert "sig:gmail_biz:m1" in request and "sig:gmail_biz:m2" in request
    assert "MARK-OLD-m1" not in request and "Alice's m2" not in request


def test_a_different_audience_is_informed_and_the_identified_item_keeps_the_signal(
        tmp_path) -> None:
    p = pipeline(tmp_path)
    people(p)
    hers = alice_item(p, "m0", 0)
    dispute(p, ALICE, B_ID)
    mine = ambiguous(p, "m1", 1, cc=(BOB,))
    settled(p, "m1")
    out = judge_signal(p, "m1", Judge(), at(2))
    assert out.item == mine and relation(p, hers, "m1") == "informs"
    assert state(p, mine).audience == frozenset({A, B}) and state(p, mine).statement is None


def test_with_no_match_the_identified_item_continues_alone(tmp_path) -> None:
    p = pipeline(tmp_path)
    people(p)
    dispute(p, ALICE, B_ID)
    mine = ambiguous(p, "m1", 0)
    settled(p, "m1")
    judge = Judge()
    out = judge_signal(p, "m1", judge, at(1))
    assert out.item == mine and judge.requests == [] and items(p) == 1
    assert state(p, mine).kind == Kind.PARTIES and state(p, mine).statement is None
    assert with_conn(p, lambda c: restate(c, mine, Writer(), at(2)))


def test_of_several_equal_matches_selection_names_the_one_it_merges_with(tmp_path) -> None:
    p = pipeline(tmp_path)
    people(p)
    first, second = alice_item(p, "m0", 0), alice_item(p, "m5", 1)
    dispute(p, ALICE, B_ID)
    mine = ambiguous(p, "m1", 2)
    settled(p, "m1")
    judge = Judge(select=lambda r: SelectionAnswer((), second))
    out = judge_signal(p, "m1", judge, at(3))
    assert out.item == second and state(p, mine).merged
    assert relation(p, first, "m1") == "informs"
    [selection] = judge.of("select")
    assert "MARK-OLD-m1" not in selection and mine not in selection


def test_the_identified_items_signal_stops_a_shared_item_safely(tmp_path) -> None:
    """M4 in the identifying decision."""
    p = pipeline(tmp_path)
    people(p)
    joint = alice_item(p, "m0", 0, cc=(BOB,))
    dispute(p, ALICE, B_ID)
    mine = ambiguous(p, "m1", 1)
    settled(p, "m1")
    out = judge_signal(p, "m1", Judge(), at(2))
    assert out.item == mine
    stopped = state(p, joint)
    assert stopped.status == "handed_off" and stopped.reason == STOPPED_REASON


def test_a_finished_and_an_unfinished_item_merge_into_an_unfinished_one(tmp_path) -> None:
    """T4: a finished survivor never swallows open work."""
    p = pipeline(tmp_path)
    people(p)
    hers = alice_item(p, "m0", 0)
    advance(p, hers, "done")
    dispute(p, ALICE, B_ID)
    mine = ambiguous(p, "m1", 1)
    settled(p, "m1")
    out = judge_signal(p, "m1", Judge(), at(2))
    assert out.item == hers and state(p, mine).merged
    assert state(p, hers).status == "open"


@pytest.mark.parametrize("handoff", ["safe stop", "private reason"])
def test_a_handoff_survives_the_merge_and_no_private_reason_crosses_items(tmp_path,
                                                                          handoff) -> None:
    """T4 and E1: the undetermined item survives; the other item's handoff stands on it; only
    a safe stop's neutral reason crosses."""
    p = pipeline(tmp_path)
    people(p)
    dispute(p, ALICE, B_ID)
    mine = ambiguous(p, "m1", 0, cc=(BOB,))
    joint = alice_item(p, "m2", 1, disputed=True, cc=(BOB,))
    if handoff == "safe stop":
        run(p, content("m5", sent=False, frm=ALICE, thread="hm5"))
        settled(p, "m5")
        assert judge_signal(p, "m5", Judge(confirm={joint}), at(2)).status == "decided"
        assert state(p, joint).reason == STOPPED_REASON
    else:
        advance(p, joint, "handed_off", now=at(2), reason="MARK-PRIVATE-REASON")
    settled(p, "m1")
    out = judge_signal(p, "m1", Judge(confirm={joint}), at(3))
    assert out.item == mine and state(p, joint).merged
    now = state(p, mine)
    assert now.status == "handed_off" and now.statement is None
    assert now.reason == (STOPPED_REASON if handoff == "safe stop" else "")


def test_an_identity_handoff_ends_once_identity_is_known(tmp_path) -> None:
    """T4: a handoff made only because identity was unknown ends; the item returns to open."""
    p = pipeline(tmp_path)
    people(p)
    dispute(p, ALICE, B_ID)
    mine = ambiguous(p, "m1", 0)
    advance(p, mine, "handed_off", reason="Who is this?")
    settled(p, "m1")
    assert judge_signal(p, "m1", Judge(), at(1)).item == mine
    assert state(p, mine).status == "open" and state(p, mine).reason == ""


def test_hidden_to_parties_when_the_messages_other_record_names_a_visible_party(
        tmp_path) -> None:
    """K3 from hidden: judged on its content alone (Bob and Carol in Bcc, no visible party),
    the message's metadata then shows Alice in Cc.  The hidden item takes Alice's audience and
    merges with Alice's item; Bob's and Carol's own items are informed in their own passes."""
    p = pipeline(tmp_path)
    people(p)
    hers = alice_item(p, "m0", 0)
    run(p, content("m8", sent=False, frm=BOB, thread="tb"),
        content("m9", sent=False, frm=CAROL, thread="tc"))
    bobs, carols = opened(p, "m8", at(1), confirm=()), opened(p, "m9", at(2), confirm=())
    md, ct = email("m1", sent=True, to=(OWNER,), bcc=(BOB, CAROL), metadata_cc=(ALICE,),
                   thread="tx")
    run(p, ct)
    hidden = opened(p, "m1", at(3), confirm=())
    assert state(p, hidden).kind == Kind.HIDDEN
    run(p, md)
    judge = Judge()
    out = judge_signal(p, "m1", judge, at(4))
    assert out.item == hers and state(p, hidden).merged
    assert relation(p, bobs, "m1") == "informs" and relation(p, carols, "m1") == "informs"
    for request in judge.of("shared"):
        assert BOB not in request and CAROL not in request


def test_a_bcc_recipient_found_to_be_the_business_makes_the_decision_owed(tmp_path) -> None:
    """T6: the business wrote to Bob and to an address of its own not yet known as its own,
    both in Bcc (hidden).  Once the business sends from that address, the message has one Bcc
    recipient, Bob, its audience — no participant was added, but the decision is owed, and
    Bob's item merges with it."""
    second = "desk@shop.example"
    p = pipeline(tmp_path)
    people(p)
    crm(p.db, "crm9", AT, ("cid_ed000000000000000009", "Ed", (second,)))
    crm(p.db, "crm9", datetime(2024, 2, 2, tzinfo=UTC),
        ("cid_ed000000000000000009", "Ed", ("ed@elsewhere.example",)), snapshot=True)
    run(p, content("m0", sent=False, frm=BOB, thread="tb"))
    bobs = opened(p, "m0", at(0))
    run(p, content("m1", sent=True, to=(OWNER,), bcc=(BOB, second), thread="tx"))
    hidden = opened(p, "m1", at(1), confirm=())
    assert state(p, hidden).kind == Kind.HIDDEN
    run(p, content("m2", sent=True, frm=second, to=(OWNER,), thread="ty"))
    run(p)                                   # the business's addresses as learned now
    from olo.canonical import owed
    assert with_conn(p, lambda c: owed(c, SOURCE, "m1")) is None
    import shutil
    shutil.copy(p.db, tmp_path / "before.db")
    out = judge_signal(p, "m1", Judge(), at(2))
    assert out.status == "decided" and out.item == bobs and state(p, hidden).merged
    conn = connect(tmp_path / "before.db")
    try:
        assert _owed(conn, SOURCE, "m1") == "audience kind changed"
    finally:
        conn.close()


@pytest.mark.parametrize("link", [True, False])
def test_undetermined_to_none_merges_only_with_a_linked_notice(tmp_path, link) -> None:
    """K3, K5: a notice copied to a disputed address is ambiguous; the address turns out to be
    the business's own, so the notice names no outside party.  It merges with an earlier
    notice's item only through a positive link (the same thread)."""
    desk, d_id = "desk@shop.example", "cid_de5k00000000000000009"
    p = pipeline(tmp_path)
    people(p)
    crm(p.db, "crm1", AT, (d_id, "Desk", (desk,)))
    run(p, content("n0", sent=False, frm=NOISY, thread="tn"))
    notice = opened(p, "n0", at(0))
    dispute(p, desk, B_ID)
    run(p, content("n1", sent=False, frm=NOISY, cc=(desk,), thread="tn" if link else "tm"))
    mine = opened(p, "n1", at(1), confirm=())
    assert state(p, mine).kind == Kind.UNDETERMINED
    run(p, content("m7", sent=True, frm=desk, to=(OWNER,), thread="ty"))
    resolve(p.db, desk, d_id)
    run(p)
    assert with_conn(p, lambda c: signal_audience(c, SOURCE, "n1")).kind == Kind.NONE
    out = judge_signal(p, "n1", Judge(), at(2))
    if link:
        assert out.item == notice and state(p, mine).merged
    else:
        assert out.item == mine and state(p, mine).kind == Kind.NONE and items(p) == 2


def k3_ready(tmp_path):
    p = pipeline(tmp_path)
    people(p)
    hers = alice_item(p, "m0", 0)
    dispute(p, ALICE, B_ID)
    mine = ambiguous(p, "m1", 1)
    settled(p, "m1")
    return p, hers, mine


def test_a_failure_or_crash_writes_nothing_and_a_retry_succeeds(tmp_path) -> None:
    """T5: the identified item stays handoff-only and the decision owed."""
    import shutil
    p, hers, mine = k3_ready(tmp_path)
    before = tables(p)

    class Failing(Judge):
        def shared(self, request):
            raise TimeoutError("triage timed out")
    assert judge_signal(p, "m1", Failing(), at(2)).status == "undecided"
    assert tables(p) == before and state(p, mine).kind == Kind.UNDETERMINED
    assert with_conn(p, lambda c: _owed(c, SOURCE, "m1"))
    shutil.copy(p.db, tmp_path / "count.db")
    counter = Crashing(connect(tmp_path / "count.db"), 10 ** 9)
    try:
        assert discover(counter, SOURCE, "m1", Judge(), at(2)).status == "decided"
    finally:
        counter.close()
    for n in range(1, counter.writes + 1):
        conn = Crashing(connect(p.db), n)
        try:
            with pytest.raises(RuntimeError):
                discover(conn, SOURCE, "m1", Judge(), at(2))
        finally:
            conn.close()
        assert tables(p) == before, n
    assert judge_signal(p, "m1", Judge(), at(3)).item == hers


def test_a_concurrent_change_to_the_answering_item_makes_the_judgement_stale(tmp_path) -> None:
    """M1, T5: the identified item moves on while the signal is judged; nothing is written."""
    p, hers, mine = k3_ready(tmp_path)
    before = tables(p)

    def bump():
        advance(p, mine, "handed_off", now=at(2), reason="while judging")
    out = judge_signal(p, "m1", Judge(during=bump), at(3))
    assert out.status == "stale"
    assert {k: v for k, v in tables(p).items() if k != "work_item_versions"} == \
        {k: v for k, v in before.items() if k != "work_item_versions"}
    assert state(p, mine).kind == Kind.UNDETERMINED and not state(p, hers).merged
    assert judge_signal(p, "m1", Judge(), at(4)).item == hers


def test_a_blocked_candidate_makes_the_identifying_decision_wait(tmp_path) -> None:
    """T5, E3: a candidate being restated: the signal waits; once restated, it is matched."""
    p = pipeline(tmp_path)
    people(p)
    md0, ct0 = email("m0", sent=False, frm=ALICE, cc=(BOB,), metadata_cc=(), thread="t0")
    run(p, md0)
    hers = opened(p, "m0", at(0))
    run(p, ct0)
    assert judge_signal(p, "m0", Judge(), at(1)).item == hers      # expanded: blocked
    assert state(p, hers).statement is None
    dispute(p, ALICE, B_ID)
    mine = ambiguous(p, "m1", 2, cc=(BOB,))
    settled(p, "m1")
    before = tables(p)
    assert judge_signal(p, "m1", Judge(), at(3)).status == "waiting" and tables(p) == before
    assert with_conn(p, lambda c: restate(c, hers, Writer(), at(4)))
    out = judge_signal(p, "m1", Judge(), at(5))
    assert out.item == hers and state(p, mine).merged


def test_a_signal_arriving_before_restatement_waits_then_joins_without_a_duplicate(
        tmp_path) -> None:
    """T5: between the identifying decision and restatement, Alice writes again."""
    p = pipeline(tmp_path)
    people(p)
    dispute(p, ALICE, B_ID)
    mine = ambiguous(p, "m1", 0)
    alice_item(p, "m2", 1, disputed=True)
    settled(p, "m1")
    assert judge_signal(p, "m1", Judge(), at(2)).item == mine     # survivor, blocked
    run(p, content("m3", sent=False, frm=ALICE, thread="hm3"))
    settled(p, "m3")
    assert judge_signal(p, "m3", Judge(), at(3)).status == "waiting"
    assert with_conn(p, lambda c: restate(c, mine, Writer(), at(4)))
    count = items(p)
    out = judge_signal(p, "m3", Judge(), at(5))
    assert out.decision == "answered" and out.item == mine and items(p) == count


def test_the_old_statement_of_an_identified_item_reaches_no_request(tmp_path) -> None:
    """T2: matching uses the signal, never the undetermined item's statement."""
    p, hers, mine = k3_ready(tmp_path)
    judge = Judge(echo=True)
    judge_signal(p, "m1", judge, at(2))
    assert judge.requests
    for _, request in judge.requests:
        assert "MARK-OLD-m1" not in request and mine not in request
    assert "MARK-OLD-m1" not in dumped(state(p, hers))


# ══ Linked provider records (Neon architectural B1; Fable's P1–P5) ═══════════

class Shop:
    """One business on the fake Google server: its mailbox and calendar, one olo.db, through
    the real adapters and worker."""

    def __init__(self, fake, tmp_path) -> None:
        from olo.adapters.gcal import GcalAdapter
        from olo.adapters.gmail import GmailAdapter
        from olo.google.http import GoogleClient
        client = GoogleClient(fake.make_credentials("biz", gmail_readonly=True))
        client._access_token = fake.tokens.access_token
        self.fake = fake
        self.gmail = GmailAdapter({"account": "biz"}, client=client)
        self.gcal = GcalAdapter({"account": "biz", "lookback_days": "30"}, client=client)
        self.db = tmp_path / "olo.db"
        self.sync(self.gmail)                                  # the history cursor
        self.mail("own0", frm=CAL_OWNER, to=(CAL_OWNER,), labels=("SENT",))
        conn = connect(self.db)
        try:
            activate(conn, self.gmail.source, self.gcal.source)
        finally:
            conn.close()

    def sync(self, adapter, commitment: bool = True) -> None:
        from olo.commitments import CommitmentStageConfig
        from olo.runner import run_source
        r = run_source(adapter, db_path=self.db,
                       commitment=CommitmentStageConfig() if commitment else None)
        assert r.status == "succeeded", r.error

    def event(self, *resources: dict, commitment: bool = True) -> None:
        for r in resources:
            self.fake.calendar.put_event(r)
        self.sync(self.gcal, commitment)

    def mail(self, msg_id: str, *, frm: str, to=(), cc=(), bcc=(), uid: str = "",
             labels=("INBOX", "UNREAD")) -> None:
        from tests.olo import gmail_fixtures as gf
        body = gf.invitation("Please see the meeting.", uid) if uid else gf.alternative(
            "Hello.", "<p>Hello.</p>")
        headers = gf.message_headers(frm=frm, to=", ".join(to), cc=", ".join(cc),
                                     subject="Meeting", msg_id=msg_id)
        headers += [{"name": "Bcc", "value": ", ".join(bcc)}] if bcc else []
        self.fake.gmail.add_message(msg_id, labels=list(labels), subject="Meeting",
                                    from_=frm, to=", ".join(to),
                                    payload=gf.with_headers(body, headers))
        self.sync(self.gmail)

    def query(self, sql: str, params: tuple = ()) -> list:
        conn = connect(self.db)
        try:
            return [tuple(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    def record(self, eid: str) -> str:
        from olo.calendar_commitments import event_key
        from olo.ledger import record_for_key
        conn = connect(self.db)
        try:
            return record_for_key(conn, event_key("primary", eid))
        finally:
            conn.close()

    def revision(self, eid: str, updated: str) -> tuple[str, str]:
        [found] = self.query("SELECT source, external_id FROM signals WHERE"
                             " json_extract(payload, '$.event_id')=? AND"
                             " json_extract(payload, '$.updated')=?", (eid, updated))
        return found

    def gathered(self, source: str, canonical: str):
        conn = connect(self.db)
        try:
            return gather(conn, source, canonical, at(0))
        finally:
            conn.close()

    def contact(self, email: str) -> str:
        [(cid,)] = self.query("SELECT DISTINCT contact_id FROM contact_identifiers WHERE"
                              " identifier_value=?", (email,))
        return cid

    def dispute(self, email: str) -> None:
        conn = connect(self.db)
        try:
            conn.execute("INSERT INTO identifier_conflicts (identifier_type, identifier_value,"
                         " existing_contact_id, new_contact_id, source, detected_at)"
                         " VALUES ('email', ?, ?, 'cid_x0000000000000000000', 'crm2', 'x')",
                         (email, self.contact(email)))
            conn.commit()
        finally:
            conn.close()


@pytest.fixture
def shop(tmp_path):
    from tests.olo.fake_google import FakeGoogleServer
    with FakeGoogleServer(email=CAL_OWNER) as fake:
        yield Shop(fake, tmp_path)


T10, T11, T12 = ("2026-11-20T10:00:00.000Z", "2026-11-20T11:00:00.000Z",
                 "2026-11-20T12:00:00.000Z")
PEOPLE = (CAL_A, CAL_B, CAL_C, "Alice", "Bob", "Carol", "Customer", "Site visit", "gcal:",
          CAL_OWNER)


def line_of(g) -> str:
    [line] = g.shared.records
    return line


def test_a_held_records_line_is_its_holders_state_never_a_late_revision_of_another(
        shop) -> None:
    """§5, B1: Carol held the event, then Bob; Carol's older revision arrives late and is the
    record's highest version.  Bob's own context states Bob's current state only."""
    shop.event(event("e1", "2027-01-15", updated=T10, guests=((CAL_C, "accepted"),)))
    shop.event(event("e1", "2027-01-15", updated=T12, guests=((CAL_B, "accepted"),)))
    shop.event(event("e1", "2027-01-20", updated=T11, guests=((CAL_C, "accepted"),)))
    rid = shop.record("e1")
    g = shop.gathered(*shop.revision("e1", T12))
    [held] = g.shared.counterparty.provider_records
    assert held.startswith(f"calendar.event {rid}: scheduled for Friday 15 January 2027")
    assert "20 January" not in dumped(g.shared) and g.shared.records == ()


def test_an_event_with_alice_and_bob_is_stated_in_their_shared_context(shop) -> None:
    """P1, P4: status and time; no attendee, organiser, count, title or provider key."""
    shop.event(event("e2", "2027-01-15", updated=T10,
                     guests=((CAL_A, "accepted"), (CAL_B, "accepted"))))
    rid = shop.record("e2")
    g = shop.gathered(*shop.revision("e2", T10))
    line = line_of(g)
    assert line.startswith(f"calendar.event {rid}: scheduled for Friday 15 January 2027 at"
                           " 20:00")
    for word in PEOPLE + ("2 ", "attendee", "organis"):
        assert word not in line
    assert g.shared.counterparty is None


def test_an_attendee_only_revision_moves_the_record_out_of_bobs_contexts(shop) -> None:
    """P2: Bob is replaced by Carol at the same slot (no new record version).  Contexts
    serving Bob lose the record; one serving Alice and Carol may state it."""
    shop.event(event("e3", "2027-01-15", updated=T10,
                     guests=((CAL_A, "accepted"), (CAL_B, "accepted"))))
    shop.event(event("e3", "2027-01-15", updated=T11,
                     guests=((CAL_A, "accepted"), (CAL_C, "accepted"))))
    rid = shop.record("e3")
    assert len(shop.query("SELECT 1 FROM provider_record_versions WHERE record_id=?",
                          (rid,))) == 1                      # nothing new was recorded
    assert shop.gathered(*shop.revision("e3", T10)).shared.records == ()
    assert rid in line_of(shop.gathered(*shop.revision("e3", T11)))


def test_an_email_to_alice_and_bob_states_no_record_bob_is_not_on(shop) -> None:
    """P1, P5: the email links (by iCalendar UID) to Alice's own event and to Alice and
    Carol's; its shared context states neither and says nothing of them.  Alice's own email
    states her event in her one-party context."""
    shop.event(event("e4", "2027-01-15", updated=T10),
               event("e5", "2027-01-16", updated=T10,
                     guests=((CAL_A, "accepted"), (CAL_C, "accepted"))))
    held, theirs = shop.record("e4"), shop.record("e5")
    shop.mail("m1", frm=CAL_A, to=(CAL_OWNER,), cc=(CAL_B,), uid="e4@google.com")
    shop.mail("m2", frm=CAL_A, to=(CAL_OWNER,), cc=(CAL_B,), uid="e5@google.com")
    for msg, rid in (("m1", held), ("m2", theirs)):
        g = shop.gathered("gmail_biz", msg)
        assert len(g.audience.members) == 2
        assert g.shared.records == () and g.shared.counterparty is None
        assert rid not in dumped(g)
    shop.mail("m3", frm=CAL_A, to=(CAL_OWNER,), uid="e4@google.com")
    own = shop.gathered("gmail_biz", "m3")
    [line] = own.shared.counterparty.provider_records
    assert line.startswith(f"calendar.event {held}: scheduled") and own.shared.records == ()


def test_signals_with_no_party_see_only_records_with_none_and_undetermined_or_hidden_none(
        shop) -> None:
    """P1: a notice sees the record of an event with no outside party, never one with
    parties; an ambiguous or hidden message sees no record at all."""
    shop.event(event("e6", "2027-01-15", updated=T10, guests=()),
               event("e2", "2027-01-16", updated=T10,
                     guests=((CAL_A, "accepted"), (CAL_B, "accepted"))))
    alone, pair = shop.record("e6"), shop.record("e2")
    shop.mail("n1", frm=NOISY, to=(CAL_OWNER,), uid="e6@google.com")
    shop.mail("n2", frm=NOISY, to=(CAL_OWNER,), uid="e2@google.com")
    assert alone in line_of(shop.gathered("gmail_biz", "n1"))
    assert shop.gathered("gmail_biz", "n2").shared.records == ()
    shop.mail("m5", frm=CAL_A, to=(CAL_OWNER,), cc=(CAL_B,), uid="e2@google.com")
    assert pair in line_of(shop.gathered("gmail_biz", "m5"))     # the control
    shop.mail("m7", frm=CAL_OWNER, to=(CAL_OWNER,), bcc=(CAL_A, CAL_B), uid="e2@google.com",
              labels=("SENT",))
    hidden = shop.gathered("gmail_biz", "m7")
    assert hidden.audience.kind == Kind.HIDDEN and hidden.shared.records == ()
    assert all(c.records == () for c in hidden.private.values())
    shop.dispute(CAL_A)
    shop.mail("m6", frm=CAL_A, to=(CAL_OWNER,), cc=(CAL_B,), uid="e2@google.com")
    undetermined = shop.gathered("gmail_biz", "m6")
    assert undetermined.audience.kind == Kind.UNDETERMINED
    assert undetermined.shared.records == () and pair not in dumped(undetermined)


def test_a_record_passing_from_several_to_alice_to_others_states_only_the_current_state(
        shop) -> None:
    """P3: several parties, then Alice, then two others, each at a new slot.  The others'
    context states the slot recorded since the last change of counterparty; the first group,
    no longer on the event, sees nothing."""
    shop.event(event("e7", "2027-01-15", updated=T10,
                     guests=((CAL_A, "accepted"), (CAL_B, "accepted"))))
    shop.event(event("e7", "2027-01-16", updated=T11, guests=((CAL_A, "accepted"),)))
    shop.event(event("e7", "2027-01-17", updated=T12,
                     guests=((CAL_B, "accepted"), (CAL_C, "accepted"))))
    line = line_of(shop.gathered(*shop.revision("e7", T12)))
    assert "17 January" in line and "15 January" not in line and "16 January" not in line
    assert shop.gathered(*shop.revision("e7", T10)).shared.records == ()


def test_no_state_since_the_last_change_of_counterparty_states_nothing(shop) -> None:
    """P3: the record's latest change of counterparty left no state of its own (written here
    by the ledger's own change-of-counterparty call); the earlier period's state is history:
    the record is omitted, never "no stated time"."""
    from olo.ledger import held_state, reassign
    shop.event(event("e8", "2027-01-15", updated=T10,
                     guests=((CAL_A, "accepted"), (CAL_B, "accepted"))))
    shop.event(event("e8", "2027-01-15", updated=T11, guests=((CAL_A, "accepted"),)))
    rid = shop.record("e8")
    conn = connect(shop.db)
    try:
        conn.execute("BEGIN IMMEDIATE")
        assert reassign(conn, rid, "", source_doc_id="gcal:primary:e8@later",
                        source_kind="calendar.event.changed",
                        occurred_at="2026-11-20T12:00:00+00:00",
                        recorded_at="2026-11-20T12:00:01+00:00").outcome.value == "updated"
        conn.execute("COMMIT")
        assert held_state(conn, rid) is None
    finally:
        conn.close()
    g = shop.gathered(*shop.revision("e8", T11))                  # Alice: on the newest
    assert g.shared.records == () and rid not in dumped(g.shared)
    assert "no stated time" not in dumped(g)


PAIR = ((CAL_A, "accepted"), (CAL_B, "accepted"))
LATER = event("e9", "2027-01-15", updated=T12, guests=PAIR)


def _late(shop, monkeypatch) -> None:
    shop.event(event("e9", "2027-01-20", updated=T10,
                     guests=((CAL_A, "accepted"), (CAL_C, "accepted"))))


def _unprocessed(shop, monkeypatch) -> None:
    shop.event(LATER, commitment=False)


def _ambiguous(shop, monkeypatch) -> None:
    shop.dispute(CAL_A)
    shop.event(LATER)


def _failed(shop, monkeypatch) -> None:
    from olo import runner
    real = runner._participant_outcome

    def failing(conn, sig, *a, **kw):
        if sig.kind.startswith("calendar.") and "T12" in json.dumps(sig.payload):
            raise RuntimeError("settlement failed")
        return real(conn, sig, *a, **kw)
    monkeypatch.setattr(runner, "_participant_outcome", failing)
    shop.event(LATER)


def _unreadable(shop, monkeypatch) -> None:
    shop.event({**LATER, "updated": ""})


def _deleted(shop, monkeypatch) -> None:
    from tests.olo.test_calendar_commitments import cancelled
    shop.event(cancelled("e9", updated=T12))


#: How the newest revision after the first came to be, by case.
NEWEST = {"late": _late, "unprocessed": _unprocessed, "ambiguous": _ambiguous,
          "failed": _failed, "unreadable": _unreadable, "deleted": _deleted}


@pytest.mark.parametrize("newest", NEWEST)
def test_a_late_newest_is_ignored_and_any_other_doubtful_newest_withholds(
        shop, newest, monkeypatch) -> None:
    """P2: an event with Alice and Bob; then another revision.  A late one (older provider
    time) is never the newest; the newest unprocessed, ambiguous, failed, unreadable or a
    deletion stub withholds the record."""
    shop.event(event("e9", "2027-01-15", updated=T11, guests=PAIR))
    rid = shop.record("e9")
    NEWEST[newest](shop, monkeypatch)
    g = shop.gathered(*shop.revision("e9", T11))
    if newest != "late":
        assert g.shared.records == () and rid not in dumped(g.shared)
        return
    line = line_of(g)
    assert rid in line and "15 January" in line and "20 January" not in line
    assert shop.gathered(*shop.revision("e9", T10)).shared.records == ()


def test_notices_linked_through_a_withheld_record_are_candidates_without_its_contents(
        shop) -> None:
    """P5, K2: the record links two notices without being shown to either."""
    shop.event(event("e14", "2027-01-15", updated=T10,
                     guests=((CAL_A, "accepted"), (CAL_B, "accepted"))))
    rid = shop.record("e14")
    shop.mail("n1", frm=NOISY, to=(CAL_OWNER,), uid="e14@google.com")
    shop.mail("n2", frm=NOISY, to=(CAL_OWNER,), uid="e14@google.com")
    conn = connect(shop.db)
    try:
        first, second = Judge(), Judge(confirm=())
        out = discover(conn, "gmail_biz", "n1", first, at(0))
        assert out.decision == "opened"
        assert discover(conn, "gmail_biz", "n2", second, at(1)).decision == "opened"
    finally:
        conn.close()
    [request] = second.of("shared")
    assert out.item in request
    for judge in (first, second):
        for _, request in judge.requests:
            assert rid not in request and "15 January" not in request
