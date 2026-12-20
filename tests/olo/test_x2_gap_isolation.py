"""A private gap and the models: who is told, who may conclude, and when a question is asked again
(Fable's A13, A14, A16, A17; verification cases 88, 93 and 98–104), and the build recorded with
each answer.

The real Jev and generative clients call loopback endpoints that record every request, so what a
request holds is checked as it was sent.
"""
from __future__ import annotations

import json

import pytest

from olo.discovery import discover
from olo.discovery.items import current, merge
from olo.discovery.passes import CHECK, NOT_CONCLUDED, ParticipantAnswer
from olo.memory.business_commitments import record_commitment
from olo.models.answers import AnswerBook
from olo.models.generative import GenerativeClient, GenerativeConfig
from olo.models.usage import Ledger
from olo.promises import ModelPromiseWriter, write_commitments
from olo.waits import gaps_of
from tests.olo.activation import use_policy
from tests.olo.loopback_models import (
    GENERATIVE_MODEL,
    JevScript,
    Loopback,
    Reply,
    TriageScript,
    key_file,
    kind,
    payload,
)
from tests.olo.promise_doubles import Business, Says
from tests.olo.test_x2_canonical import A_ID, B_ID
from tests.olo.test_x2_discovery import (
    Judge,
    advance,
    at,
    content,
    email,
    item,
    items,
    opened,
    state,
    with_conn,
)
from tests.olo.test_x2_model_discovery import CALIBRATED, decide_with, evidence, models, put
from tests.olo.test_x2_participants import ALICE, BOB, CAROL, OWNER, SOURCE
from tests.olo.test_x2_waits import ALICES, BOBS, exhausted

pytestmark = pytest.mark.not_integration

LIST = "Send the price list."
#: Words that would tell a reader of a gap.
TELLS = ("gap", "could not be read", "what it says", "not known")


@pytest.fixture
def b(tmp_path):
    business = Business(tmp_path)
    business.ask(use_policy)
    business.receive(content("own0", sent=True, to=(OWNER,), thread="own"))
    yield business
    business.recomputed()


def ref_of(b: Business, member: str = ALICES) -> str:
    [gap] = b.ask(gaps_of, member)
    return gap.ref


def says(**by_kind) -> TriageScript:
    """Triage answering each kind of request with what is given for it."""
    return TriageScript(lambda k, p: by_kind.get(k))


NO_WORK = {"work": "no_work", "statement": "", "reason": "Nothing is asked."}
UNSURE = {"work": "cannot_tell", "reason": "PRIVATE-REASON-MARK: an earlier message is unread."}


def own_record(b: Business, msg: str) -> list[tuple[str, dict]]:
    return [(m, json.loads(e)) for m, e in b.sql(
        "SELECT member, evidence FROM participant_evidence WHERE canonical_id=? ORDER BY member",
        (msg,))]


# ══ 88: Jev alone, and triage's explicit answer ══════════════════════════════

def test_88_jev_cannot_dismiss_across_a_gap_and_triages_explicit_answer_can(b, tmp_path) -> None:
    exhausted(b)
    put(b.p, CALIBRATED)
    b.receive(*(content(m, sent=False, frm=who, day=d) for m, who, d in (
        ("m3", ALICE, 3), ("m4", ALICE, 4), ("m5", BOB, 5))))
    jev = JevScript({"work": 0.01})
    with models(tmp_path, jev, says(participant=NO_WORK)) as m:
        assert decide_with(b.p, "m5", m, at(1)).decision == "no_work"
        assert evidence(b.p, "m5")[0] == "jev" and not m.triage.seen       # no gap: the control
        assert decide_with(b.p, "m3", m, at(2)).decision == "no_work"
        assert [kind(payload(s)) for s in m.triage.seen] == ["participant"]
    assert evidence(b.p, "m3")[0] == "triage"                  # not Jev's alone
    [(_, said)] = own_record(b, "m3")
    assert said["work"] == "no_work" and said["evidence"]["triage"]["reason"] == NO_WORK["reason"]
    with models(tmp_path, jev, says(participant=UNSURE)) as m:
        assert decide_with(b.p, "m4", m, at(3)).decision == "opened"


# ══ 93, 98–100: when a question is asked again ═══════════════════════════════

def fails_once(monkeypatch) -> None:
    """The next decision is judged in full and never written, as after a stop."""
    from olo.discovery import passes
    real, left = passes.apply, [True]

    def apply(*args):
        if left:
            left.pop()
            raise RuntimeError("stopped before the decision was written")
        return real(*args)
    monkeypatch.setattr(passes, "apply", apply)


def fresh(path) -> Business:
    path.mkdir()
    return Business(path)


def test_93_an_unchanged_signal_is_never_asked_about_again(b, tmp_path, monkeypatch) -> None:
    """A judgement that was stopped, a retry and a content upgrade: one question each basis."""
    md, ct = email("m1", sent=False, frm=ALICE)
    p = fresh(tmp_path / "x")
    p.receive(md)                                  # this mailbox has provided no content yet
    fails_once(monkeypatch)
    with models(tmp_path, JevScript()) as m:
        with pytest.raises(RuntimeError):
            decide_with(p.p, "m1", m, at(1))
        assert (len(m.triage.seen), len(m.jev.seen)) == (1, 1)
        for now in (at(2), "2024-03-27T12:00:00+00:00"):       # a week on: the same question
            decide_with(p.p, "m1", m, now)
        assert (len(m.triage.seen), len(m.jev.seen)) == (1, 1)
        assert item(p.p, "m1") is not None
    p = fresh(tmp_path / "y")
    p.receive(md)
    with models(tmp_path, None, says(shared=NO_WORK)) as m:
        for n in (1, 2, 3):
            decide_with(p.p, "m1", m, at(n))
        assert len(m.triage.seen) == 1
        p.receive(ct)
        for n in (4, 5, 6):
            decide_with(p.p, "m1", m, at(n))
        assert len(m.triage.seen) == 2                         # the content: exactly one more


def test_98_only_a_validated_answer_is_kept(b, tmp_path, monkeypatch) -> None:
    """Malformed, then refused, then valid: three calls, one recorded answer, no fourth."""
    b.receive(content("m3", sent=False, frm=ALICE, day=3))
    refused = Reply(200, {"model": GENERATIVE_MODEL, "choices": [{"message": {
        "content": None, "refusal": "no"}, "finish_reason": "content_filter"}]})
    script = [Reply(200, {"model": GENERATIVE_MODEL, "choices": [{"message": {
        "content": "{}"}, "finish_reason": "stop"}]}), refused]
    triage = TriageScript(lambda k, p: script.pop(0) if script else None)
    with models(tmp_path, None, triage) as m:
        assert decide_with(b.p, "m3", m, at(1)).status == "undecided"
        assert decide_with(b.p, "m3", m, at(2)).status == "undecided"
        assert b.sql("SELECT COUNT(*) FROM model_answers") == [(0,)]
        fails_once(monkeypatch)
        with pytest.raises(RuntimeError):
            decide_with(b.p, "m3", m, at(3))
        assert b.sql("SELECT question, COUNT(*) FROM model_answers") == [("shared", 1)]
        assert decide_with(b.p, "m3", m, at(4)).decision == "opened"
        assert len(m.triage.seen) == 3


def test_98_an_answer_discovery_refuses_is_not_kept(b, tmp_path) -> None:
    """The last check is discovery's: work without a statement is no answer, and is asked again
    rather than used again."""
    b.receive(content("m3", sent=False, frm=ALICE, day=3))
    blank = [{"statement": ""}]
    with models(tmp_path, None, TriageScript(
            lambda k, p: blank.pop() if blank else None)) as m:
        assert decide_with(b.p, "m3", m, at(1)).status == "undecided"
        assert decide_with(b.p, "m3", m, at(2)).decision == "opened" and len(m.triage.seen) == 2


def test_99_an_answer_whose_basis_moved_is_discarded_and_asked_once_more(b, tmp_path) -> None:
    b.receive(content("m2", sent=True, to=(ALICE,), day=2),
              content("m3", sent=False, frm=ALICE, day=3))
    left = [True]

    def during(k, p):
        if left:
            left.pop()
            b.ask(lambda c: record_commitment(
                c, "bc-new", contact_id=A_ID, promise=LIST, status="open",
                source_handle=f"sig:{SOURCE}:c:m2", derived_by="x", recorded_at=at(1)))
    with models(tmp_path, None, TriageScript(during)) as m:
        assert decide_with(b.p, "m3", m, at(1)).status == "stale"
        assert decide_with(b.p, "m3", m, at(2)).status == "decided"
        first, second = m.triage_requests("shared")
        assert LIST not in json.dumps(first) and LIST in json.dumps(second)


def test_100_a_new_build_alone_asks_nothing_and_each_decision_names_its_own(
        b, tmp_path, monkeypatch) -> None:
    b.receive(content("m3", sent=False, frm=ALICE, day=3),
              content("m4", sent=False, frm=BOB, day=4),
              content("m5", sent=False, frm=CAROL, day=5))
    triage = TriageScript(build="build-1")
    fails_once(monkeypatch)
    with models(tmp_path, None, triage) as m:
        with pytest.raises(RuntimeError):
            decide_with(b.p, "m3", m, at(1))
        triage.build = "build-2"
        decide_with(b.p, "m3", m, at(2))
        assert len(m.triage.seen) == 1
        decide_with(b.p, "m4", m, at(3))
        triage.build = ""
        decide_with(b.p, "m5", m, at(4))

    def build(msg: str) -> str:
        return evidence(b.p, msg)[2]["shared"]["evidence"]["triage"]["build"]
    assert [build(x) for x in ("m3", "m4", "m5")] == ["build-1", "build-2", ""]


# ══ 101–104: a private gap stays private ═════════════════════════════════════

def scene(b: Business, gap: bool) -> None:
    """Bob has an item of his own; Alice's record has a gap from a message Bob was not on, or
    none; then Bob writes to the business and Alice."""
    b.receive(content("b1", sent=False, frm=BOB, day=1, thread="tb"))
    opened(b.p, "b1", at(1), statement="Bob's own order")
    if gap:
        exhausted(b)
    b.receive(content("m3", sent=False, frm=BOB, cc=(ALICE,), day=3))


def requests(tmp_path, gap: bool) -> tuple[Business, list[dict]]:
    tmp_path.mkdir()
    b = Business(tmp_path)
    b.ask(use_policy)
    b.receive(content("own0", sent=True, to=(OWNER,), thread="own"))
    scene(b, gap)
    with models(tmp_path, None, says(participant={"same_matter": [], **NO_WORK})) as m:
        decide_with(b.p, "m3", m, at(9))
        return b, m.triage_requests()


def without_ids(b: Business, request: dict) -> str:
    text = json.dumps(request, sort_keys=True)
    return text.replace(item(b.p, "b1"), "ITEM")


def test_101_the_shared_request_and_bobs_are_the_same_with_her_gap_as_without(tmp_path) -> None:
    """Not a fact, a reference, a count or a difference: the whole requests are equal."""
    with_gap, told = requests(tmp_path / "a", True)
    without, plain = requests(tmp_path / "b", False)
    ref = ref_of(with_gap)
    assert with_gap.ask(gaps_of, BOBS) == ()
    alices = [r for r in told if "gaps" in r]
    assert len(alices) == 1 and alices[0]["gaps"][0]["ref"] == ref
    others = [r for r in told if "gaps" not in r]
    assert [without_ids(with_gap, r) for r in others] == [without_ids(without, r) for r in plain]
    assert len(others) == 2 and not any(ref in json.dumps(r) for r in others)


def test_102_nothing_is_dismissed_until_her_pass_answers_outright(b, tmp_path) -> None:
    """Jev is beyond the threshold and the shared pass finds no work."""
    exhausted(b)
    put(b.p, CALIBRATED)
    b.receive(content("m3", sent=False, frm=BOB, cc=(ALICE,), day=3))
    broken = [Reply(500, {"error": "down"})] * 2
    triage = TriageScript(lambda k, p: broken.pop() if broken else (
        NO_WORK if k == "participant" else None))
    with models(tmp_path, JevScript({"work": 0.01}), triage) as m:
        assert decide_with(b.p, "m3", m, at(1)).status == "undecided"
        assert b.sql("SELECT COUNT(*) FROM processed_signals WHERE canonical_id='m3'") == [(0,)]
        assert decide_with(b.p, "m3", m, at(2)).decision == "no_work"
        assert m.triage_requests("shared") == []               # Jev's answer stood for the rest
    said = evidence(b.p, "m3")[2]["shared"]
    assert (said["work"], said["by"]) == (False, "jev")


def test_103_the_shared_record_and_the_reason_name_no_gap_and_hers_does(b, tmp_path) -> None:
    exhausted(b)
    b.receive(content("m3", sent=False, frm=BOB, cc=(ALICE,), day=3))
    with models(tmp_path, None, says(shared=NO_WORK, participant=UNSURE)) as m:
        out = decide_with(b.p, "m3", m, at(1))
    ref = ref_of(b)
    assert out.decision == "opened" and items(b.p) == 1
    opened_item = state(b.p, out.item)
    assert (opened_item.statement, opened_item.reason) == (CHECK, NOT_CONCLUDED)
    [(shared, reason)] = b.sql(
        "SELECT e.evidence, p.reason FROM decision_evidence e JOIN processed_signals p ON"
        " p.canonical_id=e.canonical_id AND p.seq=e.seq WHERE e.canonical_id='m3'")
    assert json.loads(shared)["participants_concluded"] is False
    assert json.loads(shared)["participants"] == {} and reason == NOT_CONCLUDED
    for text in (shared, reason, opened_item.statement, opened_item.reason):
        assert not any(w in text for w in (*TELLS, ref, "PRIVATE-REASON-MARK", A_ID))
    [(member, hers)] = own_record(b, "m3")
    assert member == ALICES and hers["gaps"][0][0] == ref
    assert "PRIVATE-REASON-MARK" in hers["evidence"]["triage"]["reason"]


def test_103_with_items_of_her_own_the_shared_record_is_as_without_a_gap(b, tmp_path) -> None:
    """Her pass ran for her own item too: the shared record keeps its same-matter part, under the
    prompt a pass told of no gap has."""
    b.receive(content("a1", sent=False, frm=ALICE, day=1, thread="ta"))
    mine = opened(b.p, "a1", at(1), statement="Alice's own order")
    exhausted(b)
    b.receive(content("m3", sent=False, frm=BOB, cc=(ALICE,), day=3))
    with models(tmp_path, None, says(shared=NO_WORK, participant=UNSURE)) as m:
        decide_with(b.p, "m3", m, at(2))
    shared = evidence(b.p, "m3")[2]
    told = shared["participants"][ALICES]
    assert told["triage"]["prompt"] == "olo-triage-participant/1"
    assert told["triage"]["answers"] == [["same_matter", [mine]]] and told["triage"]["reason"] == ""
    assert {c["question"] for c in told["conclusions"]} == {"same"}
    assert not any(w in json.dumps(shared) for w in (*TELLS, "PRIVATE-REASON-MARK"))


class Silent(Judge):
    """A judge that answers a participant pass as if it had, or had not, been told of a gap."""

    def __init__(self, work, **kw) -> None:
        super().__init__(work=False, **kw)
        self.said = work

    def participant(self, request):
        return ParticipantAnswer(frozenset(), None, self.said)


@pytest.mark.parametrize("gap, said", [(True, None), (True, "no_work"), (False, "no_work")])
def test_a_pass_must_answer_exactly_what_it_was_asked(b, gap, said) -> None:
    """A13: told of a gap and not answering, or answering without triage's recorded answer, is no
    answer; so is answering unasked.  Nothing is written."""
    b.receive(content("b1", sent=False, frm=BOB, day=1, thread="tb"))
    opened(b.p, "b1", at(1), statement="Bob's own order")
    if gap:
        exhausted(b)
    b.receive(content("m3", sent=False, frm=BOB, cc=(ALICE,), day=3))
    out = b.ask(lambda c: discover(c, SOURCE, "m3", Silent(said), at(2)))
    assert out.status == "undecided"
    assert b.sql("SELECT COUNT(*) FROM processed_signals WHERE canonical_id='m3'") == [(0,)]


def test_103_a_merged_handoff_carries_the_generic_reason_at_most(b, tmp_path) -> None:
    """W7, E1: what the item says is all that can travel, and it names no gap."""
    exhausted(b)
    b.receive(content("m3", sent=False, frm=ALICE, day=3), content("m4", sent=False, frm=ALICE, day=4))
    apart = {"same_matter": []}
    with models(tmp_path, None, says(shared={**NO_WORK, **apart},
                                     participant={**UNSURE, **apart})) as m:
        first = decide_with(b.p, "m3", m, at(1)).item
        second = decide_with(b.p, "m4", m, at(2)).item
    reason = state(b.p, second).reason
    advance(b.p, second, "handed_off", now=at(3), reason=reason)
    with_conn(b.p, lambda c: (c.execute("BEGIN IMMEDIATE"), merge(c, first, second, False, at(4)),
                              c.execute("COMMIT")))
    for version in (with_conn(b.p, current, first), with_conn(b.p, current, second)):
        assert version.reason in (NOT_CONCLUDED, "")


def test_104_a_hidden_recipients_gap_reaches_their_pass_alone(b, tmp_path) -> None:
    exhausted(b)
    b.receive(content("m3", sent=True, to=(BOB, CAROL), bcc=(ALICE,), day=3))
    ref = ref_of(b)
    with models(tmp_path, None, says(shared=NO_WORK, participant=NO_WORK)) as m:
        decide_with(b.p, "m3", m, at(1))
        told = [r for r in m.triage_requests() if ref in json.dumps(r)]
        assert len(m.triage_requests()) == 2 and len(told) == 1
    assert kind(told[0]) == "participant"
    assert [member for member, _ in own_record(b, "m3")] == [ALICES]
    assert A_ID not in evidence(b.p, "m3")[2]["participants"]


# ══ The commitment writer: the same rules, and the build ═════════════════════

class Writes:
    """Extraction and matching by script, each reply naming *build*."""

    def __init__(self, extraction: list, build: str = "", unknown: str = "no") -> None:
        self.extraction, self.build, self.unknown = extraction, build, unknown
        self.bad: list[str] = []

    def __call__(self, seen) -> Reply:
        asked = payload(seen)
        which = "extract" if "parties" in asked else "match"
        if which in self.bad:
            self.bad.remove(which)
            return Reply(200, {"model": GENERATIVE_MODEL, "choices": [
                {"message": {"content": "{}"}, "finish_reason": "stop"}]})
        out = {"promises": self.extraction} if which == "extract" else {
            "commitments": [{"commitment_id": c["commitment_id"], "answer": "unchanged",
                             "promise": ""} for c in asked["commitments"]],
            "unknown_promise": self.unknown}
        return Reply(200, {"model": GENERATIVE_MODEL, "system_fingerprint": self.build, "choices": [
            {"message": {"content": json.dumps(out)}, "finish_reason": "stop"}]})


def writing(b: Business, tmp_path, script, msg: str) -> tuple[str, list[dict]]:
    with Loopback(script) as server:
        def go(c):
            client = GenerativeClient(GenerativeConfig(
                endpoint=server.url, model=GENERATIVE_MODEL, key_file=key_file(tmp_path),
                allowed_hosts=("127.0.0.1",), input_usd_per_mtok=0.3, output_usd_per_mtok=1.2,
                budget_usd_per_day=1.0, timeout_s=2.0, attempts=1), Ledger(c, lambda: at(0)))
            writer = ModelPromiseWriter(client, AnswerBook(c))
            return write_commitments(c, SOURCE, msg, writer, at(30)).status
        return b.ask(go), [payload(s) for s in server.seen]


def test_the_writer_tells_only_the_matching_pass_of_the_person_with_the_gap(b, tmp_path) -> None:
    exhausted(b)
    b.sends("m2", (ALICE, BOB), 3, promise="promise")
    status, asked = writing(b, tmp_path, Writes([], unknown="yes"), "m2")
    assert status == "nothing" and len(asked) == 2
    extraction, matching = asked
    assert "gaps" not in extraction and "basis" not in extraction and "basis" not in matching
    assert [g["ref"] for g in matching["gaps"]] == [ref_of(b)] and matching["commitments"] == []
    assert b.sql("SELECT contact_id FROM commitment_unknown_promises") == [(A_ID,)]


def test_a_failed_matching_asks_again_only_for_what_has_no_answer(b, tmp_path) -> None:
    """A16, C12: the extraction is kept; only the matching is asked a second time."""
    b.sends("m1", (ALICE,), 2, says=[Says(LIST)])
    b.settle()
    b.sends("m2", (ALICE,), 3, promise="promise")
    script = Writes([], build="build-7")
    script.bad = ["match"]
    first, asked = writing(b, tmp_path, script, "m2")
    assert first == "undecided" and len(asked) == 2
    script.build = "build-8"
    second, asked = writing(b, tmp_path, script, "m2")
    assert second == "nothing" and ["parties" in a for a in asked] == [False]
    [(said,)] = b.sql("SELECT evidence FROM commitment_outcomes WHERE canonical_id='m2'")
    said = json.loads(said)
    assert said["extraction"]["build"] == "build-7"            # what answered, when it did
    assert said["matching"][A_ID]["build"] == "build-8"


def test_a_matching_the_writers_rules_refuse_is_asked_again(b, tmp_path) -> None:
    """C7: well formed, and it leaves a commitment out.  It is no answer, so it is not kept."""
    b.sends("m1", (ALICE,), 2, says=[Says(LIST)])
    b.settle()
    b.sends("m2", (ALICE,), 3, promise="promise")
    script, left = Writes([]), [True]

    def omits(seen) -> Reply:
        reply = script(seen)
        if "parties" not in payload(seen) and left:
            left.pop()
            reply.body["choices"][0]["message"]["content"] = json.dumps(
                {"commitments": [], "unknown_promise": "no"})
        return reply
    assert writing(b, tmp_path, omits, "m2")[0] == "undecided"
    status, asked = writing(b, tmp_path, omits, "m2")
    assert status == "nothing" and ["parties" in a for a in asked] == [False]


def test_a_new_gap_asks_the_matching_again_and_not_the_extraction(b, tmp_path, monkeypatch) -> None:
    """A16: a gap fact is part of what her matching is judged on, and of nothing shared."""
    from olo.promises import stage
    b.sends("m1", (ALICE,), 1, says=[Says(LIST)])
    b.settle()
    b.sends("m3", (ALICE,), 4, promise="promise")
    with monkeypatch.context() as stopped:
        stopped.setattr(stage, "apply", lambda *args: False)
        status, asked = writing(b, tmp_path, Writes([]), "m3")
    assert status == "stale" and len(asked) == 2
    b.receive(email("m2", sent=False, frm=ALICE, day=2, thread="elsewhere")[0])   # unreadable
    status, asked = writing(b, tmp_path, Writes([]), "m3")
    assert status == "nothing" and len(asked) == 1
    assert [g["ref"] for g in asked[0]["gaps"]] == [ref_of(b)]


def test_an_outcome_with_no_build_reported_says_none(b, tmp_path) -> None:
    b.sends("m1", (ALICE, BOB), 2, promise="promise")
    writing(b, tmp_path, Writes([{"promise": LIST, "due": "", "promisees": ["p1"]}]), "m1")
    [(said,)] = b.sql("SELECT evidence FROM commitment_outcomes WHERE canonical_id='m1'")
    assert json.loads(said)["extraction"]["build"] == ""
    assert b.states(A_ID) == [(LIST, "open")] and b.states(B_ID) == []
