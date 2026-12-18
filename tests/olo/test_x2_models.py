"""X2 Stage 2 increment 3: the model-access seam and the Jev client (decision B; specification
§6, Jev), run against loopback endpoints with the real clients over HTTP.

Covered: the endpoint allowlist and key file; structured-response validation and the output
limit; retries, timeouts and refusals; budgets refused before anything is sent; the usage
ledger; Jev's pinned version and checked answers.  Synthetic data only; no paid call.
"""
from __future__ import annotations

import json
import os
import sqlite3

import pytest

from olo.models.generative import GenerativeClient, GenerativeConfig
from olo.models.jev import JevClient, JevConfig, Noul, Score
from olo.models.shapes import Shape, choice, text
from olo.models.transport import Refused, Unavailable, endpoint, read_key
from olo.models.usage import Charge, Ledger, Limits, OverBudget, Spent
from olo.store import connect, migrate
from tests.olo.loopback_models import (
    GENERATIVE_MODEL,
    JEV_MODEL,
    KEY,
    JevScript,
    Loopback,
    Reply,
    key_file,
)

pytestmark = pytest.mark.not_integration

SHAPE = Shape((("work", choice("work", "no_work", "cannot_tell")), ("reason", text(100))),
              {"work": "work", "reason": "why"})
NOW = "2026-12-17T12:00:00+00:00"


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "olo.db")
    migrate(conn)
    yield conn
    conn.close()


def ledger(conn, now: str = NOW) -> Ledger:
    return Ledger(conn, lambda: now)


def gen_cfg(tmp_path, url: str, **kw) -> GenerativeConfig:
    values = dict(endpoint=url, model=GENERATIVE_MODEL, key_file=key_file(tmp_path),
                  allowed_hosts=("127.0.0.1",), input_usd_per_mtok=0.3,
                  output_usd_per_mtok=1.2, budget_usd_per_day=1.0, max_output_tokens=200,
                  timeout_s=2.0, attempts=2)
    values.update(kw)
    return GenerativeConfig(**values)


def gen(tmp_path, conn, server, **kw) -> GenerativeClient:
    return GenerativeClient(gen_cfg(tmp_path, server.url, **kw), ledger(conn),
                            sleep=lambda s: None)


def jev_cfg(tmp_path, url: str, **kw) -> JevConfig:
    values = dict(model=JEV_MODEL, key_file=key_file(tmp_path, name="jev.key"),
                  calls_per_day=100, input_tokens_per_day=100_000, input_usd_per_mtok=0.042,
                  endpoint=url, allowed_hosts=("127.0.0.1",), timeout_s=2.0, attempts=2)
    values.update(kw)
    return JevConfig(**values)


def jev(tmp_path, conn, server, **kw) -> JevClient:
    return JevClient(jev_cfg(tmp_path, server.url, **kw), ledger(conn), sleep=lambda s: None)


def usage(conn) -> list[tuple]:
    """Each attempt as settled (olo.models.usage's ``model_attempts``)."""
    return conn.execute("SELECT service, outcome, input_tokens, output_tokens, estimated,"
                        " cost_usd FROM model_attempts ORDER BY id").fetchall()


# ── Endpoints and keys ───────────────────────────────────────────────────────

@pytest.mark.parametrize("url, hosts", [
    ("https://api.example.test/v1", ("other.example.test",)),     # not on the allowlist
    ("http://api.example.test/v1", ("api.example.test",)),        # not HTTPS, not loopback
    ("https://api.example.test/v1?k=1", ("api.example.test",)),   # a query
    ("https://u:p@api.example.test", ("api.example.test",)),      # credentials in the URL
    ("http://127.0.0.1:9", ()),                                   # loopback must be listed too
])
def test_an_endpoint_off_the_allowlist_or_not_https_is_refused(url, hosts) -> None:
    with pytest.raises(ValueError):
        endpoint(url, hosts)


def test_a_loopback_endpoint_on_the_allowlist_is_accepted() -> None:
    assert endpoint("http://127.0.0.1:8080/v1", ("127.0.0.1",)).port == 8080


def test_the_key_file_is_read_as_a_bare_key_or_by_name(tmp_path) -> None:
    assert read_key(key_file(tmp_path)) == KEY
    named = key_file(tmp_path, f"# model\nOTHER=x\nMODEL_KEY='{KEY}'", name="env")
    assert read_key(named, "MODEL_KEY") == KEY
    with pytest.raises(ValueError):
        read_key(named)                       # several lines and no name: which is the key?


@pytest.mark.platforms("posix")
def test_a_key_file_others_may_read_or_a_link_is_refused(tmp_path) -> None:
    """POSIX permission bits and links.  Windows has no mode bits to check (its ACLs are the
    profile's), and creating a link there needs a privilege a test does not hold."""
    for mode in (0o640, 0o604, 0o660):
        loose = key_file(tmp_path, name=f"loose{mode:o}")
        os.chmod(loose, mode)
        with pytest.raises(ValueError) as exc:
            read_key(loose)
        assert KEY not in str(exc.value)
    link = tmp_path / "link"
    link.symlink_to(key_file(tmp_path, name="target"))
    with pytest.raises(ValueError):
        read_key(str(link))


def test_the_key_is_sent_only_in_the_authorization_header(tmp_path, db) -> None:
    with Loopback(answer_ok) as server:
        gen(tmp_path, db, server).complete("t", "system", "user", SHAPE)
    [seen] = server.seen
    assert seen.headers["Authorization"] == f"Bearer {KEY}"
    assert KEY not in seen.raw and seen.path == "/chat/completions"


def test_a_redirect_is_not_followed(tmp_path, db) -> None:
    with Loopback(answer_ok) as target, Loopback(
            lambda s: Reply(302, {}, {"Location": target.url + "/chat/completions"})) as server:
        with pytest.raises(Refused):
            gen(tmp_path, db, server).complete("t", "system", "user", SHAPE)
    assert not target.seen


# ── The generative seam ──────────────────────────────────────────────────────

def test_a_structured_answer_is_checked_and_unnamed_fields_are_dropped(tmp_path, db) -> None:
    script_payload = {"work": "no_work", "reason": "a receipt", "confidence": 0.93}
    with Loopback(lambda s: _raw_answer(s, script_payload)) as server:
        done = gen(tmp_path, db, server).complete("t", "system", "user", SHAPE)
    assert done.value == {"work": "no_work", "reason": "a receipt"}
    assert done.model == GENERATIVE_MODEL
    [seen] = server.seen
    assert seen.body["max_tokens"] == 200
    assert seen.body["response_format"] == {"type": "json_object"}
    assert "JSON" in seen.body["messages"][0]["content"]


def _raw_answer(seen, content, finish="stop", usage=True) -> Reply:
    body = {"model": GENERATIVE_MODEL, "choices": [{
        "message": {"content": content if isinstance(content, str) else json.dumps(content)},
        "finish_reason": finish}]}
    if usage:
        body["usage"] = {"prompt_tokens": 100, "completion_tokens": 20}
    return Reply(200, body)


def answer_ok(seen) -> Reply:
    return _raw_answer(seen, {"work": "work", "reason": "x"})


@pytest.mark.parametrize("content, finish, outcome", [
    ({"work": "maybe", "reason": "x"}, "stop", "malformed"),   # a value outside the choice
    ({"reason": "x"}, "stop", "malformed"),                    # a field missing
    ("not json", "stop", "malformed"),
    ("   ", "stop", "malformed"),                              # blank content
    ({"work": "work", "reason": "x"}, "length", "truncated"),  # cut off at the output limit
    (["work"], "stop", "malformed"),                           # not an object
])
def test_an_answer_not_of_the_shape_is_refused_and_still_accounted(tmp_path, db, content,
                                                                   finish, outcome) -> None:
    with Loopback(lambda s: _raw_answer(s, content, finish)) as server:
        with pytest.raises(Refused):
            gen(tmp_path, db, server).complete("t", "system", "user", SHAPE)
    [row] = usage(db)
    assert row[:4] == ("generative", outcome, 100, 20) and row[4] == 0


def test_provider_options_come_from_configuration_and_cannot_override_the_request(
        tmp_path, db) -> None:
    with Loopback(answer_ok) as server:
        gen(tmp_path, db, server, request_options={"temperature": 0}).complete(
            "t", "s", "u", SHAPE)
        assert server.seen[0].body["temperature"] == 0
    with pytest.raises(ValueError):
        gen_cfg(tmp_path, "http://127.0.0.1:1", request_options={"max_tokens": 9999})


def test_a_temporary_failure_is_retried_and_both_attempts_are_accounted(tmp_path, db) -> None:
    replies = iter([Reply(503, {"error": "overloaded"}, {"Retry-After": "0"})])

    def script(seen):
        return next(replies, None) or answer_ok(seen)
    with Loopback(script) as server:
        done = gen(tmp_path, db, server).complete("t", "s", "u", SHAPE)
    assert done.value["work"] == "work" and len(server.seen) == 2
    rows = usage(db)
    assert [r[1] for r in rows] == ["temporary", "answered"] and rows[0][4] == 1


def test_a_timeout_on_every_attempt_is_unavailable(tmp_path, db) -> None:
    with Loopback(lambda s: Reply(200, {}, delay=1.0)) as server:
        with pytest.raises(Unavailable):
            gen(tmp_path, db, server, timeout_s=0.2, attempts=2).complete("t", "s", "u", SHAPE)
        assert len(server.seen) == 2
    rows = usage(db)
    assert [r[1] for r in rows] == ["no_reply", "no_reply"]
    assert all(r[3] == 200 and r[4] == 1 for r in rows)       # each at its worst case


def test_a_refusal_is_final_and_not_retried(tmp_path, db) -> None:
    with Loopback(lambda s: Reply(400, {"error": "bad request"})) as server:
        with pytest.raises(Refused):
            gen(tmp_path, db, server).complete("t", "s", "u", SHAPE)
        assert len(server.seen) == 1


def test_the_days_budget_is_refused_before_anything_is_sent(tmp_path, db) -> None:
    lg = ledger(db)
    lg.admit("generative", GENERATIVE_MODEL, "earlier", Charge(1, 0, 0, 0.9999), Limits())
    with Loopback(answer_ok) as server:
        with pytest.raises(OverBudget):
            gen(tmp_path, db, server).complete("t", "s", "u", SHAPE)
        assert not server.seen
    with Loopback(answer_ok) as server:             # another day's budget is untouched
        tomorrow = GenerativeClient(gen_cfg(tmp_path, server.url),
                                    ledger(db, "2026-12-18T00:00:00+00:00"),
                                    sleep=lambda s: None)
        tomorrow.complete("t", "s", "u", SHAPE)
        assert len(server.seen) == 1


def test_reported_usage_is_priced_and_a_missing_report_is_estimated(tmp_path, db) -> None:
    with Loopback(lambda s: _raw_answer(s, {"work": "work", "reason": "x"})) as server:
        done = gen(tmp_path, db, server).complete("t", "s", "u", SHAPE)
    assert done.cost_usd == pytest.approx((100 * 0.3 + 20 * 1.2) / 1_000_000)
    with Loopback(lambda s: _raw_answer(s, {"work": "work", "reason": "x"},
                                         usage=False)) as server:
        gen(tmp_path, db, server).complete("t", "s", "u", SHAPE)
    first, second = usage(db)
    assert first[4] == 0 and second[4] == 1
    assert second[3] == 200                    # the output limit, as the worst case


def test_the_usage_ledger_is_append_only(tmp_path, db) -> None:
    ledger(db).admit("jev", JEV_MODEL, "t", Charge(1, 1, 0, 0.0), Limits())
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("DELETE FROM model_usage")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("UPDATE model_usage SET cost_usd = 0")


# ── Jev ──────────────────────────────────────────────────────────────────────

QUESTIONS = {"work": Noul("The message in `signal` requires the business to act or reply."),
             "urgency": Score("How urgent", ("low", "mid", "high", "now"))}


@pytest.mark.parametrize("model", ["jev-latest", "jev-preview", "jev-1.14", "gpt-4", ""])
def test_jev_must_be_pinned_to_a_named_version(tmp_path, model) -> None:
    with pytest.raises(ValueError):
        jev_cfg(tmp_path, "http://127.0.0.1:1", model=model)


def test_jev_answers_each_question_and_scores_are_scaled(tmp_path, db) -> None:
    with Loopback(JevScript({"work": 0.83, "urgency": 2 / 3})) as server:
        answer = jev(tmp_path, db, server).ask("t", {"signal": "x"}, QUESTIONS)
    assert answer.model == JEV_MODEL
    assert answer.values == {"work": 0.83, "urgency": pytest.approx(2 / 3)}
    [seen] = server.seen
    assert seen.path == "/v1/systemone" and seen.body["model"] == JEV_MODEL
    assert seen.body["questions"]["urgency"]["criteria"] == ["low", "mid", "high", "now"]


@pytest.mark.parametrize("script", [
    JevScript({"work": None}),                      # an answer without a probability
    JevScript({"work": 1.2}),                       # out of range
    JevScript(model="jev-1.16.0"),                  # another model answered
    JevScript(status=400),                          # refused (e.g. max_tokens_exceeded)
])
def test_jev_answers_that_are_not_answers_are_refused(tmp_path, db, script) -> None:
    with Loopback(script) as server:
        with pytest.raises(Refused):
            jev(tmp_path, db, server).ask("t", {"signal": "x"}, QUESTIONS)
    assert usage(db)                                 # what was sent is still accounted


def test_jev_answer_of_the_wrong_type_is_refused(tmp_path, db) -> None:
    def wrong(seen):
        return Reply(200, {"model": JEV_MODEL, "answers": {
            "work": {"type": "score", "score": 1}, "urgency": {"type": "score", "score": 1}},
            "usage": {"input_tokens": 10, "output_tokens": 1}})
    with Loopback(wrong) as server, pytest.raises(Refused):
        jev(tmp_path, db, server).ask("t", {"signal": "x"}, QUESTIONS)


def test_jev_overload_is_retried_then_unavailable(tmp_path, db) -> None:
    with Loopback(lambda s: Reply(529, {"detail": "overloaded"})) as server:
        with pytest.raises(Unavailable):
            jev(tmp_path, db, server, attempts=3).ask("t", {"signal": "x"}, QUESTIONS)
        assert len(server.seen) == 3


@pytest.mark.parametrize("budget", [{"calls_per_day": 1}, {"input_tokens_per_day": 50}])
def test_jev_call_and_token_budgets_are_refused_before_sending(tmp_path, db, budget) -> None:
    with Loopback(JevScript()) as server:
        client = jev(tmp_path, db, server, **budget)
        if "calls_per_day" in budget:
            client.ask("t", {"signal": "x"}, QUESTIONS)
        with pytest.raises(OverBudget):
            client.ask("t", {"signal": "x"}, QUESTIONS)
        assert len(server.seen) == (1 if "calls_per_day" in budget else 0)


def test_jev_usage_is_recorded_with_its_input_price(tmp_path, db) -> None:
    with Loopback(JevScript()) as server:
        jev(tmp_path, db, server).ask("t", {"signal": "x"}, QUESTIONS)
    [(service, outcome, i, o, estimated, cost)] = usage(db)
    assert (service, outcome, estimated) == ("jev", "answered", 0)
    assert cost == pytest.approx(i * 0.042 / 1_000_000) and o == 5


# ── The ledger: admitted, then settled ───────────────────────────────────────

def test_an_attempt_is_admitted_at_its_worst_case_and_settled_to_what_was_reported(
        tmp_path, db) -> None:
    lg = ledger(db)
    ticket = lg.admit("generative", GENERATIVE_MODEL, "t", Charge(1, 500, 200, 0.5),
                      Limits(usd=1.0))
    assert lg.spent("generative") == Spent(1, 500, 200, 0.5)
    lg.settle(ticket, "answered", 200, Charge(1, 90, 12, 0.1))
    assert lg.spent("generative") == Spent(1, 90, 12, pytest.approx(0.1))
    with pytest.raises(sqlite3.IntegrityError):             # settled once
        lg.settle(ticket, "answered", 200, Charge(1, 90, 12, 0.1))
    with pytest.raises(OverBudget):                         # 0.1 + 0.95 > 1.0
        lg.admit("generative", GENERATIVE_MODEL, "t", Charge(1, 0, 0, 0.95), Limits(usd=1.0))
    assert lg.spent("generative").calls == 1


def test_a_settlement_is_dated_with_its_admission(tmp_path, db) -> None:
    times = iter(["2026-12-17T23:59:59+00:00", "2026-12-18T00:00:05+00:00"])
    lg = Ledger(db, lambda: next(times))
    ticket = lg.admit("jev", JEV_MODEL, "t", Charge(1, 100, 0, 0.0), Limits(calls=5))
    lg.settle(ticket, "not_sent", None, Charge(0, 0, 0, 0.0))
    assert ledger(db, "2026-12-17T12:00:00+00:00").spent("jev") == Spent(0, 0, 0, 0.0)
    assert [tuple(r) for r in db.execute("SELECT outcome, calls FROM model_attempts")] == [
        ("not_sent", 0)]


def test_an_unknown_outcome_is_refused(tmp_path, db) -> None:
    lg = ledger(db)
    ticket = lg.admit("jev", JEV_MODEL, "t", Charge(1, 1, 0, 0.0), Limits())
    with pytest.raises(ValueError):
        lg.settle(ticket, "retried", None, None)
    assert [tuple(r) for r in db.execute("SELECT outcome FROM model_attempts")] == [
        ("unsettled",)]
