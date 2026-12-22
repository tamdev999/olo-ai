"""X2 work items and candidate gathering: Fable's rulings W1–W8, M1–M8, S1–S3, E1–E7, K1–K5,
each demonstrated through Olo's own paths (olo.discovery) with deterministic, typed judge
doubles.  Same-matter quality belongs to the labelled evaluation, not here.

Messages are ingested and settled by the real worker (olo.runner) on synthetic data; every
model request a pass makes is captured, so isolation is checked on what each request held.

Shown elsewhere: W8 due signals (``test_x2_clock.py``) and the operator's single view of an
undetermined item with its identity question (K3; ``test_x2_operator.py``).  Carried forward (not
demonstrable before their milestone): M6 recipients and E5 sessions, transcripts, rejection
comments and proposals (X3), and E6 timelines and memory of work items (when items are projected).
"""
from __future__ import annotations

import dataclasses
import json
import sqlite3
from datetime import UTC, datetime

import pytest

from olo.adapters.gmail import GmailAdapter
from olo.adapters.gmail_full import build_email_content_signal
from olo.discovery import Kind, Reach, discover, restate, signal_audience
from olo.discovery.audience import (
    BUSINESS,
    SignalAudience,
    address_member,
    contact_member,
    equal_audiences,
    reach,
)
from olo.discovery.candidates import gather
from olo.discovery.evidence import (
    NOT_ASKED,
    Conclusion,
    JevEvidence,
    PassEvidence,
    TriageEvidence,
)
from olo.discovery.items import (
    STOPPED_REASON,
    MergeRefused,
    answering_item,
    current,
    merge,
    open_item,
    operator_links,
    readable,
    readable_versions,
    survivor,
    transition,
    usable,
)
from olo.discovery.passes import (
    EQUALLY_APPLICABLE,
    ParticipantAnswer,
    SelectionAnswer,
    SharedAnswer,
)
from olo.store import connect
from tests.olo.activation import activate
from tests.olo.test_x2_canonical import A_ID, AT, B_ID, C_ID, raw
from tests.olo.test_x2_canonical import people as crm_people
from tests.olo.test_x2_participants import (
    ALICE,
    BOB,
    CAROL,
    DAVE,
    OWNER,
    SOURCE,
    crm,
    decide,
    dispute,
    pipeline,
    with_conn,
)

pytestmark = pytest.mark.not_integration

D_ID = "cid_da7e0000000000000004"
NOISY = "noreply@shop.example"
A, B, C, D = (contact_member(x) for x in (A_ID, B_ID, C_ID, D_ID))


def at(minute: int) -> str:
    return datetime(2024, 3, 20, 12, minute, tzinfo=UTC).isoformat()


# ── Messages ─────────────────────────────────────────────────────────────────

def email(msg_id: str, *, sent: bool, frm: str = OWNER, to=(OWNER,), cc=(), bcc=(),
          day: int = 1, thread: str = "t1", body: str = "Please confirm the order.",
          metadata_cc=None):
    """``(metadata, content)`` of one Gmail message, as the adapters build them (the metadata
    carries no Bcc; *metadata_cc* lets the two records disagree on Cc)."""
    def shaped(cc_):
        r = raw(msg_id, sent=sent, frm=frm, to=to, cc=cc_, bcc=bcc, day=day, body=body)
        r["threadId"] = thread
        return r
    md = GmailAdapter({"account": "biz"})._message_to_signal(
        shaped(cc if metadata_cc is None else metadata_cc), "1")
    return md, build_email_content_signal(SOURCE, shaped(cc), "1")


def content(msg_id: str, **kw):
    return email(msg_id, **kw)[1]


def run(p, *signals) -> None:
    p.run(*signals, projection=False)


def people(p) -> None:
    """Alice, Bob and Carol in the CRM, and the business's own address learned from mail it
    sent (as the worker learns it); its mailbox activated before any of its messages (A1)."""
    crm_people(p)
    run(p, email("own0", sent=True, to=(OWNER,), thread="own")[0])   # metadata only
    with_conn(p, activate, SOURCE)


# ── The judge double ─────────────────────────────────────────────────────────

def dumped(obj: object) -> str:
    return json.dumps(dataclasses.asdict(obj), sort_keys=True,
                      default=lambda o: sorted(o) if isinstance(o, frozenset) else str(o))


class Judge:
    """A deterministic typed judge: confirms every candidate it is shown unless told which,
    and records every request.  *echo* writes the whole shared request into the statement and
    reason, as the most careless model could.  Its evidence states what it is: Jev not asked,
    and its own typed answer (U1: a dismissal carries triage's explicit "no work"; U7: a message
    the business wrote has a promise answer, "no promise")."""

    def __init__(self, *, work: bool = True, by: str = "triage", confirm=None, select=None,
                 statement: str = "", echo: bool = False, during=None, fail_select=False):
        self.work, self.by, self.confirm, self.choice = work, by, confirm, select
        self.statement, self.echo, self.during, self.fail_select = statement, echo, during, \
            fail_select
        self.requests: list[tuple[str, str]] = []

    def _same(self, context) -> frozenset[str]:
        shown = frozenset(c.item_id for c in context.candidates)
        return shown if self.confirm is None else shown & frozenset(self.confirm)

    def shared(self, request) -> SharedAnswer:
        self.requests.append(("shared", dumped(request)))
        if self.during:
            hook, self.during = self.during, None
            hook()
        text = dumped(request) if self.echo else (
            self.statement or f"Reply about {request.context.signal.handle}")
        promise = False if request.business_side else None     # U7: asked of these only
        typed = (("work", "work" if self.work else "no_work"),) + (
            (("promise", "no_promise"),) if request.business_side else ())
        conclusions = (Conclusion("promise", False, "triage"),) if request.business_side else ()
        evidence = PassEvidence(
            JevEvidence(NOT_ASKED),
            TriageEvidence(typed, text[:400], "typed double", "typed double"), "none",
            conclusions)
        return SharedAnswer(self.work, 0.5, text if self.work else "", text[:400],
                            self._same(request.context), self.by, promise, evidence)

    def participant(self, request) -> ParticipantAnswer:
        self.requests.append(("participant", dumped(request)))
        same = self._same(request.context)
        if not request.gaps:
            return ParticipantAnswer(same)
        work = "work" if self.work else "no_work"         # A13: asked when told of a gap
        return ParticipantAnswer(same, PassEvidence(JevEvidence(NOT_ASKED), TriageEvidence(
            (("same_matter", tuple(sorted(same))), ("work", work)), "typed double",
            "typed double", "typed double"), "none", (
                Conclusion("work", self.work, "triage"),)), work)

    def select(self, request) -> SelectionAnswer:
        self.requests.append(("select", dumped(request)))
        if self.fail_select:
            raise TimeoutError("triage timed out")
        return self.choice(request) if callable(self.choice) else SelectionAnswer(
            (), EQUALLY_APPLICABLE)

    def of(self, kind: str) -> list[str]:
        return [r for k, r in self.requests if k == kind]


class Writer:
    def __init__(self, statement: str = "Restated from shared messages.", fail: bool = False):
        self.statement, self.fail, self.requests = statement, fail, []

    def restate(self, request):
        self.requests.append(dumped(request))
        if self.fail:
            raise TimeoutError("writer timed out")
        return self.statement, "restated"


def judge_signal(p, msg_id: str, judge, now: str, source: str = SOURCE):
    return with_conn(p, lambda c: discover(c, source, msg_id, judge, now))


def item(p, msg_id: str, source: str = SOURCE) -> str:
    return with_conn(p, lambda c: answering_item(c, source, msg_id))


def state(p, item_id: str, version=None):
    return with_conn(p, lambda c: current(c, item_id, version))


def items(p) -> int:
    return with_conn(p, lambda c: c.execute("SELECT COUNT(*) FROM work_items").fetchone()[0])


def advance(p, item_id: str, *statuses: str, now: str = at(50), reason: str = "") -> None:
    def go(c):
        for s in statuses:
            c.execute("BEGIN IMMEDIATE")
            assert transition(c, item_id, current(c, item_id).version, s,
                              reason or f"to {s}", now)
            c.execute("COMMIT")
    with_conn(p, go)


def opened(p, msg_id: str, now: str, **kw) -> str:
    """Ingest-free: judge an already ingested message as new work; return its item."""
    out = judge_signal(p, msg_id, Judge(**kw), now)
    assert out.status == "decided" and out.decision == "opened", out
    return out.item


def tables(p) -> dict[str, int]:
    names = ("work_items", "work_item_versions", "work_item_audience", "work_item_signals",
             "work_item_operator_links", "work_decisions", "processed_signals")
    return with_conn(p, lambda c: {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                                    for t in names})


# ══ Identity: W1–W7 ══════════════════════════════════════════════════════════

ORDERS = {"metadata first": ("md", "ct"), "content first": ("ct", "md"),
          "together": ("both",)}


@pytest.mark.parametrize("order", ORDERS)
def test_every_arrival_order_and_a_retry_give_one_item(tmp_path, order) -> None:
    """W2, W6: whatever order the records arrive in, and with a repeat of each, the message
    has one item; a later record keeps it at a new version."""
    p = pipeline(tmp_path)
    people(p)
    md, ct = email("m1", sent=False, frm=ALICE)
    steps = ORDERS[order]
    for n, step in enumerate(steps):
        run(p, *((md, ct) if step == "both" else (md if step == "md" else ct,)))
        judge_signal(p, "m1", Judge(), at(n))
        judge_signal(p, "m1", Judge(), at(n + 10))          # a retry: nothing is owed
    run(p, md, ct)
    judge_signal(p, "m1", Judge(), at(30))
    assert items(p) == 1
    assert state(p, item(p, "m1")).audience == frozenset({A})


def test_a_second_opening_is_refused_by_the_database_even_after_a_merge(tmp_path) -> None:
    """W2: a canonical signal opens at most one item, ever."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE), content("m1", sent=False, frm=ALICE))
    first = opened(p, "m0", at(0))
    second = opened(p, "m1", at(1), confirm=())

    def again(c, msg):
        with pytest.raises(sqlite3.IntegrityError):
            open_item(c, SOURCE, msg, Kind.PARTIES, frozenset({A}), "again", "", at(2))
        c.rollback()
    with_conn(p, again, "m1")
    with_conn(p, lambda c: (c.execute("BEGIN IMMEDIATE"),
                            merge(c, first, second, False, at(3)), c.execute("COMMIT")))
    assert state(p, second).merged and survivor_of(p, second) == first
    with_conn(p, again, "m1")
    assert items(p) == 2


def survivor_of(p, item_id: str) -> str:
    return with_conn(p, lambda c: survivor(c, item_id))


class Crashing:
    """A connection that fails at its *at*-th write."""

    def __init__(self, conn, at_write: int):
        self._conn, self.at, self.writes = conn, at_write, 0

    def _count(self, sql: str) -> None:
        if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            self.writes += 1
            if self.writes == self.at:
                raise RuntimeError(f"crash at write {self.at}")

    def execute(self, sql, params=()):
        self._count(sql)
        return self._conn.execute(sql, params)

    def executemany(self, sql, rows):
        self._count(sql)
        return self._conn.executemany(sql, rows)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def private_cancellation(tmp_path):
    """Alice's own item (awaiting approval) and an Alice-and-Bob item; Alice then writes
    privately about both."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE, thread="ta"),
        content("m1", sent=False, frm=ALICE, cc=(BOB,), thread="tb"))
    mine = opened(p, "m0", at(0), statement="Alice's own order")
    ours = opened(p, "m1", at(1), statement="The joint order", confirm=())
    advance(p, mine, "preparing", "awaiting_approval")
    run(p, content("m2", sent=False, frm=ALICE, thread="tc",
                   body="PRIVATE-CANCEL-MARK: cancel it, but do not tell Bob."))
    return p, mine, ours


def test_a_crash_at_each_write_leaves_the_whole_effect_or_none(tmp_path) -> None:
    """W5: a crash at any write of a decision's effect leaves nothing; the retry writes it
    all."""
    import shutil
    p, mine, ours = private_cancellation(tmp_path)
    before = tables(p)
    shutil.copy(p.db, tmp_path / "count.db")
    counter = Crashing(connect(tmp_path / "count.db"), 10 ** 9)
    try:
        assert discover(counter, SOURCE, "m2", Judge(confirm={mine, ours}), at(5)).status \
            == "decided"
    finally:
        counter.close()
    assert counter.writes >= 8
    for n in range(1, counter.writes + 1):
        conn = Crashing(connect(p.db), n)
        try:
            with pytest.raises(RuntimeError):
                discover(conn, SOURCE, "m2", Judge(confirm={mine, ours}), at(5))
        finally:
            conn.close()
        assert tables(p) == before, n
    out = judge_signal(p, "m2", Judge(confirm={mine, ours}), at(6))
    assert out.status == "decided" and out.item == mine
    assert state(p, ours).status == "handed_off"


def test_a_candidate_that_changes_or_appears_while_judging_forces_a_fresh_judgement(
        tmp_path) -> None:
    """W5: the candidate set or a candidate's version moved on while it was judged."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE), content("m1", sent=False, frm=ALICE),
        content("m2", sent=False, frm=ALICE))
    first = opened(p, "m0", at(0))

    def bump():
        advance(p, first, "preparing", now=at(2))              # a candidate's version moves
    out = judge_signal(p, "m1", Judge(during=bump), at(3))
    assert out.status == "stale" and state(p, first).version == 2

    def appear():
        assert judge_signal(p, "m2", Judge(confirm=()), at(4)).decision == "opened"
    out = judge_signal(p, "m1", Judge(during=appear), at(5))   # a new candidate appears
    assert out.status == "stale"
    out = judge_signal(p, "m1", Judge(select=lambda r: SelectionAnswer((), first)), at(6))
    assert out.decision == "answered" and out.item == first


def test_two_signals_on_one_matter_in_one_run_give_one_item(tmp_path) -> None:
    """W5: both judged with no item to attach to; the second to be written is refused, judged
    again and attaches."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m1", sent=False, frm=ALICE), content("m2", sent=False, frm=ALICE))
    out = judge_signal(p, "m2", Judge(during=lambda: judge_signal(p, "m1", Judge(), at(1))),
                       at(2))
    assert out.status == "stale"
    out = judge_signal(p, "m2", Judge(), at(3))
    assert out.decision == "answered" and out.item == item(p, "m1") and items(p) == 1


def test_one_message_concerning_two_items_changes_both_and_has_one_answering_item(
        tmp_path) -> None:
    """W3: both versions increase and both waiting proposals are superseded."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE, thread="ta"),
        content("m1", sent=False, frm=ALICE, thread="tb"))
    x, y = opened(p, "m0", at(0)), opened(p, "m1", at(1), confirm=())
    for i in (x, y):
        advance(p, i, "preparing", "awaiting_approval")
    before = {i: state(p, i).version for i in (x, y)}
    run(p, content("m2", sent=False, frm=ALICE, thread="tc"))
    out = judge_signal(p, "m2", Judge(select=lambda r: SelectionAnswer((), y)), at(5))
    assert out.decision == "answered" and out.item == y
    for i in (x, y):
        now = state(p, i)
        assert now.version == before[i] + 1 and now.status == "open"
    relations = with_conn(p, lambda c: c.execute(
        "SELECT item_id, relation FROM work_item_signals WHERE canonical_id='m2'").fetchall())
    assert sorted(map(tuple, relations)) == sorted([(x, "informs"), (y, "answers")])


@pytest.mark.parametrize("status", ["open", "awaiting_approval", "done", "dismissed",
                                    "merged"])
def test_an_upgrade_never_creates_a_second_item(tmp_path, status) -> None:
    """W6: the metadata was decided while the mailbox gave no content; content arrives.  The
    item keeps the signal at a new version; a finished item is judged again and reopened —
    only it."""
    p = pipeline(tmp_path)
    people(p)
    md0, _ = email("m0", sent=False, frm=ALICE, thread="t0")
    md, ct = email("m1", sent=False, frm=ALICE)
    run(p, md0, md)                                # no content from this mailbox yet
    older = opened(p, "m0", at(0))
    mine = opened(p, "m1", at(1), confirm=())
    paths = {"open": (), "awaiting_approval": ("preparing", "awaiting_approval"),
             "done": ("done",), "dismissed": ("dismissed",), "merged": ()}
    advance(p, mine, *paths[status])
    if status == "merged":
        with_conn(p, lambda c: (c.execute("BEGIN IMMEDIATE"),
                                merge(c, older, mine, False, at(3)), c.execute("COMMIT")))
    run(p, ct)
    out = judge_signal(p, "m1", Judge(), at(4))
    expected = older if status == "merged" else mine
    assert out.status == "decided" and out.item == expected
    assert out.decision == ("reopened" if status in ("done", "dismissed") else "kept")
    assert items(p) == 2 and state(p, expected).status == "open"
    assert judge_signal(p, "m1", Judge(), at(5)).status == "not_owed"


def test_a_merge_chain_resolves_and_cycles_unequal_audiences_and_merged_proposals_are_refused(
        tmp_path) -> None:
    """W7, K5."""
    p = pipeline(tmp_path)
    people(p)
    run(p, *(content(f"m{n}", sent=False, frm=ALICE, thread=f"t{n}") for n in range(3)),
        content("m3", sent=False, frm=ALICE, cc=(BOB,), thread="t3"))
    x, y, z = (opened(p, f"m{n}", at(n), confirm=()) for n in range(3))
    w = opened(p, "m3", at(3), confirm=())
    proposal_version = state(p, z).version

    def chain(c):
        c.execute("BEGIN IMMEDIATE")
        assert merge(c, y, z, False, at(10)) == y
        assert merge(c, x, y, False, at(11)) == x
        c.execute("COMMIT")
        assert survivor(c, z) == x and answering_item(c, SOURCE, "m2") == x
        for a, b in ((z, x), (x, x), (x, w)):         # merged, the same, unequal audiences
            c.execute("BEGIN IMMEDIATE")
            with pytest.raises(MergeRefused):
                merge(c, a, b, False, at(12))
            c.execute("ROLLBACK")
        assert not usable(c, z, proposal_version) and not usable(c, z, current(c, z).version)
        assert current(c, x).version == 2 and current(c, y).version == 3   # each merge
        assert current(c, z).version == 2                                   # bumps both
    with_conn(p, chain)


def test_one_email_in_two_mailboxes_is_two_signals_and_one_item(tmp_path) -> None:
    """R1 stands: two canonical signals; judged the same matter, one item."""
    from olo.commitments import CommitmentStageConfig
    from olo.runner import run_source
    from tests.olo.test_s5_pipeline import Adapter
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m1", sent=False, frm=ALICE, to=(OWNER,)))
    other = Adapter()
    other.source = "gmail_owner"
    md = dataclasses.replace(email("m1", sent=False, frm=ALICE)[0], source="gmail_owner")
    other.queue.append(md)
    run_source(other, db_path=p.db, commitment=CommitmentStageConfig(), projection=None)
    first = opened(p, "m1", at(0))
    with_conn(p, activate, "gmail_owner")
    out = judge_signal(p, "m1", Judge(), at(1), source="gmail_owner")
    assert out.decision == "answered" and out.item == first and items(p) == 1


# ══ Isolation: M1–M8 ═════════════════════════════════════════════════════════

def scoped_fact(p, fact_id: str, statement: str, contact_id) -> None:
    def put(c):
        from olo.memory.schema import migrate
        migrate(c)
        c.execute("INSERT INTO owner_facts (id, created_at) VALUES (?, ?)", (fact_id, at(0)))
        c.execute("INSERT INTO owner_fact_versions (fact_id, version, statement, status,"
                  " scope_contact_id, author, approver, approval, source_handle, stated_at,"
                  " recorded_at) VALUES (?,1,?,'stated',?,'owner','owner','test','vault:x',?,?)",
                  (fact_id, statement, contact_id, at(0), at(0)))
        c.commit()
    with_conn(p, put)


def private_histories(tmp_path):
    """Alice's and Bob's private material: a scoped owner fact, an earlier message in the
    thread and an item each, all marked."""
    p = pipeline(tmp_path)
    people(p)
    scoped_fact(p, "fa", "MARK-ALICE-FACT", A_ID)
    scoped_fact(p, "fb", "MARK-BOB-FACT", B_ID)
    run(p, content("m1", sent=False, frm=ALICE, body="MARK-ALICE-THREAD", day=1),
        content("m2", sent=False, frm=BOB, body="MARK-BOB-THREAD", day=2))
    alice = opened(p, "m1", at(0), statement="MARK-ALICE-ITEM")
    bob = opened(p, "m2", at(1), statement="MARK-BOB-ITEM", confirm=())
    return p, alice, bob


def test_private_markers_never_meet_in_one_request_nor_reach_shared_text(tmp_path) -> None:
    """M2: Alice writes to the business and Bob.  Every request is captured; the shared pass
    echoes everything it sees into the new item's statement and reason."""
    p, _, _ = private_histories(tmp_path)
    run(p, content("m3", sent=False, frm=ALICE, cc=(BOB,), day=3, body="Joint question"))
    judge = Judge(echo=True, confirm=())
    out = judge_signal(p, "m3", judge, at(5))
    assert out.decision == "opened"
    markers_a = ("MARK-ALICE-FACT", "MARK-ALICE-THREAD", "MARK-ALICE-ITEM")
    markers_b = ("MARK-BOB-FACT", "MARK-BOB-THREAD", "MARK-BOB-ITEM")
    for kind, request in judge.requests:
        has_a = any(m in request for m in markers_a)
        has_b = any(m in request for m in markers_b)
        assert not (has_a and has_b), kind
        if kind == "shared":
            assert not (has_a or has_b)
    assert {k for k, _ in judge.requests} == {"shared", "participant"}
    new = state(p, out.item)
    assert new.audience == frozenset({A, B})
    for m in markers_a + markers_b:
        assert m not in (new.statement or "") and m not in new.reason


@pytest.mark.parametrize("author,item_of,expect", [
    ("alice", "alice", "answers"),           # M3 row 1: her own item answers her
    ("bob", "alice", "informs"),             # row 2: Alice's item informed; a new item answers
])
def test_the_alice_and_bob_examples_in_both_directions(tmp_path, author, item_of,
                                                       expect) -> None:
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE, thread="ta"))
    hers = opened(p, "m0", at(0))
    frm, cc = (ALICE, BOB) if author == "alice" else (BOB, ALICE)
    run(p, content("m1", sent=False, frm=frm, cc=(cc,), thread="tb"))
    out = judge_signal(p, "m1", Judge(), at(1))
    relation = with_conn(p, lambda c: c.execute(
        "SELECT relation FROM work_item_signals WHERE item_id=? AND canonical_id='m1'",
        (hers,)).fetchone()[0])
    assert relation == expect
    if expect == "informs":
        assert out.decision == "opened" and state(p, out.item).audience == frozenset({A, B})
    else:
        assert out.item == hers and state(p, hers).audience == frozenset({A})


def test_a_business_message_answers_only_an_item_of_its_exact_audience(tmp_path) -> None:
    """S3, M3 business row: Alice's own item is informed; the business's message to Alice and
    Bob is answered by an Alice-and-Bob item."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE, thread="ta"),
        content("m1", sent=False, frm=ALICE, cc=(BOB,), thread="tb"))
    hers, ours = opened(p, "m0", at(0)), opened(p, "m1", at(1), confirm=())
    run(p, content("m2", sent=True, to=(ALICE, BOB), thread="tc"))
    out = judge_signal(p, "m2", Judge(), at(2))
    assert out.decision == "answered" and out.item == ours
    assert state(p, hers).version == 2                     # informed


def test_sharing_only_a_thread_makes_no_candidate(tmp_path) -> None:
    """M3 last row: Carol writes in Alice's thread; Alice's item is not her candidate."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE), content("m1", sent=False, frm=CAROL))
    opened(p, "m0", at(0))
    g = with_conn(p, lambda c: gather(c, SOURCE, "m1", at(1)))
    assert not g.snapshot and not g.shared.candidates and not g.private


def test_a_private_cancellation_stops_the_shared_item_and_says_nothing_why(tmp_path) -> None:
    """M4: the shared item is handed off with the neutral reason; its text says nothing of the
    private message; the operator sees the link."""
    p, mine, ours = private_cancellation(tmp_path)
    before = state(p, ours)
    out = judge_signal(p, "m2", Judge(confirm={mine, ours}), at(5))
    assert out.item == mine and out.decision == "answered"
    stopped = state(p, ours)
    assert stopped.version == before.version + 1 and stopped.status == "handed_off"
    assert stopped.reason == STOPPED_REASON and stopped.statement == before.statement
    assert "PRIVATE-CANCEL-MARK" not in dumped(stopped)
    assert with_conn(p, lambda c: operator_links(c, ours)) == [
        {"version": stopped.version, "source": SOURCE, "signal": "m2", "related_item": mine}]
    # A finished shared item is unaffected.
    advance(p, ours, "done")
    run(p, content("m4", sent=False, frm=ALICE, thread="td"))
    done = state(p, ours)
    judge_signal(p, "m4", Judge(confirm={ours}), at(7))
    assert state(p, ours) == done


def test_bcc_recipients_restrict_context_and_appear_in_no_other_request(tmp_path) -> None:
    """M1, M2, K4: Bob (known) and Dave (unknown, in content only) are Bcc'd on the business's
    message to Alice.  The shared pass names neither and holds no party's own facts; Bob's own
    item is informed in Bob's own pass."""
    p = pipeline(tmp_path)
    people(p)
    scoped_fact(p, "fa", "MARK-ALICE-FACT", A_ID)
    run(p, content("m0", sent=False, frm=BOB, thread="tb"))
    bobs = opened(p, "m0", at(0))
    run(p, content("m1", sent=True, to=(ALICE,), bcc=(BOB, DAVE), thread="tc"))
    sig = with_conn(p, lambda c: signal_audience(c, SOURCE, "m1"))
    assert sig.members == frozenset({A}) and B in sig.hidden and len(sig.hidden) == 2
    assert len(sig.everyone) == 3                  # Dave is in the content record only
    judge = Judge(echo=True)
    out = judge_signal(p, "m1", judge, at(1))
    assert out.decision == "opened" and state(p, out.item).audience == frozenset({A})
    [shared] = judge.of("shared")
    digest = json.loads(shared)["basis"]["digest"]     # no model is sent it; its hex may spell "bcc"
    for hidden in (BOB, DAVE, "Bob Baker", B_ID, "MARK-ALICE-FACT", "bcc"):
        assert hidden not in shared.replace(digest, "")
    [bobs_pass] = judge.of("participant")
    # Bob sees the message as sent to him: Alice in To, his own Bcc entry, never Dave's.
    assert DAVE not in bobs_pass and "MARK-ALICE-FACT" not in bobs_pass and bobs in bobs_pass
    assert state(p, bobs).version == 2                     # informed, normally (K4)
    new = state(p, out.item)
    assert BOB not in (new.statement or "") and DAVE not in (new.statement or "")


def test_several_bcc_and_no_visible_recipient_can_only_be_handed_off(tmp_path) -> None:
    """K1 hidden, K3: its own item, never a candidate, never prepared."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m1", sent=True, to=(OWNER,), bcc=(ALICE, BOB), thread="tz"))
    out = judge_signal(p, "m1", Judge(), at(0))
    hidden = state(p, out.item)
    assert hidden.kind == Kind.HIDDEN and hidden.audience == frozenset()
    assert not with_conn(p, lambda c: usable(c, out.item, hidden.version))
    run(p, content("m2", sent=False, frm=ALICE, thread="tz"))
    g = with_conn(p, lambda c: gather(c, SOURCE, "m2", at(1)))
    assert not g.snapshot


def test_a_private_match_prevents_dismissal_without_reaching_the_shared_pass(tmp_path) -> None:
    """M7: Jev may not dismiss; the shared pass is told only that."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE, thread="ta", body="MARK-ALICE-ITEM"))
    hers = opened(p, "m0", at(0), statement="MARK-ALICE-ITEM")
    advance(p, hers, "done")
    run(p, content("m1", sent=True, to=(ALICE, BOB), thread="tb"))
    judge = Judge(work=False, by="jev")
    assert judge_signal(p, "m1", judge, at(1)).status == "undecided"
    [shared] = judge.of("shared")
    assert '"jev_may_dismiss": false' in shared and "MARK-ALICE-ITEM" not in shared
    assert tables(p)["processed_signals"] == 1
    out = judge_signal(p, "m1", Judge(work=False, by="triage"), at(2))
    assert out.decision == "informed"


def test_calendar_attendees_are_not_named_to_each_other(tmp_path) -> None:
    """M8: the shared request for an event with two attendees names neither to the other."""
    from tests.olo.test_calendar_commitments import ALICE as CAL_A
    from tests.olo.test_calendar_commitments import BOB as CAL_B
    from tests.olo.test_calendar_commitments import calendar, event
    with calendar(tmp_path) as cal:
        cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                      guests=((CAL_A, "accepted"), (CAL_B, "accepted"))))
        cal.run()
        conn = connect(cal.db)
        try:
            [(src, ext)] = conn.execute(
                "SELECT source, external_id FROM signals WHERE kind LIKE 'calendar.%'")
            activate(conn, src)
            judge = Judge(echo=True)
            out = discover(conn, src, ext, judge, at(0))
            assert out.decision == "opened"
            [shared] = judge.of("shared")
            assert CAL_A not in shared and CAL_B not in shared
            assert len(current(conn, out.item).audience) == 2
        finally:
            conn.close()


# ══ Selection: S1–S3 ═════════════════════════════════════════════════════════

def alice_and_bob_items(tmp_path):
    p, alice, bob = private_histories(tmp_path)
    run(p, content("m3", sent=False, frm=ALICE, cc=(BOB,), thread="tj", day=3))
    ours = opened(p, "m3", at(2), statement="The joint item", confirm=())
    run(p, content("m4", sent=False, frm=ALICE, cc=(BOB,), thread="tk", day=4))
    return p, alice, bob, ours


def test_one_selection_request_in_the_authors_view_holds_nothing_private_to_bob(
        tmp_path) -> None:
    p, alice, bob, ours = alice_and_bob_items(tmp_path)
    judge = Judge(confirm={alice, ours}, select=lambda r: SelectionAnswer((), ours))
    out = judge_signal(p, "m4", judge, at(5))
    assert out.item == ours and out.decision == "answered"
    [selection] = judge.of("select")
    assert alice in selection and ours in selection
    for m in ("MARK-BOB-FACT", "MARK-BOB-THREAD", "MARK-BOB-ITEM", bob):
        assert m not in selection
    assert state(p, alice).version == 2                    # informed


def test_equally_applicable_gives_the_same_choice_on_every_run_and_in_any_order(
        tmp_path) -> None:
    import shutil
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE, thread="ta"),
        content("m1", sent=False, frm=ALICE, thread="tb"))
    first, second = opened(p, "m0", at(0)), opened(p, "m1", at(1), confirm=())
    advance(p, first, "done")                              # unfinished comes first
    run(p, content("m2", sent=False, frm=ALICE, thread="tc"))
    choices = set()
    for n, confirm in enumerate(((first, second), (second, first)) * 2):
        copy = tmp_path / f"copy{n}.db"
        shutil.copy(p.db, copy)
        conn = connect(copy)
        try:
            out = discover(conn, SOURCE, "m2", Judge(confirm=confirm), at(5))
            choices.add(out.item)
            assert current(conn, first).version == 3       # the other is informed
        finally:
            conn.close()
    assert choices == {second}


def test_a_triage_failure_writes_nothing_and_does_not_use_the_tie_break(tmp_path) -> None:
    p, alice, _, ours = alice_and_bob_items(tmp_path)
    before = tables(p)
    out = judge_signal(p, "m4", Judge(confirm={alice, ours}, fail_select=True), at(5))
    assert out.status == "undecided" and tables(p) == before
    bad = Judge(confirm={alice, ours}, select=lambda r: SelectionAnswer((), "wi_unknown"))
    assert judge_signal(p, "m4", bad, at(6)).status == "undecided" and tables(p) == before
    merged = Judge(confirm={alice, ours}, select=lambda r: SelectionAnswer(((alice, ours),),
                                                                           ours))
    assert judge_signal(p, "m4", merged, at(7)).status == "undecided" and tables(p) == before


def test_a_business_message_matching_separate_items_informs_both_and_no_request_holds_both(
        tmp_path) -> None:
    """S3."""
    p, alice, bob = private_histories(tmp_path)
    run(p, content("m3", sent=True, to=(ALICE, BOB), thread="tz", day=3))
    judge = Judge()
    out = judge_signal(p, "m3", judge, at(5))
    assert out.decision == "opened"
    assert state(p, alice).version == 2 and state(p, bob).version == 2
    for _, request in judge.requests:
        assert not (alice in request and bob in request)


def test_selection_may_merge_equal_audience_items_first(tmp_path) -> None:
    """S1 step 2: two Alice items are one matter; they merge and the survivor answers."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE, thread="ta"),
        content("m1", sent=False, frm=ALICE, thread="tb"),
        content("m2", sent=False, frm=ALICE, thread="tc"))
    first, second = opened(p, "m0", at(0)), opened(p, "m1", at(1), confirm=())
    judge = Judge(select=lambda r: SelectionAnswer(((second, first),), second))
    out = judge_signal(p, "m2", judge, at(2))
    assert out.item == first and state(p, second).merged


# ══ Expansion: E1–E7, M5 ═════════════════════════════════════════════════════

def expanding(tmp_path, reason: str = "MARK-OLD-REASON"):
    """Alice's item, opened by her private message m0, answers her message m1 decided on its
    metadata (Alice alone); m1's content then shows Bob in Cc, which the metadata lacked."""
    p = pipeline(tmp_path)
    people(p)
    md0, _ = email("m0", sent=False, frm=ALICE, thread="t0")
    md, ct = email("m1", sent=False, frm=ALICE, cc=(BOB,), metadata_cc=())
    run(p, md0, md)                                # no content from this mailbox yet
    mine = opened(p, "m0", at(0), statement="MARK-OLD-STATEMENT")
    assert judge_signal(p, "m1", Judge(), at(1)).item == mine
    assert state(p, mine).audience == frozenset({A})
    advance(p, mine, "handed_off", now=at(2), reason=reason)
    run(p, ct)
    return p, mine


def test_expansion_fails_closed_and_old_text_reaches_no_later_request(tmp_path) -> None:
    """E1–E4, E6, E7, M5: Bob is found on the message the item answers."""
    p, mine = expanding(tmp_path)
    old = state(p, mine).version
    judge = Judge(echo=True)
    out = judge_signal(p, "m1", judge, at(4))
    assert out.decision == "kept" and out.item == mine and judge.requests == []
    now = state(p, mine)
    assert now.audience == frozenset({A, B}) and now.statement is None
    assert not with_conn(p, lambda c: usable(c, mine, now.version))
    assert not with_conn(p, lambda c: usable(c, mine, old))        # E5: an older turn
    writer = Writer()
    assert with_conn(p, lambda c: restate(c, mine, writer, at(5)))
    [request] = writer.requests
    for m in ("MARK-OLD-STATEMENT", "MARK-OLD-REASON", "withheld"):
        assert m not in request
    assert "sig:gmail_biz:m1" in request and BOB in request   # the message both now see
    assert "sig:gmail_biz:m0" not in request                     # Alice's alone: withheld
    seen = with_conn(p, lambda c: readable_versions(c, mine, frozenset({B})))
    assert seen and all(B in v.audience for v in seen)
    assert all("MARK-OLD" not in (v.statement or "") + v.reason for v in seen)
    assert with_conn(p, lambda c: readable(c, mine, 1, frozenset({A})))
    assert not with_conn(p, lambda c: readable(c, mine, 1, frozenset({A, B})))


def test_a_failure_before_restatement_leaves_the_item_blocked(tmp_path) -> None:
    """E3: blocked, unprepared, not shown as a candidate; a signal needing it waits."""
    p, mine = expanding(tmp_path)
    judge_signal(p, "m1", Judge(), at(4))
    assert not with_conn(p, lambda c: restate(c, mine, Writer(fail=True), at(5)))
    blocked_now = state(p, mine)
    assert blocked_now.statement is None
    assert not with_conn(p, lambda c: transition(c, mine, blocked_now.version, "preparing",
                                                 "", at(6)))
    run(p, content("m2", sent=False, frm=ALICE, cc=(BOB,), thread="tq"))
    out = judge_signal(p, "m2", Judge(), at(7))
    assert out.status == "waiting" and items(p) == 1
    assert with_conn(p, lambda c: restate(c, mine, Writer(), at(8)))
    assert judge_signal(p, "m2", Judge(), at(9)).status == "decided"


def test_settling_an_address_keeps_earlier_versions_readable(tmp_path) -> None:
    """M5, E1: Dave was an unknown Cc; once settled he is the same party, not an addition."""
    p = pipeline(tmp_path)
    people(p)
    # The business in Bcc only: no contact is created for Dave, a co-recipient (§6).
    run(p, content("m1", sent=False, frm=ALICE, to=(DAVE,), bcc=(OWNER,)))
    mine = opened(p, "m1", at(0), statement="With Dave")
    assert state(p, mine).audience == frozenset({A, address_member(DAVE)})
    crm(p.db, "crm1", AT, (D_ID, "Dave Dunn", (DAVE,)))
    run(p)
    out = judge_signal(p, "m1", Judge(), at(1))
    assert out.item == mine
    now = state(p, mine)
    assert now.statement == "With Dave" and now.version > 1
    assert with_conn(p, lambda c: readable(c, mine, 1, frozenset({D})))
    assert with_conn(p, lambda c: usable(c, mine, now.version))


# ══ Audience kinds: K1–K5 ════════════════════════════════════════════════════

def test_notices_from_one_automated_sender_need_a_positive_link(tmp_path) -> None:
    """K2: two notices in different threads are not candidates; in one thread they are, but
    sameness is still judged."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("n1", sent=False, frm=NOISY, thread="x1"),
        content("n2", sent=False, frm=NOISY, thread="x2"),
        content("n3", sent=False, frm=NOISY, thread="x1"))
    assert with_conn(p, lambda c: signal_audience(c, SOURCE, "n1")).kind == Kind.NONE
    first = opened(p, "n1", at(0))
    assert not with_conn(p, lambda c: gather(c, SOURCE, "n2", at(1))).snapshot
    g = with_conn(p, lambda c: gather(c, SOURCE, "n3", at(1)))
    assert {i for i, _ in g.snapshot} == {first}
    assert judge_signal(p, "n3", Judge(confirm=()), at(2)).decision == "opened"
    assert items(p) == 2


KINDS = {
    "none": SignalAudience(Kind.NONE, frozenset(), frozenset(), BUSINESS),
    "undetermined": SignalAudience(Kind.UNDETERMINED, frozenset(), frozenset({A}), A),
    "hidden": SignalAudience(Kind.HIDDEN, frozenset(), frozenset({A, B}), BUSINESS),
}


@pytest.mark.parametrize("sig_kind", KINDS)
@pytest.mark.parametrize("item_kind", ["none", "undetermined", "hidden"])
@pytest.mark.parametrize("link", [False, True])
def test_every_pairing_of_kinds_is_refused_except_linked_nones(sig_kind, item_kind,
                                                                link) -> None:
    """K1, K3, K5: for attachment and for merging."""
    sig = KINDS[sig_kind]
    ok = sig_kind == item_kind == "none" and link
    assert (reach(sig, Kind(item_kind), frozenset(), link) is not None) == ok
    assert equal_audiences(Kind(sig_kind), frozenset(), Kind(item_kind), frozenset(),
                           link) == ok


@pytest.mark.parametrize("row", [
    # (signal members, hidden, author, item audience, expected)
    ({A, B}, set(), A, {A}, Reach.ANSWER),          # everyone on it, author in the audience
    ({A, B}, set(), B, {A}, Reach.INFORM),          # everyone on it, author outside it
    ({A}, set(), A, {A, B}, Reach.STOP),            # someone in the audience not on it
    ({A}, {B}, BUSINESS, {A, B}, Reach.STOP),       # on it only as Bcc beside others
    ({A}, {B}, BUSINESS, {B}, Reach.INFORM),        # a one-person item, its member in Bcc
    ({C}, set(), C, {A}, None),                     # no participant in common
    ({A, B}, set(), BUSINESS, {A}, Reach.INFORM),   # S3: business, not the exact audience
    ({A, B}, set(), BUSINESS, {A, B}, Reach.ANSWER),
])
def test_every_row_of_the_reach_table(row) -> None:
    members, hidden, author, audience, expected = row
    sig = SignalAudience(Kind.PARTIES, frozenset(members), frozenset(hidden), author)
    assert reach(sig, Kind.PARTIES, frozenset(audience), False) == expected


def test_two_ambiguous_messages_stay_separate_then_match_once_settled(tmp_path) -> None:
    """K3, T1: undetermined items accept nothing; once settled, the first takes its kind at a
    new version, blocked until restated; the second, settling beside it, is matched in the
    decision that identifies it and merges with it — no third message (Fable's T1, replacing
    the third message this test needed before)."""
    p = pipeline(tmp_path)
    people(p)
    dispute(p, ALICE, B_ID)
    run(p, content("m1", sent=False, frm=ALICE, thread="tu"),
        content("m2", sent=False, frm=ALICE, thread="tu"))
    one, two = opened(p, "m1", at(0)), opened(p, "m2", at(1))
    assert state(p, one).kind == state(p, two).kind == Kind.UNDETERMINED
    for m in ("m1", "m2"):
        decide(p.db, SOURCE, f"c:{m}", A_ID)
    run(p)
    assert judge_signal(p, "m1", Judge(), at(2)).item == one
    now = state(p, one)
    assert now.kind == Kind.PARTIES and now.audience == frozenset({A})
    assert now.statement is None
    assert judge_signal(p, "m2", Judge(), at(3)).status == "waiting"   # one is blocked
    assert with_conn(p, lambda c: restate(c, one, Writer(), at(5)))
    out = judge_signal(p, "m2", Judge(), at(6))
    assert out.item == one and state(p, two).merged


def test_a_bcc_to_bob_and_carol_informs_each_ones_item_without_naming_the_other(
        tmp_path) -> None:
    """K4."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=BOB, thread="tb"),
        content("m1", sent=False, frm=CAROL, thread="tc"))
    bobs, carols = opened(p, "m0", at(0)), opened(p, "m1", at(1), confirm=())
    run(p, content("m2", sent=True, to=(OWNER,), bcc=(BOB, CAROL), thread="tx"))
    judge = Judge()
    out = judge_signal(p, "m2", judge, at(2))
    assert out.decision == "opened" and state(p, out.item).kind == Kind.HIDDEN
    passes = judge.of("participant")
    assert len(passes) == 2
    for request in passes:
        assert (BOB in request) != (CAROL in request)
        assert (bobs in request) != (carols in request)
    for request in judge.of("shared"):
        assert BOB not in request and CAROL not in request
    assert state(p, bobs).version == 2 and state(p, carols).version == 2
