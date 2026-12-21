"""Fable's A22 (a ``cannot_tell`` with no statement is opened under the neutral wording):
verification cases 116–121.

Shared triage's ``cannot_tell`` is a complete answer that opens work (U2).  When its statement is
empty or blank and every other field is valid, the work is opened under ``CHECK`` and the
decision record says the wording was supplied by rule.  A ``work`` answer with no statement, and a
statement field that is missing or not text, are still no answer.

The real generative client calls a loopback endpoint that records each request as sent.
"""
from __future__ import annotations

import pytest

from olo.discovery import discover
from olo.discovery.passes import CHECK, SharedAnswer
from tests.olo.activation import use_policy
from tests.olo.loopback_models import TriageScript
from tests.olo.promise_doubles import Business
from tests.olo.test_x2_discovery import at, content, item, state, tables, with_conn
from tests.olo.test_x2_gap_isolation import fails_once, says
from tests.olo.test_x2_model_discovery import (
    Forged,
    decide_with,
    evidence,
    models,
    raw_triage,
)
from tests.olo.test_x2_participants import ALICE, OWNER, SOURCE

pytestmark = pytest.mark.not_integration

REASON = ("The message refers to an earlier email without restating the plan; without it, it is"
          " unclear whether any reply is required.")
#: The live L2 answer's form (gap_uncertain #2 at dd9ca4a8d4), on a synthetic message.
L2 = {"work": "cannot_tell", "same_matter": [], "urgency": "low", "statement": "",
      "reason": REASON}


@pytest.fixture
def b(tmp_path):
    business = Business(tmp_path)
    business.ask(use_policy)
    business.receive(content("own0", sent=True, to=(OWNER,), thread="own"))
    yield business
    business.recomputed()


def received(b) -> None:
    b.receive(content("m3", sent=False, frm=ALICE, day=3))


def opened_by_rule(b, m) -> None:
    """Opened under the neutral wording with triage's own reason; the record names the rule."""
    out = decide_with(b.p, "m3", m, at(9)) if not item(b.p, "m3") else None
    assert out is None or out.decision == "opened"
    v = state(b.p, item(b.p, "m3"))
    assert (v.statement, v.reason) == (CHECK, REASON)
    decider, _, ev = evidence(b.p, "m3")
    assert decider == "triage" and ev["shared"]["statement_by"] == "rule"
    assert dict(ev["shared"]["evidence"]["triage"]["answers"])["work"] == "cannot_tell"
    assert ev["shared"]["evidence"]["triage"]["reason"] == REASON


@pytest.mark.parametrize("blank", ["", " ", " \t\n "])
def test_116_117_cannot_tell_with_a_blank_statement_opens_under_the_neutral_wording(
        b, tmp_path, blank) -> None:
    received(b)
    with models(tmp_path, None, says(shared={**L2, "statement": blank})) as m:
        opened_by_rule(b, m)
        assert len(m.triage.seen) == 1


def test_118_work_with_an_empty_statement_is_still_refused_and_asked_again(b, tmp_path) -> None:
    received(b)
    before = tables(b.p)
    answers = [{**L2, "work": "work"}]
    with models(tmp_path, None, TriageScript(
            lambda k, p: answers.pop() if answers and k == "shared" else None)) as m:
        assert decide_with(b.p, "m3", m, at(9)).status == "undecided"
        assert tables(b.p) == before
        assert b.sql("SELECT COUNT(*) FROM model_answers") == [(0,)]
        assert decide_with(b.p, "m3", m, at(10)).decision == "opened"
        assert len(m.triage.seen) == 2
    assert "statement_by" not in evidence(b.p, "m3")[2]["shared"]


def test_118_only_triage_cannot_tell_may_carry_the_rules_wording(b) -> None:
    """A judge claiming the rule for any other answer is refused: Jev's work, or triage's."""
    received(b)
    before = tables(b.p)
    for by in ("jev", "triage"):
        forged = Forged(lambda r, by=by: SharedAnswer(True, 0.5, CHECK, "x", frozenset(), by,
                                                      statement_by_rule=True))
        out = with_conn(b.p, lambda c: discover(c, SOURCE, "m3", forged, at(9)))
        assert out.status == "undecided"
    assert tables(b.p) == before


def test_119_cannot_tell_with_a_statement_keeps_the_models(b, tmp_path) -> None:
    received(b)
    with models(tmp_path, None, says(shared={**L2, "statement": "Find the earlier email."})) as m:
        assert decide_with(b.p, "m3", m, at(9)).decision == "opened"
    assert state(b.p, item(b.p, "m3")).statement == "Find the earlier email."
    assert "statement_by" not in evidence(b.p, "m3")[2]["shared"]


@pytest.mark.parametrize("statement", ["absent", None, 0, [], {"text": ""}])
def test_120_a_missing_or_malformed_statement_field_is_refused(b, tmp_path, statement) -> None:
    received(b)
    before = tables(b.p)
    reply = {k: v for k, v in L2.items() if k != "statement"}
    if statement != "absent":
        reply["statement"] = statement
    with models(tmp_path, None, raw_triage(reply)) as m:
        assert decide_with(b.p, "m3", m, at(9)).status == "undecided"
    assert tables(b.p) == before
    assert b.sql("SELECT COUNT(*) FROM model_answers") == [(0,)]


def test_121_a_retry_on_the_identical_basis_uses_the_kept_answer(b, tmp_path, monkeypatch) -> None:
    """Judged in full and stopped before the decision was written: the retry asks nothing."""
    received(b)
    fails_once(monkeypatch)
    with models(tmp_path, None, says(shared=L2)) as m:
        with pytest.raises(RuntimeError):
            decide_with(b.p, "m3", m, at(9))
        assert b.sql("SELECT question, COUNT(*) FROM model_answers") == [("shared", 1)]
        assert decide_with(b.p, "m3", m, at(10)).decision == "opened"
        assert len(m.triage.seen) == 1
        opened_by_rule(b, m)
