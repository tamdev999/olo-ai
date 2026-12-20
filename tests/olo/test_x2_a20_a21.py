"""Fable's A20 (the late flag may overstate, never understate) and A21 (Jev is not shown gap
facts): verification cases 110–115.

Case 110 is shown by ``tests/olo/test_x2_neon_remediation.py`` (``m1_…``); the rest here.  The
clock's firing is not built, so case 111 shows what it may fire for and under which identity: that
it fires exactly once is Increment 6's to verify, with the firing record that supersedes the flag.

Real Jev and generative clients call loopback endpoints that record each request as sent.
"""
from __future__ import annotations

import dataclasses
import json

import pytest

from olo.discovery.candidates import gather
from olo.memory import business_commitments
from olo.memory.business_commitments import DueCommitment, due_commitments
from tests.olo.activation import activate, use_policy
from olo.waits import gaps_of
from tests.olo.loopback_models import JevScript, TriageScript, payload
from tests.olo.promise_doubles import Business
from tests.olo.test_x2_discovery import advance, at, content, email, item, opened
from tests.olo.test_x2_gap_isolation import NO_WORK, UNSURE, says
from tests.olo.test_x2_model_discovery import CALIBRATED, decide_with, evidence, models, put
from tests.olo.test_x2_neon_remediation import MALFORMED
from tests.olo.test_x2_neon_remediation import at_day
from tests.olo import test_x2_neon_remediation as neon
from tests.olo.test_x2_canonical import A_ID
from tests.olo.test_x2_participants import ALICE, BOB, OWNER, SOURCE
from tests.olo.test_x2_waits import ALICES

pytestmark = pytest.mark.not_integration

LATER = "2024-04-01T00:00:00+00:00"


# ══ 111, 112: the late flag is attribution only (A20) ════════════════════════

@pytest.fixture
def withheld(tmp_path):
    """Neon (S) 6's second case, as case 110 runs it: e1, due on the 8th, withheld from the 7th
    until the 10th."""
    b = Business(tmp_path)
    b.ask(lambda c: activate(c, SOURCE, at="2024-03-05T00:00:00+00:00"))
    at_day(b, 7)
    neon.test_m1_withheld_by_an_invalidation_with_no_replay(b, 7, True)
    return b


def test_111_a_commitment_marked_late_is_eligible_exactly_as_an_unmarked_one(
        withheld, monkeypatch) -> None:
    """Eligibility and W8's identity never read the flag: with it forced either way the clock
    may fire for the same commitments, once each, under the same identity."""
    b = withheld
    found = {now: b.ask(due_commitments, now) for now in (LATER, "2025-01-01T00:00:00+00:00")}
    assert any(d.late for d in found[LATER])
    for forced in (False, True):
        monkeypatch.setattr(business_commitments, "_late", lambda conn, c, v=forced: v)
        for now, due in found.items():
            again = b.ask(due_commitments, now)
            assert [dataclasses.replace(d, late=forced) for d in due] == again
    identities = [(d.commitment_id, d.due_at) for d in found[LATER]]
    assert len(identities) == len(set(identities))


def test_112_no_record_or_context_states_when_a_withholding_began(withheld) -> None:
    """The flag says only that it may have been withheld: nothing stores or shows a start.  The
    withholding is read to have begun at 18:00 on the 7th (the record's arrival)."""
    b = withheld
    assert [f.name for f in dataclasses.fields(DueCommitment)] == [
        "commitment_id", "due_at", "contact_id", "version", "late"]
    [(start, _)] = b.ask(lambda c: business_commitments._invalidations_withheld(c, A_ID))
    assert start.startswith("2024-03-07T18:00")
    holding = sorted({table for (table,) in b.sql("SELECT name FROM sqlite_master WHERE"
                                                   " type='table'")
                      for row in b.sql(f"SELECT * FROM {table}")
                      if any(isinstance(v, str) and "2024-03-07T18:00" in v for v in row)})
    # Only the run that stored the record at that instant, and the record, say it: as arrival.
    assert set(holding) <= {"audit_events", "gmail_message_state", "ingest_runs",
                            "pipeline_health", "signal_resolution", "signals",
                            "sync_checkpoints"}, holding
    b.receive(content("m9", sent=False, frm=ALICE, day=11))
    shown = json.dumps(dataclasses.asdict(b.ask(lambda c: gather(c, SOURCE, "m9", LATER))),
                       default=lambda o: sorted(o) if isinstance(o, frozenset) else str(o))
    assert "18:00" not in shown and "withh" not in shown


# ══ 113–115: Alice's gap never reaches Jev (A21) ═════════════════════════════

def alice_with(tmp_path, gap: bool) -> Business:
    """Alice has a finished item of her own (a candidate only she may read, and no open work);
    with *gap*, a message to her in another thread is known by its metadata alone; then Bob writes
    to the business and Alice."""
    tmp_path.mkdir()
    b = Business(tmp_path)
    b.ask(use_policy)
    b.receive(content("own0", sent=True, to=(OWNER,), thread="own"))
    b.receive(content("a1", sent=False, frm=ALICE, day=1, thread="ta"))
    advance(b.p, opened(b.p, "a1", at(1), statement="Alice's own order"), "done")
    if gap:
        b.receive(email("m1", sent=True, to=(ALICE,), day=2, thread="tg")[0])
    b.receive(content("m3", sent=False, frm=BOB, cc=(ALICE,), day=3))
    put(b.p, CALIBRATED)
    return b


def swayed(work: float):
    """A Jev that a gap would sway: same-matter is uncertain whenever it is shown one."""
    def reply(seen):
        told = "gaps" in seen.body["state"]
        return JevScript({"work": work, "same:*": 0.5 if told else 0.01})(seen)
    return reply


def hers(b: Business, seen: list) -> list[str]:
    """Alice's Jev requests (no work question), item ids replaced, as sent."""
    mine = item(b.p, "a1")
    return [s.raw.replace(mine, "ITEM") for s in seen if "work" not in s.body["questions"]]


def shared_record(b: Business) -> str:
    return json.dumps(evidence(b.p, "m3"), sort_keys=True).replace(item(b.p, "a1"), "ITEM")


def run(tmp_path, gap: bool, work: float, triage) -> tuple[Business, list, list, object]:
    b = alice_with(tmp_path, gap)
    with models(tmp_path, swayed(work), triage) as m:
        out = decide_with(b.p, "m3", m, at(9))
        return b, list(m.jev.seen), list(m.triage.seen), out


def test_113_114_her_jev_request_and_the_shared_record_are_the_same_with_her_gap(tmp_path) -> None:
    told, told_jev, told_triage, out = run(tmp_path / "a", True, 0.99, TriageScript())
    plain, plain_jev, _, plain_out = run(tmp_path / "b", False, 0.99, TriageScript())
    assert told.ask(gaps_of, ALICES) and not plain.ask(gaps_of, ALICES)
    [with_gap], [without] = hers(told, told_jev), hers(plain, plain_jev)
    assert "gap" not in with_gap and with_gap == without                     # 113, byte for byte
    assert shared_record(told) == shared_record(plain)                       # 114, probabilities too
    assert out.decision == plain_out.decision == "opened"
    assert any("gaps" in payload(s) for s in told_triage)                    # her triage pass is told


def test_115_jev_beyond_the_dismissal_threshold_still_waits_for_her_triage_pass(tmp_path) -> None:
    plain, plain_jev, plain_triage, out = run(tmp_path / "b", False, 0.01, TriageScript())
    assert (out.decision, evidence(plain.p, "m3")[0], plain_triage) == ("no_work", "jev", [])
    b = alice_with(tmp_path / "a", True)
    answers = [MALFORMED, NO_WORK]
    triage = TriageScript(lambda k, p: answers.pop(0) if k == "participant" else None)
    with models(tmp_path, swayed(0.01), triage) as m:
        assert decide_with(b.p, "m3", m, at(9)).status == "undecided"
        assert b.sql("SELECT COUNT(*) FROM processed_signals WHERE canonical_id='m3'") == [(0,)]
        assert decide_with(b.p, "m3", m, at(10)).decision == "no_work"
        assert hers(b, m.jev.seen)[0] == hers(plain, plain_jev)[0]
    decider, _, said = evidence(b.p, "m3")
    assert decider == "triage" and dict(said["shared"]["evidence"]["jev"]["values"])["work"] == 0.01
    b2 = alice_with(tmp_path / "c", True)
    with models(tmp_path, swayed(0.01), says(participant=UNSURE)) as m:
        assert decide_with(b2.p, "m3", m, at(9)).decision == "opened"
