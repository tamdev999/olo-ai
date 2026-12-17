"""X2 work items, hardening of e6b08f56ad after independent verification: a linked record
whose newest revision the ledger refused, the stale-decision check's audience and context
restrictions, T6 while the message waits, and the decision's label when other items merge.

Each test failed on e6b08f56ad.  Messages and calendar events are ingested and settled by the
real worker on synthetic data; judging uses the deterministic typed doubles.
"""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from olo.discovery import Kind, discover, signal_audience
from olo.discovery.passes import EQUALLY_APPLICABLE, SelectionAnswer
from olo.store import connect
from tests.olo.test_calendar_commitments import ALICE as CAL_A
from tests.olo.test_calendar_commitments import BOB as CAL_B
from tests.olo.test_calendar_commitments import CAROL as CAL_C
from tests.olo.test_calendar_commitments import OWNER as CAL_OWNER
from tests.olo.test_calendar_commitments import event
from tests.olo.test_x2_canonical import A_ID, AT, B_ID
from tests.olo.test_x2_discovery import (
    Judge,
    advance,
    at,
    content,
    dumped,
    email,
    judge_signal,
    opened,
    people,
    run,
    state,
    tables,
)
from tests.olo.test_x2_discovery_remediation import (
    PAIR,
    T10,
    T11,
    T12,
    Shop,
    line_of,
    relation,
)
from tests.olo.test_x2_participants import (
    ALICE,
    BOB,
    OWNER,
    SOURCE,
    crm,
    decide,
    dispute,
    pipeline,
    with_conn,
)

pytestmark = pytest.mark.not_integration


@pytest.fixture
def shop(tmp_path):
    from tests.olo.fake_google import FakeGoogleServer
    with FakeGoogleServer(email=CAL_OWNER) as fake:
        yield Shop(fake, tmp_path)


def _owed(conn, source: str, canonical: str):
    from olo.discovery import decision_owed
    return decision_owed(conn, source, canonical)


# ══ A newest revision the ledger refused (P2; verification note N1) ═════════

def test_a_newest_revision_the_ledger_refused_withholds_the_record(shop, monkeypatch) -> None:
    """P2: an event with Alice and Bob; its newest revision moves the slot and the ledger
    refuses it for good (``ledger_invalid``).  Who the newest revision is for was never
    recorded: the record is withheld, never stated from the state before it."""
    from olo import calendar_commitments
    from olo.ledger import ApplyResult, OutcomeKind
    shop.event(event("e9", "2027-01-15", updated=T11, guests=PAIR))
    rid = shop.record("e9")
    assert rid in line_of(shop.gathered(*shop.revision("e9", T11)))           # the control
    real = calendar_commitments.record

    def refusing(conn, rev, **kw):
        if "T12:00" in rev.occurred_at:
            return ApplyResult(OutcomeKind.INVALID, None, None, "refused by the ledger")
        return real(conn, rev, **kw)
    monkeypatch.setattr(calendar_commitments, "record", refusing)
    shop.event(event("e9", "2027-01-16", updated=T12, guests=PAIR))
    newest = shop.revision("e9", T12)
    assert shop.query("SELECT commitment_status, commitment_outcome FROM signal_resolution"
                      " WHERE source=? AND signal_id=?", newest) == [("skipped",
                                                                      "ledger_invalid")]
    g = shop.gathered(*shop.revision("e9", T11))
    assert g.shared.records == () and rid not in dumped(g.shared)


# ══ The stale-decision check (W5): audience and context restrictions ═════════

def test_an_audience_learned_while_judging_makes_the_judgement_stale(tmp_path) -> None:
    """W5, M1: the business wrote with Bob and an address of its own, not yet known as its
    own, in Bcc (hidden).  While the message is judged the business sends from that address:
    the message's audience is now Bob alone, though no participant, basis or candidate
    changed.  Nothing judged for the earlier audience is written; judged again, Bob's item
    answers it."""
    second = "desk@shop.example"
    p = pipeline(tmp_path)
    people(p)
    crm(p.db, "crm9", AT, ("cid_ed000000000000000009", "Ed", (second,)))
    crm(p.db, "crm9", datetime(2024, 2, 2, tzinfo=UTC),
        ("cid_ed000000000000000009", "Ed", ("ed@elsewhere.example",)), snapshot=True)
    run(p, content("m0", sent=False, frm=BOB, thread="tb"))
    bobs = opened(p, "m0", at(0))
    run(p, content("m1", sent=True, to=(OWNER,), bcc=(BOB, second), thread="tx"))
    assert with_conn(p, lambda c: signal_audience(c, SOURCE, "m1")).kind == Kind.HIDDEN

    def learn():
        run(p, content("m2", sent=True, frm=second, to=(OWNER,), thread="ty"))
        run(p)
    before = tables(p)
    out = judge_signal(p, "m1", Judge(during=learn), at(1))
    assert out.status == "stale" and tables(p) == before
    now = with_conn(p, lambda c: signal_audience(c, SOURCE, "m1"))
    assert now.kind == Kind.PARTIES and now.members == frozenset({"address:" + BOB})
    out = judge_signal(p, "m1", Judge(), at(2))
    assert out.decision == "answered" and out.item == bobs


def test_a_record_leaving_the_audiences_view_while_judging_makes_the_judgement_stale(
        shop) -> None:
    """W5, P2: an email from Alice to Bob links an event with them both; while it is judged,
    a revision replaces Bob with Carol.  The judge was shown a record Bob may no longer see:
    nothing is written, and judged again the record is not shown."""
    shop.event(event("e3", "2027-01-15", updated=T10, guests=PAIR))
    rid = shop.record("e3")
    shop.mail("m1", frm=CAL_A, to=(CAL_OWNER,), cc=(CAL_B,), uid="e3@google.com")

    def replace():
        shop.event(event("e3", "2027-01-15", updated=T11,
                         guests=((CAL_A, "accepted"), (CAL_C, "accepted"))))
    conn = connect(shop.db)
    try:
        first = Judge(during=replace)
        out = discover(conn, "gmail_biz", "m1", first, at(0))
        [shown] = first.of("shared")
        assert rid in shown and out.status == "stale"
        again = Judge()
        assert discover(conn, "gmail_biz", "m1", again, at(1)).decision == "opened"
        [request] = again.of("shared")
        assert rid not in request
    finally:
        conn.close()


# ══ T6 while the message waits ═══════════════════════════════════════════════

def test_a_change_of_audience_kind_owes_no_decision_while_the_message_waits(
        tmp_path, monkeypatch) -> None:
    """T6, R3: Alice's disputed message opened an undetermined item on its metadata; its
    content arrives but the switch to it is not recorded (the message waits), and then its
    identity is settled.  The audience kind changed, but no decision is owed until the wait
    ends; then it is owed and made."""
    from olo.canonical import Waiting, basis
    p = pipeline(tmp_path)
    people(p)
    dispute(p, ALICE, B_ID)
    md, ct = email("m1", sent=False, frm=ALICE, thread="u1")
    run(p, md)
    mine = opened(p, "m1", at(0))
    assert state(p, mine).kind == Kind.UNDETERMINED
    monkeypatch.setattr("olo.canonical.record_switches", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("disk full")))
    run(p, ct)
    decide(p.db, SOURCE, "m1", A_ID)                 # settles the address on both records
    run(p)
    assert isinstance(with_conn(p, lambda c: basis(c, SOURCE, "m1")), Waiting)
    assert with_conn(p, lambda c: signal_audience(c, SOURCE, "m1")).kind == Kind.PARTIES
    assert with_conn(p, lambda c: _owed(c, SOURCE, "m1")) is None
    monkeypatch.undo()
    run(p)
    assert with_conn(p, lambda c: _owed(c, SOURCE, "m1")) is not None
    out = judge_signal(p, "m1", Judge(), at(1))
    assert out.status == "decided" and out.item == mine


# ══ The decision's label when other items merge ══════════════════════════════

def test_a_merge_between_other_items_leaves_a_reopened_items_decision_reopened(
        tmp_path) -> None:
    """W6, W7: Alice's finished item is reconsidered as new work on the message's content;
    selection merges two of her other, unfinished items with each other, not with it.  Her
    item is reopened, and the decision says so."""
    p = pipeline(tmp_path)
    people(p)
    md1, ct1 = email("m1", sent=False, frm=ALICE, thread="t1")
    run(p, md1)
    mine = opened(p, "m1", at(0))
    run(p, content("m0", sent=False, frm=ALICE, thread="t0"),
        content("m2", sent=False, frm=ALICE, thread="t2"))
    x = opened(p, "m0", at(1), confirm=())
    y = opened(p, "m2", at(2), confirm=())
    advance(p, mine, "done")
    run(p, ct1)
    judge = Judge(select=lambda r: SelectionAnswer(((x, y),), EQUALLY_APPLICABLE))
    out = judge_signal(p, "m1", judge, at(3))
    assert judge.of("select")
    assert out.status == "decided" and out.item == mine
    assert out.decision == "reopened" and not state(p, mine).finished
    assert state(p, y).merged and relation(p, x, "m1") == "informs"
