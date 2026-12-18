"""X2 Stage 2 increment 3, invariants of Fable's U1–U3 that hold whatever the judge: Jev alone
dismisses nothing before calibration, and every decision records who decided it and the
threshold set in force.  Written against the judging interface the accepted increment already
had, so they run on its code too (where both fail).
"""
from __future__ import annotations

import pytest

from tests.olo.test_x2_discovery import (
    Judge,
    at,
    email,
    judge_signal,
    people,
    run,
    tables,
    with_conn,
)
from tests.olo.test_x2_participants import ALICE, pipeline

pytestmark = pytest.mark.not_integration


def test_jev_alone_dismisses_nothing_before_calibration(tmp_path) -> None:
    """U3, I3: no threshold set is in force, Jev may dismiss under M7, and its "no work" is
    still no answer: nothing is written and the signal stays owed."""
    p = pipeline(tmp_path)
    people(p)
    md, _ = email("m1", sent=False, frm=ALICE)
    run(p, md)
    before = tables(p)
    out = judge_signal(p, "m1", Judge(work=False, by="jev"), at(1))
    assert out.status == "undecided" and tables(p) == before
    assert judge_signal(p, "m1", Judge(work=False), at(2)).decision == "no_work"


def test_every_decision_records_its_decider_and_the_threshold_set(tmp_path) -> None:
    """U1, U6 and Fable's required decision record."""
    p = pipeline(tmp_path)
    people(p)
    md, _ = email("m1", sent=False, frm=ALICE)
    run(p, md)
    assert judge_signal(p, "m1", Judge(work=False), at(1)).decision == "no_work"
    rows = with_conn(p, lambda c: [tuple(r) for r in c.execute(
        "SELECT p.decision, e.decider, e.thresholds FROM processed_signals p JOIN"
        " decision_evidence e USING (source, canonical_id, seq)")])
    assert rows == [("no_work", "triage", "none")]
