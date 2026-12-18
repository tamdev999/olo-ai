"""X2 Stage 2 increment 3 remediation: the defects both Neon reviews established on 72ab98fd02,
each reproduced as a behaviour contract over loopback endpoints with the real clients.

Every test here uses only what 72ab98fd02 already had (its clients, ledger totals, discovery
entry point and test helpers), so each runs on that commit: each defect's tests fail there
and pass on the correction.  Three pass there too: ``stream`` and ``n`` were already refused,
and the wire carries the options and the seam's own limit.  Synthetic data only; no paid
call.

* **B1** configured request options could lift the output limit, enable tools, be changed
  after validation, and reach the wire unchecked;
* **B2** a sent attempt that timed out cost nothing, retries were one call, the budget was
  checked once per call, Jev's attempts were unbounded and an interrupted call left no trace;
* **B3** triage could dismiss with a blank reason;
* **N1** replies were read whole; **N2** a refused, malformed or cut-off reply was recorded as
  answered; **N3** a business-side message could be decided without its promise answer;
* per-candidate conclusions were not recorded, and the record did not tell a dismissal from
  a signal that only informed items.
"""
from __future__ import annotations

import http.client
import json

import pytest

from olo.discovery import discover
from olo.discovery.evidence import NOT_ASKED, JevEvidence, PassEvidence, TriageEvidence
from olo.discovery.passes import SharedAnswer
from olo.models.generative import GenerativeConfig
from olo.models.transport import Refused, Unavailable
from olo.models.usage import OverBudget
from olo.store import connect, migrate
from tests.olo.loopback_models import (
    GENERATIVE_MODEL,
    JevScript,
    Loopback,
    Reply,
    TriageScript,
)
from tests.olo.test_x2_discovery import (
    BOB,
    SOURCE,
    advance,
    at,
    content,
    email,
    opened,
    people,
    run,
    tables,
    with_conn,
)
from tests.olo.test_x2_model_discovery import (
    CALIBRATED,
    Forged,
    alice_metadata,
    decide_with,
    models,
    put,
)
from tests.olo.test_x2_models import (
    QUESTIONS,
    SHAPE,
    _raw_answer,
    answer_ok,
    gen,
    gen_cfg,
    jev,
    jev_cfg,
    ledger,
)
from tests.olo.test_x2_participants import ALICE, pipeline

pytestmark = pytest.mark.not_integration


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "olo.db")
    migrate(conn)
    yield conn
    conn.close()


def outcomes(conn) -> list[str]:
    """How each attempt ended, in order."""
    return [r[0] for r in conn.execute(
        "SELECT outcome FROM model_usage WHERE outcome <> 'admitted' ORDER BY id")]


# ══ B1: request configuration ═════════════════════════════════════════════════

TOOL = {"type": "function", "function": {"name": "send_mail", "parameters": {}}}


@pytest.mark.parametrize("options", [
    {"max_completion_tokens": 999_999},          # the output limit under another name
    {"max_output_tokens": 999_999},
    {"tools": [TOOL]},                           # tools and functions
    {"tool_choice": "auto"},
    {"functions": [TOOL["function"]]},
    {"function_call": "auto"},
    {"parallel_tool_calls": True},
    {"web_search_options": {}},                  # server-side search
    {"stream": True},
    {"n": 3},
    {"store": True},                             # kept by the provider
    {"service_tier": "priority"},                # a dearer tier than the configured prices
    {"temperature": "hot"},                      # an allowed option, a value it cannot take
])
def test_configured_options_cannot_bypass_the_requests_guarantees(tmp_path, options) -> None:
    with pytest.raises(ValueError):
        gen_cfg(tmp_path, "http://127.0.0.1:1", request_options=options)
    with pytest.raises(ValueError):
        GenerativeConfig.from_mapping({
            "endpoint": "http://127.0.0.1:1", "model": GENERATIVE_MODEL, "key_file": "k",
            "allowed_hosts": ["127.0.0.1"], "input_usd_per_mtok": 1,
            "output_usd_per_mtok": 1, "budget_usd_per_day": 1, "request_options": options})


def test_validated_options_are_frozen(tmp_path) -> None:
    cfg = gen_cfg(tmp_path, "http://127.0.0.1:1",
                  request_options={"temperature": 0, "stop": ["END"]})
    with pytest.raises(TypeError):
        cfg.request_options["max_completion_tokens"] = 999_999
    with pytest.raises((TypeError, AttributeError)):
        cfg.request_options["stop"].append("x")
    assert dict(cfg.request_options) == {"temperature": 0, "stop": ("END",)}


def test_options_are_checked_again_when_a_request_is_built(tmp_path, db) -> None:
    with Loopback(answer_ok) as server:
        client = gen(tmp_path, db, server, request_options={"temperature": 0})
        object.__setattr__(client.cfg, "request_options",
                           {"tools": [TOOL], "max_completion_tokens": 999_999})
        with pytest.raises(ValueError):
            client.complete("t", "s", "u", SHAPE)
        assert not server.seen


def test_the_wire_carries_the_options_and_the_seams_own_limit(tmp_path, db) -> None:
    with Loopback(answer_ok) as server:
        gen(tmp_path, db, server, request_options={
            "temperature": 0, "thinking": {"type": "disabled"}}).complete("t", "s", "u", SHAPE)
    [seen] = server.seen
    assert set(seen.body) == {"model", "messages", "max_tokens", "response_format",
                              "temperature", "thinking"}
    assert seen.body["max_tokens"] == 200 and seen.body["thinking"] == {"type": "disabled"}


# ══ B2: budget enforcement ═══════════════════════════════════════════════════

def slow(seen) -> Reply:
    return Reply(200, {}, delay=1.0)


def test_each_sent_attempt_that_times_out_is_charged_its_worst_case(tmp_path, db) -> None:
    with Loopback(slow) as server:
        client = gen(tmp_path, db, server, timeout_s=0.25, attempts=3)
        for _ in range(2):
            with pytest.raises(Unavailable):
                client.complete("t", "s", "u", SHAPE)
        assert len(server.seen) == 6
    spent = ledger(db).spent("generative")
    assert spent.calls == 6 and spent.output_tokens == 6 * 200
    assert spent.usd >= 6 * 200 * 1.2 / 1_000_000


def test_a_timeout_then_an_answer_charges_both_attempts(tmp_path, db) -> None:
    replies = iter([Reply(200, {}, delay=1.0)])

    def script(seen):
        return next(replies, None) or answer_ok(seen)
    with Loopback(script) as server:
        done = gen(tmp_path, db, server, timeout_s=0.25, attempts=2).complete(
            "t", "s", "u", SHAPE)
        assert len(server.seen) == 2
    spent = ledger(db).spent("generative")
    assert spent.calls == 2 and spent.output_tokens == 200 + 20
    assert spent.usd > done.cost_usd                 # the timed-out attempt is charged too
    assert outcomes(db) == ["no_reply", "answered"]


def test_jev_retries_count_against_the_call_budget(tmp_path, db) -> None:
    with Loopback(lambda s: Reply(503, {"detail": "overloaded"})) as server:
        client = jev(tmp_path, db, server, calls_per_day=2, attempts=3)
        for _ in range(2):
            with pytest.raises((OverBudget, Unavailable)):
                client.ask("t", {"signal": "x"}, QUESTIONS)
        assert len(server.seen) == 2
    assert ledger(db).spent("jev").calls == 2


def test_every_generative_attempt_is_checked_against_what_is_left(tmp_path, db) -> None:
    # Each attempt's worst case is about $0.012 (10,000 output tokens at $1.2 per million):
    # two fit in $0.025, a third does not.
    with Loopback(lambda s: Reply(503, {"error": "overloaded"})) as server:
        client = gen(tmp_path, db, server, max_output_tokens=10_000, attempts=3,
                     budget_usd_per_day=0.025)
        with pytest.raises(OverBudget):
            client.complete("t", "s", "u", SHAPE)
        assert len(server.seen) == 2
    assert ledger(db).spent("generative").usd <= 0.025


@pytest.mark.parametrize("attempts", [6, 50])
def test_jev_attempts_are_bounded_like_the_generative_clients(tmp_path, attempts) -> None:
    with pytest.raises(ValueError):
        jev_cfg(tmp_path, "http://127.0.0.1:1", attempts=attempts)
    with pytest.raises(ValueError):
        gen_cfg(tmp_path, "http://127.0.0.1:1", attempts=attempts)
    jev_cfg(tmp_path, "http://127.0.0.1:1", attempts=5)


class Interrupted(BaseException):
    """Stands for the process being stopped mid-attempt."""


def test_an_interrupted_attempt_keeps_its_worst_case(tmp_path, db, monkeypatch) -> None:
    def interrupted(self):
        raise Interrupted
    with Loopback(answer_ok) as server:
        client = gen(tmp_path, db, server)
        monkeypatch.setattr(http.client.HTTPConnection, "getresponse", interrupted)
        with pytest.raises(Interrupted):
            client.complete("t", "s", "u", SHAPE)
    spent = ledger(db).spent("generative")
    assert spent.calls == 1 and spent.output_tokens == 200 and spent.usd > 0


def test_an_attempt_that_never_connects_is_not_charged(tmp_path, db, monkeypatch) -> None:
    def refused(self):
        raise ConnectionRefusedError
    with Loopback(answer_ok) as server:
        client = gen(tmp_path, db, server)
        monkeypatch.setattr(http.client.HTTPConnection, "connect", refused)
        with pytest.raises(Unavailable):
            client.complete("t", "s", "u", SHAPE)
        assert not server.seen
    spent = ledger(db).spent("generative")
    assert (spent.calls, spent.input_tokens, spent.usd) == (0, 0, 0.0)
    assert outcomes(db) == ["not_sent", "not_sent"]


# ══ B3: a triage dismissal carries its reason ═════════════════════════════════

@pytest.mark.parametrize("reason", ["", " ", "\n\t"])
def test_triage_cannot_dismiss_with_a_blank_reason(tmp_path, reason) -> None:
    p = pipeline(tmp_path)
    alice_metadata(p)
    before = tables(p)
    blank = TriageScript(lambda k, q: {"work": "no_work", "same_matter": [], "urgency": "low",
                                       "statement": "", "reason": reason}
                         if k == "shared" else None)
    with models(tmp_path, JevScript({"work": 0.0}), blank) as m:
        assert decide_with(p, "m1", m, at(1)).status == "undecided"
    assert tables(p) == before


def test_a_judges_dismissal_without_its_reason_is_no_answer(tmp_path) -> None:
    p = pipeline(tmp_path)
    alice_metadata(p)
    before = tables(p)

    def build(request):
        ev = PassEvidence(JevEvidence(NOT_ASKED),
                          TriageEvidence((("work", "no_work"),), "", GENERATIVE_MODEL, "p"),
                          "none")
        return SharedAnswer(False, 0.0, "", "", frozenset(), "triage", None, ev)
    out = with_conn(p, lambda c: discover(c, SOURCE, "m1", Forged(build), at(1)))
    assert out.status == "undecided" and tables(p) == before


# ══ N1, N2: bounded replies and accurate outcomes ═════════════════════════════

def test_a_reply_longer_than_the_bound_is_not_read_as_an_answer(tmp_path, db) -> None:
    def huge(seen):
        reply = _raw_answer(seen, {"work": "work", "reason": "x"})
        reply.body["padding"] = "x" * (2 << 20)
        return reply
    with Loopback(huge) as server:
        with pytest.raises(Refused):
            gen(tmp_path, db, server).complete("t", "s", "u", SHAPE)
    assert outcomes(db) == ["malformed"]
    assert ledger(db).spent("generative").output_tokens == 200   # the worst case stands


def _content_filtered(seen) -> Reply:
    return Reply(200, {"model": GENERATIVE_MODEL, "choices": [{
        "message": {"content": json.dumps({"work": "work", "reason": "x"})},
        "finish_reason": "content_filter"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 0}})


@pytest.mark.parametrize("script, outcome", [
    (lambda s: _raw_answer(s, {"work": "work", "reason": "x"}, "length"), "truncated"),
    (lambda s: _raw_answer(s, "not json"), "malformed"),
    (lambda s: _raw_answer(s, {"work": "maybe", "reason": "x"}), "malformed"),
    (_content_filtered, "refused"),
    (lambda s: Reply(400, {"error": "bad request"}), "refused"),
])
def test_generative_usage_records_how_each_reply_ended(tmp_path, db, script, outcome) -> None:
    with Loopback(script) as server:
        with pytest.raises(Refused):
            gen(tmp_path, db, server).complete("t", "s", "u", SHAPE)
    assert outcomes(db) == [outcome]


@pytest.mark.parametrize("script, outcome", [
    (JevScript(model="jev-1.16.0"), "malformed"),
    (JevScript({"work": 1.5}), "malformed"),
    (JevScript({"work": None}), "malformed"),
    (JevScript(status=400), "refused"),
])
def test_jev_usage_records_how_each_reply_ended(tmp_path, db, script, outcome) -> None:
    with Loopback(script) as server:
        with pytest.raises(Refused):
            jev(tmp_path, db, server).ask("t", {"signal": "x"}, QUESTIONS)
    assert outcomes(db) == [outcome]


# ══ N3: the business-side promise contract ════════════════════════════════════

def test_a_business_side_message_is_not_decided_without_its_promise_answer(tmp_path) -> None:
    p = pipeline(tmp_path)
    people(p)
    run(p, email("m1", sent=True, to=(ALICE,))[0])
    before = tables(p)

    def build(request):
        ev = PassEvidence(JevEvidence(NOT_ASKED),
                          TriageEvidence((("work", "work"),), "Reply.", GENERATIVE_MODEL, "p"),
                          "none")
        return SharedAnswer(True, 0.5, "Reply.", "Reply.", frozenset(), "triage", None, ev)
    out = with_conn(p, lambda c: discover(c, SOURCE, "m1", Forged(build), at(1)))
    assert out.status == "undecided" and tables(p) == before


# ══ The record: per-candidate conclusions; dismissed or informed ══════════════

def _record(p, msg_id: str) -> dict:
    return with_conn(p, lambda c: dict(c.execute(
        "SELECT * FROM decision_evidence WHERE canonical_id=? ORDER BY seq DESC LIMIT 1",
        (msg_id,)).fetchone()))


def _same(evidence: dict) -> dict:
    return {c["item"]: (c["yes"], c["by"], c["threshold"])
            for c in evidence["conclusions"] if c["question"] == "same"}


def test_each_candidates_conclusion_is_recorded_with_its_decider(tmp_path) -> None:
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE, thread="ta", body="MARK-ALICE-ITEM"))
    alices = opened(p, "m0", at(0))
    advance(p, alices, "done")
    run(p, content("m1", sent=True, to=(ALICE, BOB), thread="tb"))
    put(p, CALIBRATED)
    with models(tmp_path, JevScript({"work": 0.5, "same:*": 0.95, "promise": 0.5})) as m:
        assert decide_with(p, "m1", m, at(1)).status == "decided"
    ev = json.loads(_record(p, "m1")["evidence"])
    [party] = ev["participants"]
    assert _same(ev["participants"][party]) == {alices: (True, "jev", 0.9)}
    # Triage's conclusions are recorded the same way, per candidate it was asked about.
    run(p, content("m2", sent=False, frm=ALICE, thread="tc"))
    with models(tmp_path, JevScript({"work": 0.5, "same:*": 0.5}),
                TriageScript(lambda k, q: {"same_matter": []} if k == "shared" else None)) as m:
        assert decide_with(p, "m2", m, at(2)).status == "decided"
    same = _same(json.loads(_record(p, "m2")["evidence"])["shared"]["evidence"])
    assert same[alices] == (False, "triage", None)
    assert {by for _, by, _ in same.values()} == {"triage"}


def test_the_record_tells_a_dismissal_from_a_signal_that_only_informed(tmp_path) -> None:
    p = pipeline(tmp_path)
    people(p)
    run(p, content("m0", sent=False, frm=ALICE, thread="ta"))
    advance(p, opened(p, "m0", at(0)), "done")          # Alice's finished item
    run(p, content("m1", sent=False, frm=ALICE, thread="tb"),
        content("m2", sent=False, frm=ALICE, thread="tc"))
    put(p, CALIBRATED)
    # Jev: no work, and m1 concerns Alice's finished item — it is informed, not dismissed.
    with models(tmp_path, JevScript({"work": 0.01, "same:*": 0.95})) as m:
        assert decide_with(p, "m1", m, at(1)).decision == "informed"
    # Jev: no work, and m2 concerns nothing — dismissed.
    with models(tmp_path, JevScript({"work": 0.01, "same:*": 0.01})) as m:
        assert decide_with(p, "m2", m, at(2)).decision == "no_work"
    assert _record(p, "m1")["decision"] == "informed"
    assert _record(p, "m2")["decision"] == "no_work"
    assert "dismiss" not in with_conn(p, lambda c: c.execute(
        "SELECT reason FROM processed_signals WHERE canonical_id='m1'").fetchone()[0])
