"""X2 Stage 2 increment 3: Jev and generative triage judging signals through discovery's
accepted interfaces (olo.discovery.deciders), with Fable's U1–U7 verification cases.

Messages are ingested and settled by the real worker on synthetic data; the real Jev and
generative clients call loopback endpoints (tests.olo.loopback_models), which record every
request, so isolation is checked on what each request carried.  Thresholds are synthetic.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import contextmanager
from typing import Optional

import pytest

from olo.discovery import discover
from olo.discovery.deciders import JEV_NO_WORK, ModelWriter, model_judge
from olo.discovery.evidence import (
    ANSWERED,
    NOT_ASKED,
    Conclusion,
    JevEvidence,
    PassEvidence,
    TriageEvidence,
)
from olo.discovery.passes import RestateRequest, SharedAnswer
from olo.discovery.thresholds import ThresholdSet, in_force, put_in_force, record
from olo.discovery.triage import SHARED
from olo.models.generative import GenerativeClient, GenerativeConfig
from olo.models.jev import JevClient, JevConfig
from olo.models.transport import Refused
from olo.models.usage import Ledger
from tests.olo.loopback_models import (
    GENERATIVE_MODEL,
    JEV_MODEL,
    JevScript,
    Loopback,
    Reply,
    TriageScript,
    key_file,
    kind,
    payload,
)
from tests.olo.test_x2_discovery import (
    BOB,
    SOURCE,
    Judge,
    advance,
    at,
    content,
    email,
    item,
    opened,
    people,
    run,
    tables,
    with_conn,
)
from tests.olo.test_x2_participants import ALICE, pipeline

pytestmark = pytest.mark.not_integration

CALIBRATED = ThresholdSet("t-cal-1", JEV_MODEL, "synthetic calibration set S1", "product owner",
                          work_open=0.9, work_dismiss=0.1, same_attach=0.9, same_reject=0.05,
                          promise_yes=0.9, promise_no=0.1)
PROVISIONAL = ThresholdSet("t-prov-1", JEV_MODEL, "", "architect", work_open=0.9,
                           same_attach=0.9, promise_yes=0.9)


class Models:
    """Loopback Jev and triage, and the real clients built for one connection."""

    def __init__(self, tmp_path, jev: Optional[Callable], triage: Callable, *,
                 jev_model: str = JEV_MODEL, jev_cfg: Optional[dict] = None,
                 triage_cfg: Optional[dict] = None) -> None:
        self.jev = Loopback(jev) if jev is not None else None
        self.triage = Loopback(triage)
        self.tmp, self.jev_model = tmp_path, jev_model
        self.jev_cfg, self.triage_cfg = jev_cfg or {}, triage_cfg or {}

    def judge(self, conn):
        lg = Ledger(conn, lambda: "2024-03-20T12:00:00+00:00")
        triage = GenerativeClient(GenerativeConfig(**{
            "endpoint": self.triage.url, "model": GENERATIVE_MODEL,
            "key_file": key_file(self.tmp, name="gen.key"), "allowed_hosts": ("127.0.0.1",),
            "input_usd_per_mtok": 0.3, "output_usd_per_mtok": 1.2, "budget_usd_per_day": 1.0,
            "timeout_s": 2.0, "attempts": 2, **self.triage_cfg}), lg, sleep=lambda s: None)
        jev = None
        if self.jev is not None:
            jev = JevClient(JevConfig(**{
                "model": self.jev_model, "key_file": key_file(self.tmp, name="jev.key"),
                "calls_per_day": 100, "input_tokens_per_day": 1_000_000,
                "input_usd_per_mtok": 0.042, "endpoint": self.jev.url,
                "allowed_hosts": ("127.0.0.1",), "timeout_s": 0.5, "attempts": 2,
                **self.jev_cfg}), lg, sleep=lambda s: None)
        return model_judge(conn, triage, jev)

    def close(self) -> None:
        for s in (self.jev, self.triage):
            if s is not None:
                s.close()

    def triage_requests(self, which: Optional[str] = None) -> list[dict]:
        return [payload(s) for s in self.triage.seen
                if which is None or kind(payload(s)) == which]


@contextmanager
def models(tmp_path, jev=None, triage=None, **kw):
    m = Models(tmp_path, jev, triage or TriageScript(), **kw)
    try:
        yield m
    finally:
        m.close()


def decide_with(p, msg_id: str, m: Models, now: str):
    return with_conn(p, lambda c: discover(c, SOURCE, msg_id, m.judge(c), now))


def put(p, s: ThresholdSet) -> None:
    def go(c):
        record(c, s, at(0))
        put_in_force(c, s.version, "product owner", at(0))
    with_conn(p, go)


def evidence(p, msg_id: str) -> tuple[str, str, dict]:
    row = with_conn(p, lambda c: c.execute(
        "SELECT decider, thresholds, evidence FROM decision_evidence WHERE canonical_id=?"
        " ORDER BY seq DESC LIMIT 1", (msg_id,)).fetchone())
    return row[0], row[1], json.loads(row[2])


def jev_values(ev: dict) -> dict:
    return dict(ev["shared"]["evidence"]["jev"]["values"])


def conclusions(ev: dict) -> dict:
    """The shared pass's work and promise conclusions, by question."""
    return {c["question"]: {k: v for k, v in c.items() if k != "item"}
            for c in ev["shared"]["evidence"]["conclusions"] if c["question"] != "same"}


def same_conclusions(evidence: dict) -> dict:
    """A pass's per-candidate same-matter conclusions, by item."""
    return {c["item"]: (c["yes"], c["by"], c["threshold"])
            for c in evidence["conclusions"] if c["question"] == "same"}


def triage_said(**answer) -> TriageScript:
    return TriageScript(lambda k, p: answer if k == "shared" else None)


def raw_triage(content) -> Callable:
    """A triage endpoint whose shared answer is *content* exactly (malformed on purpose)."""
    def script(seen):
        if kind(payload(seen)) != "shared":
            return TriageScript()(seen)
        return Reply(200, {"model": GENERATIVE_MODEL, "choices": [{"message": {
            "content": content if isinstance(content, str) else json.dumps(content)},
            "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
    return script


def alice_metadata(p, msg_id: str = "m1"):
    people(p)
    md, ct = email(msg_id, sent=False, frm=ALICE)
    run(p, md)
    return ct


class Forged(Judge):
    """A typed judge returning one shared answer built by *build(request)*."""

    def __init__(self, build, **kw) -> None:
        super().__init__(**kw)
        self.build = build

    def shared(self, request):
        super().shared(request)
        return self.build(request)


def jev_said(work: bool, p: Optional[float], *, model: str = JEV_MODEL,
             thresholds: str = "none", threshold=None, promise=None) -> Callable:
    values = () if p is None else (("work", p),)
    conclusions_ = [Conclusion("work", work, "jev", threshold)]
    if promise is not None:
        conclusions_.append(Conclusion("promise", promise[0], "jev", promise[1]))
        values += (("promise", promise[2]),)
    ev = PassEvidence(JevEvidence(ANSWERED, model, "q", values), None, thresholds,
                      tuple(conclusions_))

    def build(request):
        return SharedAnswer(work, 0.5, "Reply." if work else "", "Jev", frozenset(), "jev",
                            promise[0] if promise else None, ev)
    return build


# ══ Fable's verification cases (U1–U7) ═══════════════════════════════════════

@pytest.mark.parametrize("probability", [0.0, 0.01, 0.3])
def test_1_with_no_dismissal_threshold_a_jev_no_work_answer_writes_nothing(tmp_path,
                                                                         probability) -> None:
    """Case 1: at any probability, 0.0 included, Jev alone does not dismiss; retried."""
    p = pipeline(tmp_path)
    alice_metadata(p)
    before = tables(p)
    out = with_conn(p, lambda c: discover(c, SOURCE, "m1",
                                          Forged(jev_said(False, probability)), at(1)))
    assert out.status == "undecided" and tables(p) == before
    # Through the real judge: Jev at 0.0 concludes nothing, and with triage failing nothing
    # is written either.
    with models(tmp_path, JevScript({"work": probability}),
                lambda s: Reply(500, {"error": "down"})) as m:
        assert decide_with(p, "m1", m, at(2)).status == "undecided"
    assert tables(p) == before


def test_2_with_none_in_force_triage_dismisses_and_the_record_says_who_and_on_what(
        tmp_path) -> None:
    p = pipeline(tmp_path)
    alice_metadata(p)
    with models(tmp_path, JevScript({"work": 0.07}),
                triage_said(work="no_work", reason="A receipt; nothing to do.")) as m:
        out = decide_with(p, "m1", m, at(1))
    assert out.decision == "no_work"
    decider, thresholds, ev = evidence(p, "m1")
    assert (decider, thresholds) == ("triage", "none")
    shared = ev["shared"]["evidence"]
    assert shared["jev"]["status"] == ANSWERED and shared["jev"]["model"] == JEV_MODEL
    assert jev_values(ev)["work"] == 0.07
    assert shared["triage"]["reason"] == "A receipt; nothing to do."
    assert shared["triage"]["model"] == GENERATIVE_MODEL and shared["triage"]["prompt"] == SHARED
    assert dict(shared["triage"]["answers"])["work"] == "no_work"
    assert conclusions(ev)["work"] == {"question": "work", "yes": False, "by": "triage",
                                       "threshold": None}


def test_3_triage_cannot_tell_opens_work(tmp_path) -> None:
    p = pipeline(tmp_path)
    alice_metadata(p)
    with models(tmp_path, JevScript(), triage_said(work="cannot_tell")) as m:
        out = decide_with(p, "m1", m, at(1))
    assert out.decision == "opened"
    _, _, ev = evidence(p, "m1")
    assert conclusions(ev)["work"]["yes"] is True
    assert dict(ev["shared"]["evidence"]["triage"]["answers"])["work"] == "cannot_tell"


@pytest.mark.parametrize("bad", [
    Reply(503, {"error": "overloaded"}),                       # failed, after retries
    "not json",
    {"same_matter": [], "urgency": "normal", "statement": "", "reason": "x"},  # no "work"
    {"work": "probably", "same_matter": [], "urgency": "normal", "statement": "",
     "reason": "x"},
    {"work": "work", "same_matter": ["wi_never_shown"], "urgency": "normal",
     "statement": "Reply.", "reason": "x"},
    {"work": "work", "same_matter": [], "urgency": "normal", "statement": "", "reason": "x"},
])
def test_4_a_failed_or_malformed_triage_answer_leaves_the_signal_undecided(tmp_path,
                                                                           bad) -> None:
    p = pipeline(tmp_path)
    alice_metadata(p)
    before = tables(p)
    script = (lambda s: bad) if isinstance(bad, Reply) else raw_triage(bad)
    with models(tmp_path, JevScript(), script) as m:
        assert decide_with(p, "m1", m, at(1)).status == "undecided"
    assert tables(p) == before
    with models(tmp_path, JevScript()) as m:                    # retried, and decided
        assert decide_with(p, "m1", m, at(2)).status == "decided"


def test_5_with_a_threshold_in_force_jev_dismisses_only_beyond_it(tmp_path) -> None:
    p = pipeline(tmp_path)
    alice_metadata(p, "m1")
    md2, _ = email("m2", sent=False, frm=ALICE, thread="t2")
    run(p, md2)
    put(p, CALIBRATED)
    with models(tmp_path, JevScript({"work": 0.05, "same:*": 0.01})) as m:
        out = decide_with(p, "m1", m, at(1))
        assert out.decision == "no_work" and not m.triage.seen   # Jev alone; no triage call
    decider, thresholds, ev = evidence(p, "m1")
    assert (decider, thresholds) == ("jev", CALIBRATED.version)
    assert conclusions(ev)["work"] == {"question": "work", "yes": False, "by": "jev",
                                       "threshold": 0.1}
    assert ev["shared"]["evidence"]["triage"] is None
    # Exactly at the threshold is between the bands: triage decides.
    with models(tmp_path, JevScript({"work": 0.1}), triage_said(work="work")) as m:
        out = decide_with(p, "m2", m, at(2))
        assert out.decision == "opened" and m.triage_requests("shared")
    assert evidence(p, "m2")[0] == "triage"


def test_5b_a_jev_dismissal_must_name_the_threshold_it_passed(tmp_path) -> None:
    p = pipeline(tmp_path)
    alice_metadata(p)
    put(p, CALIBRATED)
    before = tables(p)
    for build in (jev_said(False, 0.1, thresholds=CALIBRATED.version, threshold=0.1),
                  jev_said(False, 0.05, thresholds=CALIBRATED.version, threshold=None),
                  jev_said(False, 0.05, thresholds="none", threshold=0.1)):
        out = with_conn(p, lambda c: discover(c, SOURCE, "m1", Forged(build), at(1)))
        assert out.status == "undecided"
    assert tables(p) == before
    good = jev_said(False, 0.05, thresholds=CALIBRATED.version, threshold=0.1)
    assert with_conn(p, lambda c: discover(c, SOURCE, "m1", Forged(good), at(2))
                     ).decision == "no_work"


def test_5c_a_candidates_jev_conclusion_must_pass_its_threshold_and_match_the_answer(
        tmp_path) -> None:
    """Per-candidate same-matter conclusions are checked like work's: beyond the threshold
    in force, naming it, and agreeing with the items confirmed."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE, thread="ta"))
    alices = opened(p, "m0", at(0))
    advance(p, alices, "done")
    run(p, content("m1", sent=False, frm=ALICE, thread="tb"))
    put(p, CALIBRATED)
    before = tables(p)

    def forged(p_same: float, confirmed: frozenset, threshold: float = 0.9):
        ev = PassEvidence(
            JevEvidence(ANSWERED, JEV_MODEL, "q", ((f"same:{alices}", p_same),)),
            TriageEvidence((("work", "work"),), "r", GENERATIVE_MODEL, SHARED),
            CALIBRATED.version, (Conclusion("work", True, "triage"),
                                 Conclusion("same", True, "jev", threshold, alices)))
        return Forged(lambda r: SharedAnswer(True, 0.5, "Reply.", "r", confirmed, "triage",
                                             None, ev))
    for judge in (forged(0.5, frozenset({alices})),           # not beyond the threshold
                  forged(0.95, frozenset({alices}), 0.5),     # names another threshold
                  forged(0.95, frozenset())):                 # contradicts the answer
        out = with_conn(p, lambda c: discover(c, SOURCE, "m1", judge, at(1)))
        assert out.status == "undecided"
    assert tables(p) == before
    out = with_conn(p, lambda c: discover(c, SOURCE, "m1", forged(0.95, frozenset({alices})),
                                          at(2)))
    assert out.status == "decided"


def test_6_open_work_or_a_private_match_still_bars_jev_and_triage_may_dismiss(tmp_path) -> None:
    """M7 with a threshold in force."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE, thread="ta"))
    opened(p, "m0", at(0))                                  # Alice has open work
    run(p, content("m1", sent=False, frm=ALICE, thread="tb"))
    put(p, CALIBRATED)
    with models(tmp_path, JevScript({"work": 0.01, "same:*": 0.5}),
                triage_said(work="no_work", same_matter=[])) as m:
        out = decide_with(p, "m1", m, at(1))
        [shared] = m.triage_requests("shared")
    assert shared["jev_may_dismiss"] is False
    assert out.decision == "no_work" and evidence(p, "m1")[0] == "triage"
    # A forged Jev dismissal of the same signal is refused (M7).
    run(p, content("m2", sent=False, frm=ALICE, thread="tc"))
    forged = jev_said(False, 0.01, thresholds=CALIBRATED.version, threshold=0.1)
    out = with_conn(p, lambda c: discover(c, SOURCE, "m2", Forged(forged), at(2)))
    assert out.status == "undecided" and "may not dismiss" in out.why


def test_6b_a_private_match_bars_jev_dismissal(tmp_path) -> None:
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE, thread="ta", body="MARK-ALICE-ITEM"))
    advance(p, opened(p, "m0", at(0)), "done")
    run(p, content("m1", sent=True, to=(ALICE, BOB), thread="tb"))
    put(p, CALIBRATED)
    with models(tmp_path, JevScript({"work": 0.01, "same:*": 0.95, "promise": 0.01}),
                triage_said(work="no_work")) as m:
        out = decide_with(p, "m1", m, at(1))
        [shared] = m.triage_requests("shared")
    assert shared["jev_may_dismiss"] is False and out.decision == "informed"
    assert evidence(p, "m1")[0] == "triage"


def test_7_a_jev_answer_without_a_probability_is_refused(tmp_path) -> None:
    p = pipeline(tmp_path)
    alice_metadata(p)
    put(p, CALIBRATED)
    before = tables(p)
    out = with_conn(p, lambda c: discover(c, SOURCE, "m1", Forged(jev_said(
        False, None, thresholds=CALIBRATED.version, threshold=0.1)), at(1)))
    assert out.status == "undecided" and "probability" in out.why and tables(p) == before
    # From the service: the client refuses the answer; triage decides, and the record says so.
    with models(tmp_path, JevScript({"work": None})) as m:
        assert decide_with(p, "m1", m, at(2)).decision == "opened"
    _, _, ev = evidence(p, "m1")
    assert ev["shared"]["evidence"]["jev"]["status"] == "refused"
    assert ev["shared"]["evidence"]["jev"]["values"] == []


def test_8_a_confidence_figure_from_triage_is_not_stored(tmp_path) -> None:
    p = pipeline(tmp_path)
    alice_metadata(p)
    with models(tmp_path, None, TriageScript(extra={"confidence": 0.9317,
                                                    "probability": 0.8811})) as m:
        assert decide_with(p, "m1", m, at(1)).decision == "opened"
    raw = with_conn(p, lambda c: c.execute("SELECT evidence FROM decision_evidence").fetchone())[0]
    assert "0.9317" not in raw and "0.8811" not in raw
    assert "confidence" not in raw and '"probability"' not in raw
    assert evidence(p, "m1")[2]["shared"]["evidence"]["jev"]["status"] == NOT_ASKED


@pytest.mark.parametrize("trouble", ["down", "slow", "over budget"])
def test_9_with_jev_unavailable_triage_decides_and_the_record_says_so(tmp_path,
                                                                    trouble) -> None:
    p = pipeline(tmp_path)
    alice_metadata(p)
    put(p, CALIBRATED)
    script = {"down": lambda s: Reply(529, {"detail": "overloaded"}),
              "slow": lambda s: Reply(200, {}, delay=1.0),
              "over budget": JevScript({"work": 0.01})}[trouble]
    cfg = {"input_tokens_per_day": 10} if trouble == "over budget" else {}
    with models(tmp_path, script, triage_said(work="no_work"), jev_cfg=cfg) as m:
        out = decide_with(p, "m1", m, at(1))
        assert (len(m.jev.seen) == 0) == (trouble == "over budget")
    assert out.decision == "no_work"
    decider, thresholds, ev = evidence(p, "m1")
    assert (decider, thresholds) == ("triage", CALIBRATED.version)
    assert ev["shared"]["evidence"]["jev"]["status"] == "unavailable"


def test_10_after_a_jev_version_change_the_old_set_no_longer_permits_dismissal(
        tmp_path) -> None:
    p = pipeline(tmp_path)
    alice_metadata(p)
    put(p, CALIBRATED)                                    # set for jev-1.14.0
    assert with_conn(p, lambda c: in_force(c, "jev-1.16.0")) is None
    forged = jev_said(False, 0.01, model="jev-1.16.0", thresholds=CALIBRATED.version,
                      threshold=0.1)
    out = with_conn(p, lambda c: discover(c, SOURCE, "m1", Forged(forged), at(1)))
    assert out.status == "undecided"
    with models(tmp_path, JevScript({"work": 0.01}, model="jev-1.16.0"),
                triage_said(work="work"), jev_model="jev-1.16.0") as m:
        assert decide_with(p, "m1", m, at(2)).decision == "opened"
        assert m.triage_requests("shared")[0]["jev_may_dismiss"] is False
    decider, thresholds, ev = evidence(p, "m1")
    assert (decider, thresholds) == ("triage", "none")
    assert ev["shared"]["evidence"]["jev"]["model"] == "jev-1.16.0"


def test_11_a_triage_dismissed_signal_is_judged_afresh_on_reconsideration(tmp_path) -> None:
    p = pipeline(tmp_path)
    ct = alice_metadata(p)
    with models(tmp_path, JevScript(), triage_said(work="no_work")) as m:
        assert decide_with(p, "m1", m, at(1)).decision == "no_work"
    run(p, ct)                                             # the content arrives
    with models(tmp_path, JevScript(), triage_said(work="work")) as m:
        out = decide_with(p, "m1", m, at(2))
        assert len(m.triage_requests("shared")) == 1
    assert out.decision == "opened" and item(p, "m1") == out.item


def test_12_the_promise_question_follows_cases_1_and_2(tmp_path) -> None:
    p = pipeline(tmp_path)
    people(p)
    run(p, email("m1", sent=True, to=(ALICE,))[0], email("m2", sent=True, to=(ALICE,),
                                                         thread="t2")[0])
    before = tables(p)
    # Case 1: no low threshold in force — Jev's "no promise" at 0.0 concludes nothing.
    ev = PassEvidence(JevEvidence(ANSWERED, JEV_MODEL, "q", (("promise", 0.0),)),
                      TriageEvidence((("work", "work"),), "r", GENERATIVE_MODEL, SHARED),
                      "none", (Conclusion("work", True, "triage"),
                               Conclusion("promise", False, "jev", None)))

    def forged(request):
        return SharedAnswer(True, 0.5, "Reply.", "r", frozenset(), "triage", False, ev)
    out = with_conn(p, lambda c: discover(c, SOURCE, "m1", Forged(forged), at(1)))
    assert out.status == "undecided" and tables(p) == before
    # Case 2: triage concludes it, and Jev's probability is kept.
    with models(tmp_path, JevScript({"promise": 0.0}),
                triage_said(promise="no_promise")) as m:
        assert decide_with(p, "m1", m, at(2)).status == "decided"
        assert "promise" in m.triage_requests("shared")[0]["questions"][-1]
    _, _, ev = evidence(p, "m1")
    assert conclusions(ev)["promise"] == {"question": "promise", "yes": False, "by": "triage",
                                          "threshold": None}
    assert jev_values(ev)["promise"] == 0.0 and ev["shared"]["promise"] is False
    # With a calibrated set in force, Jev concludes it beyond the low threshold.
    put(p, CALIBRATED)
    with models(tmp_path, JevScript({"promise": 0.05, "work": 0.95})) as m:
        assert decide_with(p, "m2", m, at(3)).status == "decided"
        [shared] = m.triage_requests("shared")
    assert not any(q.startswith("promise:") for q in shared["questions"])
    assert conclusions(evidence(p, "m2")[2])["promise"] == {
        "question": "promise", "yes": False, "by": "jev", "threshold": 0.1}


# ══ Isolation, opening thresholds, recovery and budgets ══════════════════════

def test_each_request_holds_only_its_readers_context_and_no_probability_crosses(
        tmp_path) -> None:
    """M2, U6: the participant's Jev request carries their private candidate; the shared
    requests do not; no probability any pass received appears in any request."""
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE, thread="ta", body="MARK-ALICE-ITEM"))
    opened(p, "m0", at(0), statement="MARK-ALICE-ITEM")
    run(p, content("m1", sent=True, to=(ALICE, BOB), thread="tb"))
    with models(tmp_path, JevScript({"same:*": 0.6137, "work": 0.4321, "urgency": 0.2468,
                                     "promise": 0.1357}),
                triage_said(work="work")) as m:
        assert decide_with(p, "m1", m, at(1)).status == "decided"
        private, shared = (s.raw for s in m.jev.seen)
        triage_raw = [s.raw for s in m.triage.seen]
    assert "MARK-ALICE-ITEM" in private and "MARK-ALICE-ITEM" not in shared
    assert all("MARK-ALICE-ITEM" not in t for t in triage_raw[1:])
    for value in ("0.6137", "0.4321", "0.2468", "0.1357"):
        assert all(value not in r for r in (private, shared, *triage_raw))
    _, _, ev = evidence(p, "m1")
    [party] = ev["participants"]
    assert dict(ev["participants"][party]["jev"]["values"]).popitem()[1] == 0.6137


def test_a_provisional_set_lets_jev_open_work_but_never_dismiss(tmp_path) -> None:
    p = pipeline(tmp_path)
    alice_metadata(p, "m1")
    md2, _ = email("m2", sent=False, frm=ALICE, thread="t2")
    run(p, md2)
    put(p, PROVISIONAL)
    with models(tmp_path, JevScript({"work": 0.95, "same:*": 0.2})) as m:
        assert decide_with(p, "m1", m, at(1)).decision == "opened"
        [shared] = m.triage_requests("shared")
    assert not any(q.startswith("work:") for q in shared["questions"])   # Jev settled it
    decider, thresholds, ev = evidence(p, "m1")
    assert (decider, thresholds) == ("jev", PROVISIONAL.version)
    assert conclusions(ev)["work"]["threshold"] == 0.9
    with models(tmp_path, JevScript({"work": 0.001}), triage_said(work="work")) as m:
        assert decide_with(p, "m2", m, at(2)).decision in ("opened", "answered")
    assert evidence(p, "m2")[0] == "triage"


def test_a_temporary_triage_failure_is_retried_within_the_call(tmp_path) -> None:
    p = pipeline(tmp_path)
    alice_metadata(p)
    first = iter([Reply(503, {"error": "overloaded"})])
    with models(tmp_path, JevScript(), lambda s: next(first, None) or TriageScript()(s)) as m:
        assert decide_with(p, "m1", m, at(1)).decision == "opened"
        assert len(m.triage.seen) == 2


def test_triage_over_its_budget_sends_nothing_and_the_signal_waits(tmp_path) -> None:
    p = pipeline(tmp_path)
    alice_metadata(p)
    before = tables(p)
    with models(tmp_path, JevScript(), triage_cfg={"budget_usd_per_day": 0.000001}) as m:
        assert decide_with(p, "m1", m, at(1)).status == "undecided"
        assert not m.triage.seen and len(m.jev.seen) == 1
    assert tables(p) == before
    rows = with_conn(p, lambda c: [tuple(r) for r in c.execute(
        "SELECT service, outcome FROM model_attempts")])
    assert rows == [("jev", "answered")]


def test_the_writer_restates_through_triage_and_refuses_a_blank_statement(tmp_path) -> None:
    p = pipeline(tmp_path)
    people(p)
    with models(tmp_path) as m:
        said = with_conn(p, lambda c: ModelWriter(m.judge(c).triage).restate(
            RestateRequest("Wednesday", ())))
    assert said == ("Restated from shared messages.", "restated")
    blank = TriageScript(lambda k, p: {"statement": ""})
    with models(tmp_path, None, blank) as m:
        with pytest.raises(Refused):
            with_conn(p, lambda c: ModelWriter(m.judge(c).triage).restate(
                RestateRequest("Wednesday", ())))


def test_the_record_is_written_with_every_decision_and_is_append_only(tmp_path) -> None:
    import sqlite3
    p = pipeline(tmp_path)
    alice_metadata(p)
    with models(tmp_path, JevScript()) as m:
        decide_with(p, "m1", m, at(1))
    counts = with_conn(p, lambda c: [c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                                     for t in ("processed_signals", "decision_evidence")])
    assert counts == [1, 1]
    with pytest.raises(sqlite3.DatabaseError):
        with_conn(p, lambda c: c.execute("UPDATE decision_evidence SET decider='jev'"))


# ── Threshold sets (U4) ──────────────────────────────────────────────────────

@pytest.mark.parametrize("bad", [
    dict(calibration="", work_dismiss=0.1),                   # provisional with a dismissal
    dict(calibration="", promise_no=0.1),
    dict(work_open=0.5, work_dismiss=0.5),                    # low not below high
    dict(work_open=1.0),                                      # not strictly inside 0–1
    dict(approved_by=""),
    dict(jev_model="jev-latest"),
    dict(version="none"),
])
def test_a_threshold_set_names_its_version_model_material_and_approver(bad) -> None:
    values = dict(version="v", jev_model=JEV_MODEL, calibration="S1", approved_by="owner")
    with pytest.raises(ValueError):
        ThresholdSet(**{**values, **bad})


def test_the_set_in_force_is_a_record_and_none_is_an_entry(tmp_path) -> None:
    import sqlite3
    p = pipeline(tmp_path)
    people(p)                                    # the worker has run: its schema exists
    put(p, CALIBRATED)
    assert with_conn(p, lambda c: in_force(c, JEV_MODEL)) == CALIBRATED
    with_conn(p, lambda c: put_in_force(c, None, "product owner", at(5)))
    assert with_conn(p, lambda c: in_force(c, JEV_MODEL)) is None
    with pytest.raises(sqlite3.DatabaseError):
        with_conn(p, lambda c: c.execute("DELETE FROM jev_thresholds_in_force"))
    with pytest.raises(ValueError):
        with_conn(p, lambda c: put_in_force(c, "no-such-set", "owner", at(6)))
