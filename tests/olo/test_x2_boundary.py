"""The activation boundary and the clock's eligibility (Fable's A1–A6; verification cases 68–79,
84 and 85).

Synthetic messages go through the worker, discovery and the commitment writer (typed doubles that
record every request).  Days are of March 2024; the boundary is the fifth unless a test says
otherwise.  Shown here is which commitments the clock may fire for, and under which identity; that
it fires for them is shown by ``tests/olo/test_x2_clock.py``.
"""
from __future__ import annotations

import dataclasses
import json
import re
import sqlite3

import pytest

from olo.boundary import (
    NOT_ASKED,
    PRECEDES,
    ActivationRefused,
    approve,
    historical,
    history,
)
from olo.discovery import discover
from olo.discovery.candidates import gather
from olo.memory.business_commitments import due_commitments, record_commitment
from olo.memory.documents import counterparty_documents
from olo.memory.timeline import timeline
from olo.memory.vault import retire_owner
from olo.promises.requests import CHANGES, FULFILLED
from tests.olo.activation import AT, OWNER_ID, activate
from tests.olo.loopback_models import JevScript
from tests.olo.promise_doubles import Business, Decider, NoWriter, Says
from tests.olo.test_x2_canonical import A_ID, B_ID, raw
from tests.olo.test_x2_discovery import Judge, at, content, email, item, items, state
from tests.olo.test_x2_model_discovery import CALIBRATED, decide_with, evidence, models, put
from tests.olo.test_x2_participants import ALICE, BOB, OWNER, SOURCE
from tests.olo.test_x2_promise_authority import disagreeing

pytestmark = pytest.mark.not_integration

BOUNDARY = "2024-03-05T00:00:00+00:00"
LATER = "2024-04-01T00:00:00+00:00"
LIST, QUOTE, PLAN = "Send the price list.", "Send the quote.", "Send the plan."
OLD, NEW = "2024-03-04", "2024-03-22"                 # due before, and after, the boundary


class NoJudge:
    """A judge that must not be asked anything."""

    def __getattr__(self, name: str):
        raise AssertionError(f"a model was asked: {name}")


@pytest.fixture
def b(tmp_path):
    business = Business(tmp_path)
    business.ask(lambda c: activate(c, SOURCE, at=BOUNDARY))
    yield business
    business.recomputed()


def not_asked(b: Business, *msgs: str) -> None:
    """Discovery records each historical message without a judge (A3)."""
    for msg in msgs:
        out = b.ask(lambda c, m=msg: discover(c, SOURCE, m, NoJudge(), b.now()))
        assert (out.status, out.decision, out.item) == ("decided", NOT_ASKED, None), (msg, out)


def promised(b: Business, msg: str, day: int, says, to=(ALICE,), **kw) -> None:
    b.sends(msg, to, day, says=says, decide=False, **kw)


def due(b: Business, now: str = LATER) -> list:
    return b.ask(due_commitments, now)


def counts(b: Business, *tables: str) -> list[int]:
    return [b.sql(f"SELECT COUNT(*) FROM {t}")[0][0] for t in tables]


# ══ 68–73: what history is asked, and what it still does ═════════════════════

def test_68_activation_over_a_mailbox_with_history_opens_nothing(b) -> None:
    """Every historical signal carries the "not asked" record: no work item, no model call, no
    probability, and no dismissal."""
    b.receive(content("h1", sent=False, frm=ALICE, day=1),
              content("h2", sent=True, to=(ALICE, BOB), day=2),
              content("h3", sent=False, frm=BOB, cc=(ALICE,), day=4))
    not_asked(b, "h1", "h2", "h3")
    assert items(b.p) == 0
    assert b.sql("SELECT DISTINCT decision, reason FROM processed_signals") == [
        (NOT_ASKED, PRECEDES)]
    for decider, thresholds, said in b.sql(
            "SELECT decider, thresholds, evidence FROM decision_evidence"):
        assert (decider, thresholds) == ("rule", "")
        assert json.loads(said) == {"participants": {}, "selections": [], "shared": None}
    assert counts(b, "model_usage", "model_answers", "participant_evidence") == [0, 0, 0]
    for msg in ("h1", "h2", "h3"):                              # decided once: nothing is owed
        assert b.ask(lambda c, m=msg: discover(c, SOURCE, m, NoJudge(), b.now())).status \
            == "not_owed"


def _record(tmp_path, boundary: str) -> dict:
    """One history of Alice's and Bob's, read back every way a reader has."""
    tmp_path.mkdir()
    b = Business(tmp_path)
    if boundary != "":
        b.ask(lambda c: activate(c, SOURCE, at=boundary))
    b.receive(content("h1", sent=False, frm=ALICE, day=1))
    b.sends("h2", (ALICE, BOB), 2, says=[Says(LIST, due=NEW), Says(QUOTE, (BOB,))], decide=False)
    b.sends("h3", (ALICE,), 3, says=[Says(PLAN)], does=lambda c: FULFILLED, decide=False)
    b.receive(content("h4", sent=False, frm=BOB, day=4))
    for msg in ("h1", "h2", "h3", "h4"):
        b.decide(msg, judge=Decider())
    b.settle()
    b.p.run()
    b.p.run()

    def read(c) -> dict:
        return {who: [[dataclasses.astuple(e) for e in timeline(c, who)],
                      [d for d in counterparty_documents(c, "s") if f"ent:{who}" in d["tags"]]]
                for who in (A_ID, B_ID)}
    found = {"states": [b.states(A_ID), b.states(B_ID)], "read": b.ask(read),
             "bank": list(b.p.hindsight.docs(b.p.bank).values())}
    b.recomputed()
    # Commitment ids are random, and order what is listed by them: name each by what it is.
    named = {cid: f"{who}/{versions[0][0]}" for who in (A_ID, B_ID)
             for cid, versions in b.history(who).items()}
    said = json.loads(re.sub(r"bc_[0-9a-f]{20}", lambda m: named[m[0]],
                             json.dumps(found, default=str)))
    for listed in (said["bank"], *(rows for both in said["read"].values() for rows in both)):
        listed.sort(key=lambda row: json.dumps(row, sort_keys=True))
    return said


def test_69_history_is_remembered_exactly_as_without_a_boundary(tmp_path) -> None:
    """Commitments, timelines and the projected memory are the same whether all of it precedes
    the boundary or none of it does."""
    after, before = _record(tmp_path / "a", BOUNDARY), _record(tmp_path / "b", "")
    assert after["states"] == [[[PLAN, "open"], [LIST, "fulfilled"]],
                               [[LIST, "open"], [QUOTE, "open"]]]
    assert len(after["bank"]) >= 8 and after == before


def test_70_a_reply_on_a_historical_thread_opens_one_item_with_its_history(b) -> None:
    b.receive(content("h1", sent=False, frm=ALICE, day=1, body="OLD-QUESTION-MARK"))
    not_asked(b, "h1")
    b.receive(content("m6", sent=False, frm=ALICE, day=6, body="Any news?"))
    judge = Judge()
    out = b.ask(lambda c: discover(c, SOURCE, "m6", judge, b.now()))
    assert out.decision == "opened" and items(b.p) == 1
    [shared] = judge.of("shared")
    assert "OLD-QUESTION-MARK" in shared
    assert item(b.p, "h1") is None                             # A5: it belongs to no item itself


def test_71_a_backfilled_message_opens_nothing_and_is_written_and_replayed(b) -> None:
    """Arriving after activation makes it no less historical (A2); C19 replays what it changes."""
    b.sends("m6", (ALICE,), 6, does=FULFILLED)                 # nothing recorded to keep yet
    b.settle()
    assert b.states(A_ID) == []
    promised(b, "h1", 1, [Says(LIST)])
    not_asked(b, "h1")
    assert b.settle() == [("h1", "written"), ("m6", "written")]
    assert b.states(A_ID) == [(LIST, "fulfilled")] and items(b.p) == 0


def test_a_message_at_the_very_instant_of_the_boundary_is_work(b) -> None:
    """A2: historical is strictly before."""
    b.receive(content("m6", sent=False, frm=ALICE, day=6))
    for at_, before in (("2024-03-06T09:00:00+00:00", False),
                        ("2024-03-06T09:00:00.001+00:00", True)):
        b.ask(lambda c, a=at_: activate(c, SOURCE, at=a))
        assert b.ask(historical, SOURCE, "m6") is before


def untimed(msg: str, **kw):
    """The message as Gmail would return it with no date of its own."""
    from olo.adapters.gmail_full import build_email_content_signal
    r = raw(msg, **kw)
    del r["internalDate"]
    return build_email_content_signal(SOURCE, r, "1")


def test_72_a_message_whose_time_is_not_stated_is_asked(b) -> None:
    """I3: what cannot be placed before the boundary is not assumed to be."""
    b.receive(untimed("m1", sent=False, frm=ALICE))
    assert not b.ask(historical, SOURCE, "m1")
    out = b.ask(lambda c: discover(c, SOURCE, "m1", Judge(), b.now()))
    assert out.decision == "opened"


def test_72_a_calendar_revision_without_its_update_time_is_not_historical(b) -> None:
    from datetime import UTC, datetime

    from olo.adapters.gcal import _event_to_signal
    event = {"id": "e1", "status": "confirmed", "start": {"date": "2024-03-01"},
             "end": {"date": "2024-03-02"}, "organizer": {"email": OWNER}}
    read_at = datetime(2024, 3, 1, tzinfo=UTC)
    timed = {**event, "id": "e2", "updated": "2024-03-01T00:00:00Z"}
    signals = [_event_to_signal(e, SOURCE, read_at, "primary") for e in (event, timed)]
    b.receive(*signals)
    assert [b.ask(historical, SOURCE, s.external_id) for s in signals] == [False, True]


def test_73_a_content_upgrade_of_history_reruns_the_writer_alone(b) -> None:
    """A3: the trigger is owed, the work question is still not asked, and the writer runs."""
    md, ct = email("h1", sent=True, to=(ALICE,), day=1)
    b.receive(md)                                  # this mailbox has provided no content yet
    not_asked(b, "h1")
    assert b.write("h1", NoWriter()).status == "not_owed"                  # C6: content only
    b.writer.says["h1"] = (Says(LIST),)
    b.receive(ct)
    not_asked(b, "h1")
    assert b.write("h1").status == "written" and b.states(A_ID) == [(LIST, "open")]
    assert b.sql("SELECT seq, decision, representation FROM processed_signals WHERE"
                 " canonical_id='h1' ORDER BY seq") == [
        (1, NOT_ASKED, "metadata"), (2, NOT_ASKED, "content")]
    assert items(b.p) == 0


# ══ 74–79: what the clock may fire for (its firing: test_x2_clock.py) ═════════

def test_74_history_due_after_the_boundary_is_due_once(b) -> None:
    """One eligible due signal, under one identity (W8), from its due time on."""
    promised(b, "h1", 1, [Says(LIST, due=NEW)])
    not_asked(b, "h1")
    b.settle()
    assert due(b, "2024-03-22T12:00:00+00:00") == []
    [found] = due(b)
    assert (found.contact_id, found.due_at, found.late) == (
        A_ID, "2024-03-22T23:59:59+00:00", False)
    assert due(b) == due(b, "2025-01-01T00:00:00+00:00") == [found]


def overdue(b: Business) -> None:
    promised(b, "h1", 1, [Says(LIST, due=OLD)])
    not_asked(b, "h1")
    b.settle()


def test_75_history_due_before_the_boundary_never_fires_and_is_shown_as_that(b) -> None:
    overdue(b)
    for now in (BOUNDARY, LATER, "2025-01-01T00:00:00+00:00"):
        assert due(b, now) == []
    b.receive(content("m6", sent=False, frm=ALICE, day=6))
    [line] = b.ask(lambda c: gather(c, SOURCE, "m6", at(1))).shared.counterparty.open_commitments
    assert line.startswith(LIST) and line.endswith("; due before activation)")


def test_76_a_later_message_from_them_is_never_jevs_alone_to_dismiss(b, tmp_path) -> None:
    """M7, A5: an open historical commitment is open work to the judge."""
    overdue(b)
    put(b.p, CALIBRATED)
    b.receive(content("m6", sent=False, frm=ALICE, day=6),
              content("m7", sent=False, frm=BOB, day=7))
    with models(tmp_path, JevScript({"work": 0.01})) as m:
        decide_with(b.p, "m7", m, at(1))
        assert evidence(b.p, "m7")[0] == "jev" and not m.triage.seen      # Bob's: the control
        out = decide_with(b.p, "m6", m, at(2))
        [asked] = m.triage_requests("shared")
    assert asked["jev_may_dismiss"] is False
    assert out.decision == "opened" and evidence(b.p, "m6")[0] == "triage"


def test_77_a_later_message_that_moves_the_due_time_makes_it_due(b) -> None:
    """A6: the assertion that states the due time now decides; one that restates a time still
    before the boundary changes nothing."""
    overdue(b)
    b.sends("m6", (ALICE,), 6, says=[Says(LIST, due="2024-03-03")], does=lambda c: (CHANGES, LIST))
    b.settle()
    assert due(b) == []
    b.sends("m7", (ALICE,), 7, says=[Says(LIST, due=NEW)], does=lambda c: (CHANGES, LIST))
    b.settle()
    [found] = due(b)
    assert found.due_at == "2024-03-22T23:59:59+00:00" and due(b) == [found]


def test_78_one_settled_by_a_replay_after_its_due_time_is_due_once_and_late(b) -> None:
    b.minute = 30                                  # everything below is recorded on 20 March
    b.sends("m7", (ALICE,), 7, promise="no_promise")
    b.settle()
    promised(b, "h1", 1, [Says(LIST, due="2024-03-08")])       # due, and passed, before it came
    not_asked(b, "h1")
    assert b.write("h1").status == "written"
    assert due(b) == []                                        # its replay is still owed
    b.settle()
    [found] = due(b)
    assert found.late and found.due_at == "2024-03-08T23:59:59+00:00"
    promised(b, "h2", 2, [Says(QUOTE)])                        # a second late message, a second replay
    not_asked(b, "h2")
    b.settle()
    assert b.outcomes("m7")[-1][0].startswith("replay:")
    assert [(d.commitment_id, d.due_at, d.late) for d in due(b)] == [
        (found.commitment_id, found.due_at, True)]


def test_78_one_unsettled_across_its_due_time_is_late(b) -> None:
    """Known before its due time, and settled only after it."""
    when = {"now": "2024-03-07T12:00:00+00:00"}
    b.now = lambda: when["now"]
    b.sends("m7", (ALICE,), 7, promise="no_promise")
    b.settle()
    promised(b, "h1", 1, [Says(LIST, due="2024-03-08")])
    not_asked(b, "h1")
    b.write("h1")
    when["now"] = "2024-03-10T12:00:00+00:00"
    b.settle()
    [found] = due(b)
    assert found.late
    when["now"] = "2024-03-07T12:00:00+00:00"


def test_79_an_unsettled_or_unsupported_one_is_not_due_until_settled(b) -> None:
    b.sends("m7", (ALICE,), 7, promise="no_promise")
    b.settle()
    promised(b, "h1", 1, [Says(LIST, due=NEW)])
    not_asked(b, "h1")
    b.write("h1")
    assert due(b) == []                                        # a replay is owed (C19.3)
    b.settle()
    assert len(due(b)) == 1
    b.receive(disagreeing("h1", (ALICE,), 1))
    assert due(b) == []                                        # no longer supported (C20)
    not_asked(b, "h1")
    b.settle()
    assert due(b) == [] and b.states(A_ID) == [(LIST, "retracted")]


def test_a_commitment_recorded_without_the_writer_is_never_due(b) -> None:
    """A6: no standing assertion states its due time."""
    b.receive(content("m6", sent=True, to=(ALICE,), day=6))
    b.ask(lambda c: record_commitment(
        c, "bc-direct", contact_id=A_ID, promise=LIST, status="open",
        source_handle=f"sig:{SOURCE}:c:m6", derived_by="x", recorded_at=at(1),
        due_at="2024-03-22T00:00:00+00:00"))
    assert due(b) == []


# ══ 84, 85: versions of the boundary, and a second source ════════════════════

def test_84_a_boundary_moved_earlier_by_the_owner_owes_the_work_question(b) -> None:
    b.receive(content("h1", sent=False, frm=ALICE, day=1),
              content("h3", sent=False, frm=BOB, day=3))
    not_asked(b, "h1", "h3")
    earlier = "2024-03-02T00:00:00+00:00"
    for who, approval in (("someone@else.example", "asked"), (OWNER_ID, " ")):
        with pytest.raises(ActivationRefused):
            b.ask(lambda c, w=who, a=approval: approve(c, SOURCE, earlier, approved_by=w,
                                                       approval=a, now=AT))
    assert len(b.ask(history, SOURCE)) == 2                    # the fixture's two, and no more
    assert b.ask(lambda c: discover(c, SOURCE, "h3", NoJudge(), b.now())).status == "not_owed"
    b.ask(lambda c: activate(c, SOURCE, at=earlier))
    assert b.ask(lambda c: discover(c, SOURCE, "h1", NoJudge(), b.now())).status == "not_owed"
    out = b.ask(lambda c: discover(c, SOURCE, "h3", Judge(), b.now()))
    assert out.decision == "opened" and items(b.p) == 1
    versions = b.ask(history, SOURCE)
    assert [v.version for v in versions] == [1, 2, 3] and versions[-1].approved_by == OWNER_ID


def test_a_boundary_moved_later_closes_no_work(b) -> None:
    """A1: the item stays as it was; a change to its message re-runs the writer, asks no work
    question, and still widens the item's audience, which needs no model (M5, E3)."""
    b.receive(email("own1", sent=True, to=(OWNER,), day=1)[0])
    md, ct = email("m6", sent=False, frm=ALICE, cc=(BOB,), metadata_cc=(), day=6)
    b.receive(md)
    opened = b.ask(lambda c: discover(c, SOURCE, "m6", Judge(), b.now())).item
    b.ask(lambda c: activate(c, SOURCE, at="2024-03-10T00:00:00+00:00"))
    assert state(b.p, opened).status == "open"
    b.receive(ct)
    out = b.ask(lambda c: discover(c, SOURCE, "m6", NoJudge(), b.now()))
    assert (out.decision, out.item) == (NOT_ASKED, opened) and items(b.p) == 1
    now = state(b.p, opened)
    assert now.status == "open" and len(now.audience) == 2 and now.statement is None


def test_a_boundary_moved_while_a_signal_is_judged_makes_the_judgement_stale(b) -> None:
    b.receive(content("m6", sent=False, frm=ALICE, day=6))
    judge = Judge(during=lambda: b.ask(
        lambda c: activate(c, SOURCE, at="2024-03-10T00:00:00+00:00")))
    assert b.ask(lambda c: discover(c, SOURCE, "m6", judge, b.now())).status == "stale"
    assert items(b.p) == 0
    not_asked(b, "m6")


def other_mailbox(b: Business, *signals) -> None:
    from olo.commitments import CommitmentStageConfig
    from olo.runner import run_source
    from tests.olo.test_s5_pipeline import Adapter
    adapter = Adapter()
    adapter.source = "gmail_second"
    adapter.queue.extend(dataclasses.replace(s, source="gmail_second") for s in signals)
    run_source(adapter, db_path=b.p.db, commitment=CommitmentStageConfig(), projection=None)


def test_85_a_second_sources_history_opens_nothing_and_leaves_the_first_alone(b) -> None:
    other_mailbox(b, content("s6", sent=False, frm=BOB, day=6),
                  content("s9", sent=False, frm=BOB, day=9))

    def judge(msg: str, judge_, source: str = "gmail_second"):
        return b.ask(lambda c: discover(c, source, msg, judge_, b.now()))
    out = judge("s6", NoJudge())                               # not activated: nothing is decided
    assert out.status == "waiting" and "not activated" in out.why
    with pytest.raises(ActivationRefused, match="never earlier than the business's first"):
        b.ask(lambda c: activate(c, "gmail_second", at="2024-03-04T00:00:00+00:00"))
    b.ask(lambda c: activate(c, "gmail_second", at="2024-03-08T00:00:00+00:00"))
    assert judge("s6", NoJudge()).decision == NOT_ASKED and items(b.p) == 0
    assert judge("s9", Judge()).decision == "opened"
    b.receive(content("m6", sent=False, frm=ALICE, day=6))     # the first source's own work
    assert judge("m6", Judge(), SOURCE).decision == "opened" and items(b.p) == 2
    with pytest.raises(ActivationRefused, match="move those first"):
        b.ask(lambda c: activate(c, SOURCE, at="2024-03-09T00:00:00+00:00"))


def test_a_boundary_needs_the_bound_owner_and_is_never_rewritten(b) -> None:
    b.ask(lambda c: retire_owner(c, now=AT))
    with pytest.raises(ActivationRefused, match="no owner"):
        b.ask(lambda c: approve(c, SOURCE, LATER, approved_by=OWNER_ID, approval="x", now=AT))
    for sql in ("UPDATE source_activations SET boundary='x'", "DELETE FROM source_activations"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            b.ask(lambda c, s=sql: c.execute(s))


def test_nothing_is_decided_for_a_source_not_activated_and_health_names_it(tmp_path) -> None:
    """Once the business is at work: before its first activation that is as intended, and no
    one's attention is asked for."""
    from olo.waits.health import conditions, summary
    from tests.olo.test_x2_canonical import people
    from tests.olo.test_x2_participants import pipeline, with_conn
    p = pipeline(tmp_path)
    people(p)
    p.run(content("m1", sent=False, frm=ALICE), projection=False)
    out = with_conn(p, lambda c: discover(c, SOURCE, "m1", NoJudge(), at(1)))
    assert out.status == "waiting" and items(p) == 0
    assert with_conn(p, summary)["sources_not_activated"] == [SOURCE]
    assert with_conn(p, conditions) == []
    with_conn(p, activate, "gmail_first")
    assert any(SOURCE in m and "not activated" in m for _, m in with_conn(p, conditions))
