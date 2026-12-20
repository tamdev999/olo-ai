"""Remediation of both Neon reviews of 57da28c2b0: each reported defect, reproduced first.

* **B1 (A16, W5).**  An answer is used again only for the identical basis: everything its request
  showed, earlier thread messages as each now reads and the owner's facts included.  A judgement
  whose shown context changed while a model answered is written nowhere.
* **M1 / NB3 (A6, C20).**  A commitment withheld across its due time because something asserted of
  its counterparty was no longer supported is late, with or without a replay.
* **N1.**  An approval or a source declaration names a valid instant.
* **Purge provenance.**  Only a purge the owner recorded ends a content wait for good; a copy lost
  any other way is asked for again, and purged content never is.
* **NB1, NB2, NB4.**  Escalation lists the waits that ended, not their neighbours; a sole Bcc
  recipient's unsettled promisee is that recipient's gap; a pass that was asked about no candidate
  leaves no triage record in the shared evidence.

Real Jev and generative clients call loopback endpoints that record each request as sent.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from olo.memory.business_commitments import due_commitments
from olo.memory.vault import state_fact
from olo.waits import approve_policy, declare_lost, declare_restored, gaps_of, tend
from olo.waits.health import escalated
from olo.waits.missing import content_missing
from olo.waits.policy import PolicyRefused
from olo.waits.records import LossRefused, waits
from olo.waits.retrieval import Found
from tests.olo.activation import A19, activate, owner, use_policy
from tests.olo.loopback_models import GENERATIVE_MODEL, JevScript, Reply, TriageScript, kind
from tests.olo.loopback_models import payload
from tests.olo.promise_doubles import Business, Says, disagreeing
from tests.olo.test_x2_canonical import A_ID
from tests.olo.test_x2_discovery import at, content, email, opened
from tests.olo.test_x2_gap_isolation import fails_once, says
from tests.olo.test_x2_model_discovery import CALIBRATED, decide_with, evidence, models, put
from tests.olo.test_x2_participants import ALICE, BOB, DAVE, OWNER, SOURCE
from tests.olo.test_x2_promise_support import unresolved_dave
from tests.olo.test_x2_waits import ALICES, DAY, GONE, Mailbox, exhausted, move, wait

pytestmark = pytest.mark.not_integration

LIST, QUOTE = "Send the price list.", "Send the quote."
URGENT = "URGENT: cancel the whole order immediately."
FACT = "Deal messages are always urgent work."
MALFORMED = Reply(200, {"model": GENERATIVE_MODEL, "choices": [{"message": {
    "content": "{}"}, "finish_reason": "stop"}]})


@pytest.fixture
def b(tmp_path):
    business = Business(tmp_path)
    business.ask(use_policy)
    business.receive(content("own0", sent=True, to=(OWNER,), thread="own"))
    yield business                                  # the mailbox provides content (R3)
    business.recomputed()


def fact(b: Business, fact_id: str, statement: str, scope=None) -> None:
    b.ask(lambda c: state_fact(c, fact_id, statement, author="owner", approver=owner(c),
                               approval="owner entered it", source_handle="owner:entry-1",
                               stated_at=at(0), recorded_at=at(0), scope_contact_id=scope))


def jev_reads(seen) -> Reply:
    """Work, beyond any threshold, exactly when the request shows the urgent message."""
    return JevScript({"work": 0.99 if "URGENT" in seen.raw else 0.01})(seen)


def thread_with_unread_parent(b: Business):
    """Alice's m0 is known by its metadata alone; her reply m1, in the same thread, is read in
    full.  Returns m0's content."""
    md, ct = email("m0", sent=False, frm=ALICE, day=1, thread="tx", body=URGENT)
    b.receive(md)
    b.receive(content("m1", sent=False, frm=ALICE, day=2, thread="tx", body="Thanks."))
    return ct


# ══ B1: the basis of a kept answer is everything its request showed ══════════

def test_b1_an_earlier_message_read_in_full_is_asked_about_again(b, tmp_path, monkeypatch) -> None:
    """Neon (S) 1: Jev's answer on the thread as metadata never stands for the thread read in
    full, so the message is not dismissed on what Jev never saw."""
    put(b.p, CALIBRATED)
    ct = thread_with_unread_parent(b)
    fails_once(monkeypatch)
    with models(tmp_path, jev_reads) as m:
        with pytest.raises(RuntimeError):
            decide_with(b.p, "m1", m, at(1))
        assert len(m.jev.seen) == 1 and "URGENT" not in m.jev.seen[0].raw
        b.receive(ct)
        out = decide_with(b.p, "m1", m, at(2))
        assert len(m.jev.seen) == 2 and "URGENT" in m.jev.seen[1].raw
    assert out.decision == "opened" and evidence(b.p, "m1")[0] == "jev"


@pytest.mark.parametrize("scoped", [False, True])
def test_b1_an_owner_fact_stated_since_is_asked_about_again(b, tmp_path, monkeypatch,
                                                            scoped) -> None:
    """A business-wide fact, and one scoped to the single party (shown in the shared context)."""
    b.receive(content("m3", sent=False, frm=ALICE, day=3))
    fails_once(monkeypatch)
    with models(tmp_path, None, says(shared={"work": "no_work", "statement": "",
                                             "reason": "Nothing is asked."})) as m:
        with pytest.raises(RuntimeError):
            decide_with(b.p, "m3", m, at(1))
        fact(b, "deals", FACT, A_ID if scoped else None)
        decide_with(b.p, "m3", m, at(2))
        first, second = m.triage_requests("shared")
    assert FACT not in json.dumps(first) and FACT in json.dumps(second)


def test_b1_a_participant_pass_is_asked_again_once_their_facts_change(b, tmp_path,
                                                                     monkeypatch) -> None:
    """Neon (S) 2b: Alice's own pass (she has a gap) shows her facts; a fact stated for her since
    voids its kept answer."""
    exhausted(b)
    b.receive(content("m3", sent=False, frm=BOB, cc=(ALICE,), day=3))
    fails_once(monkeypatch)
    with models(tmp_path, None, says(participant={"work": "no_work", "reason": "No."})) as m:
        with pytest.raises(RuntimeError):
            decide_with(b.p, "m3", m, at(1))
        fact(b, "alice-deals", FACT, A_ID)
        decide_with(b.p, "m3", m, at(2))
        hers = [p for p in m.triage_requests() if "gaps" in p]
    assert len(hers) == 2 and FACT not in json.dumps(hers[0]) and FACT in json.dumps(hers[1])


def test_w5_an_earlier_message_read_in_full_while_judging_voids_the_judgement(b, tmp_path) -> None:
    """The parent's wait was recorded, so its gap stays (arrived, not yet decided) when its content
    comes in during the call: only what the requests showed tells that they are stale."""
    ct = thread_with_unread_parent(b)
    b.ask(lambda c: tend(c, at(0)))
    left = [True]

    def during(k, p):
        if left:
            left.pop()
            b.receive(ct)
    with models(tmp_path, None, TriageScript(during)) as m:
        assert decide_with(b.p, "m1", m, at(1)).status == "stale"
        assert decide_with(b.p, "m1", m, at(2)).status == "decided"
        first, *_, last = m.triage_requests("shared")
    assert "URGENT" not in json.dumps(first) and "URGENT" in json.dumps(last)


def test_w5_an_owner_fact_stated_while_judging_voids_the_judgement(b, tmp_path) -> None:
    b.receive(content("m3", sent=False, frm=ALICE, day=3))
    left = [True]

    def during(k, p):
        if left:
            left.pop()
            fact(b, "deals", FACT)
    with models(tmp_path, None, TriageScript(during)) as m:
        assert decide_with(b.p, "m3", m, at(1)).status == "stale"
        assert decide_with(b.p, "m3", m, at(2)).status == "decided"
        first, second = m.triage_requests("shared")
    assert FACT not in json.dumps(first) and FACT in json.dumps(second)


def test_a16_the_selection_request_is_the_one_its_basis_names(b, tmp_path) -> None:
    """Selection is shown the context gathered with the passes, not one read later."""
    for msg, d in (("a1", 1), ("a2", 2)):
        b.receive(content(msg, sent=False, frm=ALICE, day=d, thread=f"t{msg}"))
        opened(b.p, msg, at(d), statement=f"Alice's order {msg}", confirm=())
    b.receive(content("m3", sent=False, frm=ALICE, day=3))

    def during(k, p):
        if k == "shared":
            fact(b, "deals", FACT)                 # after the passes were gathered
    with models(tmp_path, None, TriageScript(during)) as m:
        assert decide_with(b.p, "m3", m, at(4)).status == "stale"
        [select] = [p for p in m.triage_requests() if kind(p) == "select"]
    assert FACT not in json.dumps(select)


# ══ M1 / NB3: withheld across its due time by C20 ════════════════════════════

def clock(day: int, hour: int):
    return lambda: datetime(2024, 3, day, hour, tzinfo=UTC)


def at_day(b: Business, day: int, hour: int = 12) -> None:
    moment = clock(day, hour)().isoformat()
    b.now = lambda: moment


def store_at(b: Business, signal, day: int, hour: int) -> None:
    b.p.run(signal, projection=False, clock=clock(day, hour))


@pytest.fixture
def c20(tmp_path):
    business = Business(tmp_path)
    business.ask(lambda c: activate(c, SOURCE, at="2024-03-05T00:00:00+00:00"))
    at_day(business, 7)
    yield business


@pytest.mark.parametrize("disagreed_on, late", [(7, True), (9, False)])
def test_m1_withheld_by_an_invalidation_with_no_replay(c20, disagreed_on, late) -> None:
    """Neon (S) 6, second case: e1 is due on the 8th; e2, later, is found to be Alice's before
    or after that, and is taken back on the 10th."""
    b = c20
    b.sends("e1", (ALICE,), 6, says=[Says(LIST, due="2024-03-08")])
    b.sends("e2", (ALICE,), 7, says=[Says(QUOTE)])
    b.settle()
    store_at(b, disagreeing("e2", (ALICE,), 7), disagreed_on, 18)
    at_day(b, 10)
    b.decide("e2")
    b.settle()
    assert b.sql("SELECT COUNT(*) FROM commitment_replays") == [(0,)]
    [found] = [d for d in b.ask(due_commitments, "2024-04-01T00:00:00+00:00")
               if d.due_at.startswith("2024-03-08")]
    assert found.late is late


def test_m1_withheld_while_the_replay_it_caused_was_not_yet_owed(c20) -> None:
    """Neon (S) 6, first case: the replay is owed only once the invalidation is written, after
    the due time; the counterparty was withheld from the moment the record arrived."""
    b = c20
    b.sends("m1", (ALICE,), 6, says=[Says(QUOTE)])
    b.sends("m2", (ALICE,), 7, says=[Says(LIST, due="2024-03-08")])
    b.settle()
    store_at(b, disagreeing("m1", (ALICE,), 6), 7, 18)
    at_day(b, 10)
    b.decide("m1")
    b.settle()
    [(owed,)] = b.sql("SELECT MIN(owed_at) FROM commitment_replays")
    assert owed is not None and owed > "2024-03-09"
    [found] = [d for d in b.ask(due_commitments, "2024-04-01T00:00:00+00:00")
               if d.due_at.startswith("2024-03-08")]
    assert found.late


# ══ N1: approvals name a valid instant ═══════════════════════════════════════

@pytest.mark.parametrize("now", ["NOT-A-DATE", "2024-01-01T00:00:00", ""])
def test_n1_a_policy_or_a_declaration_with_no_valid_instant_is_refused(b, now) -> None:
    before = b.sql("SELECT (SELECT COUNT(*) FROM wait_policies), (SELECT COUNT(*) FROM"
                   " source_losses)")
    with pytest.raises(PolicyRefused):
        b.ask(lambda c: approve_policy(c, A19, approved_by=owner(c), approval="ok", now=now))
    with pytest.raises(LossRefused):
        b.ask(lambda c: declare_lost(c, SOURCE, approved_by=owner(c), approval="ok", now=now))
    b.ask(lambda c: declare_lost(c, SOURCE, approved_by=owner(c), approval="ok",
                                 now="2024-01-02T00:00:00+00:00"))
    with pytest.raises(LossRefused):
        b.ask(lambda c: declare_restored(c, SOURCE, approved_by=owner(c), approval="ok",
                                         now=now))
    after = b.sql("SELECT (SELECT COUNT(*) FROM wait_policies), (SELECT COUNT(*) FROM"
                  " source_losses)")
    assert after == [(before[0][0], before[0][1] + 1)]


# ══ Purge provenance ═════════════════════════════════════════════════════════

def drop_blobs(b: Business, msg: str) -> None:
    """The stored copy's row is gone, with no purge recorded: lost, not purged."""
    from tests.olo.test_x2_canonical import _blob_rows

    def go(c) -> None:
        for sha in _blob_rows(c, msg):
            c.execute("DELETE FROM content_blobs WHERE sha256=?", (sha,))
        c.commit()
    b.ask(go)


def test_a_copy_lost_without_a_recorded_purge_is_asked_for_again(b) -> None:
    ct = content("m1", sent=True, to=(ALICE,), day=2, body="A message.")
    b.sends("m1", (ALICE,), 2, says=[Says(LIST)])
    b.settle()
    drop_blobs(b, "m1")
    box = Mailbox(Found((ct,)))
    move(b, 0, box)
    assert "m1" in box.asked and wait(b, "m1").state in ("arrived", "settled")
    assert not b.ask(content_missing, SOURCE, "m1")


def test_a_copy_lost_after_the_last_purge_is_not_taken_for_it(b) -> None:
    from olo.store import purge_content
    b.ask(lambda c: purge_content(SOURCE, c, clock=clock(1, 0)))   # before m1 was stored
    b.sends("m1", (ALICE,), 2, says=[Says(LIST)])
    drop_blobs(b, "m1")
    box = Mailbox(GONE)
    move(b, 0, box)
    assert "m1" in box.asked and wait(b, "m1").ended_by == ""


def test_content_purged_through_the_owners_command_is_never_fetched_back(b, monkeypatch) -> None:
    import argparse

    from olo.hermes_plugin import cli
    b.sends("m1", (ALICE,), 2, says=[Says(LIST)])
    monkeypatch.setattr("olo.paths.db_path", lambda: b.p.db)
    cli._cmd_purge_content(argparse.Namespace(source=SOURCE, confirm=True))
    box = Mailbox(GONE)
    for n in range(3):
        move(b, n * DAY, box)
    assert box.asked == [] and wait(b, "m1").ended_by == "purged by the owner"


# ══ NB1: escalation lists the waits that ended ═══════════════════════════════

def test_nb1_a_purged_copy_beside_an_unresolved_promisee_is_not_escalated(b) -> None:
    from olo.store import purge_content
    unresolved_dave(b)
    b.sends("m1", (ALICE, DAVE), 2, says=[Says(LIST)])
    b.settle()
    b.ask(lambda c: purge_content(SOURCE, c))
    move(b, 0)
    move(b, 6 * DAY)
    states = {w.missing: (w.state, w.ended_by) for w in b.ask(waits, SOURCE, "m1")}
    assert states["content"] == ("unresolved", "purged by the owner")
    assert states["promisee"][0] == "unresolved"
    assert [g.missing.what for g in b.ask(escalated)] == ["promisee"]


# ══ NB2: a sole Bcc recipient's unsettled promisee ═══════════════════════════

def test_nb2_a_sole_bcc_recipients_unsettled_promisee_is_their_gap(b) -> None:
    unresolved_dave(b)
    b.sends("m1", (), 2, bcc=(DAVE,), says=[Says(LIST, (DAVE,))])
    b.settle()
    move(b, 0)
    assert wait(b, "m1", "promisee").state == "waiting"
    [gap] = b.ask(gaps_of, f"address:{DAVE}")
    assert gap.missing.what == "promisee"


# ══ NB4: the shared record of a pass told of a gap ═══════════════════════════

def test_nb4_a_pass_whose_candidates_jev_settled_leaves_no_triage_in_the_shared_record(
        b, tmp_path) -> None:
    b.receive(content("a1", sent=False, frm=ALICE, day=1, thread="ta"))
    opened(b.p, "a1", at(1), statement="Alice's own order")
    exhausted(b)
    put(b.p, CALIBRATED)
    b.receive(content("m3", sent=False, frm=BOB, cc=(ALICE,), day=3))
    with models(tmp_path, JevScript({"same:*": 0.01, "work": 0.5}),
                says(participant={"work": "no_work", "reason": "No."})) as m:
        decide_with(b.p, "m3", m, at(2))
        assert [kind(payload(s)) for s in m.triage.seen].count("participant") == 1
    told = evidence(b.p, "m3")[2]["participants"][ALICES]
    assert told["triage"] is None
    assert {c["by"] for c in told["conclusions"]} == {"jev"}
