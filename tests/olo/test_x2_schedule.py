"""What a pass attempts, in what order, and what its result says (Fable's A56–A58): cases 245–252,
259–263, 273–276 and 307.  Whose failure a failure is: test_x2_attribution.py.

The scheduled worker runs through its entry point.  Its time is the test's own: a request, or a
source that hangs, takes as long as the test says.
"""
from __future__ import annotations

from datetime import timedelta
from itertools import pairwise

import pytest

from olo import attempts, work
from olo.health import assess
from olo.models.usage import Charge, Ledger, Limits, OverBudget
from olo.store import connect
from olo.waits import Absent
from olo.work import run as work_run
from olo.work.report import failing
from olo.work.turns import FRESH_PER_RETRY
from tests.olo.activation import use_policy
from tests.olo.loopback_models import JevScript, Reply, payload
from tests.olo.promise_doubles import disagreeing
from tests.olo.test_x2_canonical import A_ID
from tests.olo.test_x2_discovery import email, items
from tests.olo.test_x2_participants import ALICE, BOB, SOURCE
from tests.olo.test_x2_waits import Mailbox
from tests.olo.test_x2_work import LATER, LIST, PLAN, got, says, sent
from tests.olo.test_x2_work import w as _worker
from tests.olo.worker_rig import JEV, Worker

pytestmark = pytest.mark.not_integration

w = _worker
BAD = "UNANSWERABLE"


class Time:
    """The pass's monotonic clock, in seconds; it moves only when told to."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture()
def time_(monkeypatch) -> Time:
    clock = Time()
    monkeypatch.setattr(work_run, "time", clock)
    return clock


class Service:
    """The generative service: *bad* gives a message its own failure, *down* fails everything;
    every request takes *cost* seconds."""

    def __init__(self, w: Worker, clock: Time | None = None, cost: float = 0.0) -> None:
        self.brain, self.clock, self.cost = w.brain, clock, cost
        self.bad = lambda text: Reply(200, {"choices": []}) if BAD in text else None
        #: The message each request was about, in order.
        self.about: list[str] = []
        w.servers["generative"].script = self

    def __call__(self, seen) -> Reply:
        if self.clock:
            self.clock.now += self.cost
        p = payload(seen)
        signal = p.get("context", {}).get("signal", {})
        self.about.append(signal.get("handle", "").rpartition(":")[2])
        return self.bad(signal.get("text", "")) or self.brain(seen)

    def forget(self) -> list[str]:
        seen, self.about = self.about, []
        return seen


def people(n: int):
    """Senders with nothing to do with one another."""
    return f"person{n}@example.com"


def one(msg: str, n: int, word: str = "", day: int = 6):
    """Message *msg* from its own sender; its text starts with its name."""
    return got(msg, frm=people(n), day=day, body=f"{msg} {word} Please reply.", thread=f"t-{msg}")


def spoil(w: Worker, *names: str) -> None:
    """Each of these messages fails in a pass that has usable answers: they are failed work."""
    mail = [one(m, n, BAD) for n, m in enumerate(names)]
    good = [one(f"{m}-", 900 + n) for n, m in enumerate(names)]           # each read just after it
    assert w.run(*mail, *good)[0] == 0
    assert set(names) == {s for s, _, o in ends(w) if o == "unanswered"}


def ends(w: Worker) -> list[tuple]:
    return w.b.sql("SELECT a.subject, a.share, e.outcome FROM work_attempts a LEFT JOIN"
                   " work_attempt_ends e ON e.attempt=a.id WHERE a.task='decision' ORDER BY a.id")


def shares(w: Worker, subject: str) -> list[str]:
    return [share for s, share, _ in ends(w) if s == subject]


def bound(monkeypatch, seconds: float) -> None:
    real = work.run_pass
    monkeypatch.setattr(work, "run_pass", lambda *a, **kw: real(
        *a, **kw, bound=timedelta(seconds=seconds)))


# ── What a job's result says (A56) ────────────────────────────────────────────

def test_245_jev_unavailable_is_no_failure_and_the_operator_is_told_once(w, capsys) -> None:
    w.activated()
    w.jev = JevScript(model=JEV, status=500)
    code, said = w.run(got("m6"))
    assert code == 0 and said.count("Jev has stopped answering") == 1
    assert w.decisions() == {"m6": ["opened"]} and w.health()["jev"] == {"unavailable": 1}
    since = w.health()["jev_silent_since"]
    assert since
    for msg, at in (("m7", "2024-03-20T13:00:00+00:00"), ("m8", "2024-03-20T14:00:00+00:00")):
        w.at = at
        assert w.run(got(msg, day=int(msg[1])))[1] == ""
        assert w.health()["jev_silent_since"] == since
        assert any("Jev has not answered since" in c.message for c in conditions(w))
    assert w.run() == (0, "") and w.health()["jev_silent_since"] == since     # not asked: no news
    w.jev = JevScript(model=JEV)
    assert w.run(got("m9", day=9)) == (0, "") and w.health()["jev_silent_since"] is None
    w.jev = JevScript(model=JEV, status=500)
    assert "Jev has stopped answering" in w.run(got("m10", day=10))[1]        # it begins again


def conditions(w: Worker):
    from olo.store import utc_now
    return w.b.ask(lambda c: assess(c, now=utc_now()))


def test_245_jev_is_not_asked_again_after_a_few_failures_in_a_row(w) -> None:
    w.activated()
    w.jev = JevScript(model=JEV, status=500)
    assert w.run(*(one(f"m{n}", n) for n in range(1, 7)))[0] == 0
    assert len(w.asked("jev")) == 3 and len(w.decisions()) == 6


@pytest.mark.parametrize("status", [500, 401])
def test_246_a_model_down_with_decisions_owed_is_a_failed_job(w, status) -> None:
    w.activated()
    service = Service(w)
    service.bad = lambda text: Reply(status, {"error": "no"})
    code, said = w.run(got("m6"), got("m7", frm=BOB, day=7))
    assert code == 1 and "the generative service gave no usable answer: 2 piece(s)" in said
    assert w.health()["run_status"] == "failed" and w.decisions() == {}


def test_247_a_spent_budget_is_no_failure_and_health_lists_what_is_owed(w) -> None:
    w.activated()
    w.run(got("m5", day=5, frm=BOB))
    # All but a millionth of the day's fifty dollars goes to something else.
    w.b.ask(lambda c: Ledger(c).admit("generative", "m", "p", Charge(
        1, 1, 1, 50 - Ledger(c).spent("generative").usd - 1e-6), Limits(usd=50.0)))
    code, said = w.run(got("m6"), got("m7", frm=people(3), day=7))
    assert code == 0 and "the day's budget is spent" in said
    assert w.health()["run_status"] == "partial" and w.decisions().keys() == {"m5"}
    assert ("m6", "fresh", "unasked") in ends(w) and shares(w, "m7") == []
    [c] = [c.message for c in conditions(w) if "owed a decision" in c.message]
    assert c.startswith("2 message(s)") and "2024-03-06" in c
    w.configure(generative=w.section("generative", budget_usd_per_day=100.0))
    assert w.run() == (0, "") and len(w.decisions()) == 3
    assert shares(w, "m6") == ["fresh", "fresh"]                    # it moved nothing to retry


def test_247_time_run_out_is_no_failure(w, time_, monkeypatch) -> None:
    w.activated()
    Service(w, time_, 10.0)
    bound(monkeypatch, 15)
    code, said = w.run(*(one(f"m{n}", n, day=n) for n in range(5, 10)))
    assert code == 0 and "its time ran out" in said and w.health()["run_status"] == "partial"
    assert set(w.decisions()) == {"m5", "m6"}


def test_285_a_request_no_days_budget_covers_fails_the_job_and_makes_no_retry(w) -> None:
    def admit(c, cap: float):
        ledger = Ledger(c)
        ledger.admit("generative", "m", "p", Charge(1, 1, 1, 0.4), Limits(usd=cap))
    with pytest.raises(OverBudget) as never:
        w.b.ask(lambda c: admit(c, 0.3))
    w.b.ask(lambda c: admit(c, 0.5))
    with pytest.raises(OverBudget) as later:
        w.b.ask(lambda c: admit(c, 0.5))
    assert (never.value.ever, later.value.ever) == (False, True)
    w.activated()
    w.configure(generative=w.section("generative", budget_usd_per_day=1e-9))
    for mail in ((got("m6"), got("m7", frm=BOB, day=7)), ()):
        code, said = w.run(*mail)
        assert code == 1 and "a whole day's generative budget does not cover" in said
        assert w.health()["stopped"] == []             # a day with room left is not "spent"
    assert w.asked() == [] and ends(w) == [("m6", "fresh", "unanswered"),
                                           ("m7", "fresh", "unanswered")] * 2
    w.configure()
    assert w.run() == (0, "") and {share for _, share, _ in ends(w)} == {"fresh"}


def test_248_a_step_that_raises_fails_the_job_and_the_others_ran(w, monkeypatch) -> None:
    w.activated()
    w.run(sent("m6", body=says(LIST, "2024-03-22")))
    w.at = LATER
    monkeypatch.setattr("olo.promises.settle_by_rule", lambda *a: 1 / 0)
    code, said = w.run(got("m7", frm=BOB, day=7))
    assert code == 1 and "rules failed: ZeroDivisionError" in said
    assert "m7" in w.decisions() and len(w.due_signals()) == 1


# ── Shares and fairness (A57) ─────────────────────────────────────────────────

class Hangs:
    """A source that answers nothing, slowly."""

    def __init__(self, clock: Time, cost: float) -> None:
        self.clock, self.cost, self.asked = clock, cost, []

    def content(self, message_id: str):
        self.asked.append(message_id)
        self.clock.now += self.cost
        return Absent("gone")


def waiting_for_content(w: Worker, count: int) -> None:
    """*count* old messages here by their metadata alone, in a mailbox that provides content."""
    w.b.ask(use_policy)
    w.run(*(email(f"o{n}", sent=False, frm=people(50 + n), day=5 + n % 3, thread=f"o{n}")[0]
            for n in range(count)), got("m1", day=5))


def test_249_retrieval_stops_at_its_share_and_the_earliest_fresh_message_is_decided(
        w, time_, monkeypatch) -> None:
    w.activated()
    waiting_for_content(w, 10)
    w.mailbox = Hangs(time_, 100.0)
    bound(monkeypatch, 1200)
    before = set(w.decisions())
    assert w.run(one("m8", 8, day=8), one("m9", 9, day=9))[0] == 0
    assert len(w.mailbox.asked) == 3 and limits(w) == (True, False, False)  # 300 of 1200 s
    assert w.health()["run_status"] == "partial" and RETRIEVAL_LEFT in str(conditions(w))
    assert {"m8", "m9"} <= set(w.decisions()) - before
    # The next pass goes on with those not asked yet.
    w.at = "2024-03-20T13:00:00+00:00"
    w.run()
    assert len(set(w.mailbox.asked)) == 6


def test_a_message_its_source_always_fails_on_does_not_keep_the_others_from_being_asked(w) -> None:
    w.activated()
    waiting_for_content(w, 3)
    w.mailbox = Mailbox(TimeoutError("no answer"))
    for hour in range(13, 16):
        w.at = f"2024-03-20T{hour}:00:00+00:00"
        w.run()
    assert len(w.mailbox.asked) == len(set(w.mailbox.asked)) == 3


def test_250_failing_work_takes_no_more_than_its_share_and_fresh_is_attempted_each_pass(
        w, time_, monkeypatch) -> None:
    w.activated()
    service = Service(w, time_)
    spoil(w, *(f"b{n:02}" for n in range(12)))
    service.cost = 50.0
    bound(monkeypatch, 1000)
    service.forget()
    for n in range(4):
        w.at = f"2024-03-20T1{3 + n}:00:00+00:00"
        assert w.run(one(f"m{n}", 100 + n, day=8))[0] == 0
        asked = service.forget()
        assert f"m{n}" in w.decisions()
        assert sum(a.startswith("b") for a in asked) * 50.0 <= 250.0


def test_273_retries_stop_at_their_ceiling_when_fresh_work_ends_early(
        w, time_, monkeypatch) -> None:
    w.activated()
    service = Service(w, time_)
    spoil(w, *(f"b{n:02}" for n in range(12)))
    service.cost = 50.0
    bound(monkeypatch, 1000)
    service.forget()
    began = time_.now
    assert w.run(one("m1", 100, day=8))[0] == 0 and "m1" in w.decisions()
    assert w.health()["attempts"] == {"fresh": 1, "retry": 5}                 # 250 of 1000 s
    assert time_.now - began == 300.0 and w.health()["stopped"] == []


def limits(w: Worker) -> tuple[bool, bool, bool]:
    """Which limits within the last pass left work unasked: retrieval's, the retries', the day's."""
    found = w.health()
    return found["retrieval_cut"], found["retries_cut"], found["repeats_cut"]


RETRIES_LEFT = "left for the next pass: retries were left at their share of the pass's time"
RETRIEVAL_LEFT = "left for the next pass: retrieval was left at its share of the pass's time"


@pytest.mark.parametrize("count, status", [(8, "partial"), (2, "succeeded")])
def test_307_retries_left_at_their_share_of_the_time_make_the_pass_partial(
        w, time_, monkeypatch, count, status) -> None:
    """There is time for two.  Where there are only two, each was asked and none is left."""
    w.activated()
    service = Service(w, time_)
    spoil(w, *(f"b{n}" for n in range(count)))
    service.cost = 50.0
    bound(monkeypatch, 400)
    service.forget()
    code, said = w.run()
    left = status == "partial"
    assert code == 0 and len(service.forget()) == 2 and w.health()["run_status"] == status
    assert limits(w) == (False, left, False) and w.health()["stopped"] == []
    told = said, w.health()["error"], str(conditions(w))
    assert [RETRIES_LEFT in where for where in told] == [left] * 3


def test_every_limit_that_left_work_is_named_when_the_time_ran_out_too(
        w, time_, monkeypatch) -> None:
    """A56.1: the retries were left at their share before fresh work used the rest."""
    w.activated()
    service = Service(w, time_)
    waiting_for_content(w, 10)
    spoil(w, *(f"b{n}" for n in range(8)))
    w.mailbox, service.cost = Hangs(time_, 50.0), 50.0
    bound(monkeypatch, 400)
    code, said = w.run(*(one(f"m{n:02}", 100 + n, day=8) for n in range(9)))
    assert code == 0 and w.health()["run_status"] == "partial"
    assert limits(w) == (True, True, False) and w.health()["stopped"] == ["its time ran out"]
    for where in (said, str(conditions(w))):
        assert RETRIES_LEFT in where and RETRIEVAL_LEFT in where and "its time ran out" in where


def test_the_retries_share_is_not_named_where_the_time_ran_out_before_it_was_used(
        w, time_, monkeypatch) -> None:
    w.activated()
    service = Service(w, time_)
    spoil(w, "b0", "b1")
    service.cost = 50.0
    bound(monkeypatch, 90)
    w.run(one("m0", 50, day=8))                                    # the turn that was due is taken
    code, said = w.run(one("m1", 51, day=8), one("m2", 52, day=8))
    assert code == 0 and w.health()["attempts"] == {"fresh": 2}
    assert limits(w) == (False, False, False) and RETRIES_LEFT not in said
    assert w.health()["run_status"] == "partial" and w.health()["stopped"] == ["its time ran out"]


def test_274_time_retrieval_leaves_is_fresh_works(w, time_, monkeypatch) -> None:
    w.activated()
    service = Service(w, time_)
    waiting_for_content(w, 1)
    spoil(w, *(f"b{n:02}" for n in range(12)))
    w.mailbox, service.cost = Hangs(time_, 25.0), 50.0
    bound(monkeypatch, 1000)
    assert w.run(*(one(f"m{n:02}", 100 + n, day=8) for n in range(30)))[0] == 0
    assert len(w.mailbox.asked) == 2 and "its time ran out" in w.health()["stopped"]
    done = w.health()["attempts"]          # with a quarter each for the others it would have had 10
    assert done["fresh"] > 10 and done["retry"] <= 5


def test_251_time_spent_in_retrieval_leaves_the_rules_and_the_clock(w, time_, monkeypatch) -> None:
    """One request to the source takes the whole pass."""
    w.activated()
    w.run(sent("m6", body=says(LIST, "2024-03-22")), sent("m7", to=(BOB,), day=7,
                                                          body=says(PLAN, "2024-03-22")))
    w.b.ask(use_policy)
    w.run(email("o1", sent=False, frm=people(9), day=5, thread="o1")[0])
    w.mailbox, w.at = Hangs(time_, 5000.0), LATER
    assert w.run(disagreeing("m6", (ALICE,), 6))[0] == 0
    assert len(w.mailbox.asked) == 1 and "its time ran out" in w.health()["stopped"]
    assert w.b.states(A_ID) == [(LIST, "retracted")] and len(w.due_signals()) == 1


def test_259_and_275_every_failed_signal_is_retried_before_any_is_retried_twice(
        w, time_, monkeypatch) -> None:
    """No fresh work arrives in any of these passes."""
    w.activated()
    service = Service(w, time_)
    names = [f"b{n:02}" for n in range(12)]
    spoil(w, *names)
    service.cost = 50.0
    bound(monkeypatch, 1000)                                       # five retries a pass
    retried: list[str] = []
    for n in range(5):
        w.at = f"2024-03-2{1 + n}T00:00:00+00:00" if n != 2 else "2024-03-19T00:00:00+00:00"
        service.forget()                                           # and the clock steps back once
        w.run()
        assert len(service.about) == 5
        retried += service.about
    for n in range(0, 24, 12):
        assert sorted(retried[n:n + 12]) == names


def test_260_new_mail_in_every_pass_does_not_stop_a_failed_signal_from_being_retried(
        w, time_, monkeypatch) -> None:
    """Even where a pass has time for one attempt."""
    w.activated()
    service = Service(w, time_)
    spoil(w, "b0")
    service.cost = 50.0
    bound(monkeypatch, 40)
    for n in range(1, 9):
        w.at = f"2024-03-20T1{n}:00:00+00:00"
        w.run(one(f"m{n}", n, day=7))
    order = [(s, share) for s, share, _ in ends(w)]
    retries = [n for n, (s, share) in enumerate(order) if share == "retry"]
    assert {order[n][0] for n in retries} == {"b0"} and len(retries) >= 2
    assert all(b - a <= FRESH_PER_RETRY + 1 for a, b in pairwise(retries))
    assert len([m for m in w.decisions() if m.startswith("m")]) >= 5


def test_261_a_service_down_is_not_asked_on_and_moves_nothing_to_retry(w) -> None:
    w.activated()
    w.run(sent("p6", body=says(LIST, "2024-03-22")), sent("p7", to=(BOB,), day=7,
                                                          body=says(PLAN, "2024-03-22")))
    w.brain.down, w.at = True, LATER
    w.asked()
    code, _ = w.run(disagreeing("p6", (ALICE,), 6), *(one(f"m{n}", n, day=8) for n in range(9)))
    assert code == 1 and len(w.asked()) == 3
    assert w.b.states(A_ID) == [(LIST, "retracted")] and len(w.due_signals()) == 1
    for hour in range(1, 6):
        w.at = f"2024-04-01T0{hour}:00:00+00:00"
        assert w.run()[0] == 1 and len(w.asked()) == 3
    assert {o for _, _, o in ends(w)[2:]} == {"unanswered"}
    assert {s for _, s, _ in ends(w)} == {"fresh"}
    w.brain.down = False
    assert w.run()[0] == 0 and {s for _, s, _ in ends(w)} == {"fresh"}
    assert all(f"m{n}" in w.decisions() for n in range(9))


def test_messages_no_service_ever_answers_are_told_from_an_outage(w) -> None:
    """More of them than a pass bears in a row, all earlier than the rest: the rest are decided,
    and each comes to be known as failing on its own."""
    w.activated()
    service = Service(w)
    service.bad = lambda text: Reply(500, {}) if BAD in text else None
    w.run(*(one(f"b{n}", n, BAD, day=5) for n in range(5)),
          *(one(f"m{n}", 20 + n, day=8) for n in range(8)))
    for hour in range(13, 17):
        w.at = f"2024-03-20T{hour}:00:00+00:00"
        w.run(one(f"n{hour}", hour, day=9))
    assert {m for m in w.decisions() if m[0] in "mn"} == {
        *(f"m{n}" for n in range(8)), *(f"n{h}" for h in range(13, 17))}
    assert all("retry" in shares(w, f"b{n}") for n in range(5))


def test_an_attempt_whose_process_died_is_tried_after_the_rest(w) -> None:
    """What kills the pass that reads it stops no one else."""
    class Killed(BaseException):
        pass
    w.activated()
    real = work_run.renew_lease
    conn = connect(w.b.p.db)
    try:
        w.unconfigure()
        w.run(one("m5", 1, day=5), one("m6", 2, day=6))
        w.configure()

        def dies(_):
            raise Killed
        done = work.configured(conn)
        judge = type("J", (), {"shared": lambda self, r: dies(r), "participant": None,
                               "select": None})()
        with pytest.raises(Killed):
            work.run_pass(conn, "t", work.Models(judge=judge))
        assert done.judge is not None and real is work_run.renew_lease
    finally:
        conn.close()
    assert ends(w) == [("m5", "fresh", None)]
    assert w.run() == (0, "")
    assert [s for s, *_ in ends(w)] == ["m5", "m6", "m5"] and len(w.decisions()) == 2


def test_262_and_276_what_a_failed_signal_holds_is_attempted_once_it_is_settled(w) -> None:
    """All that is left is held behind it: it is retried in every pass."""
    w.activated()
    service = Service(w)
    w.run(sent("m6", body=f"m6 {BAD}. " + says(LIST)), sent("m7", day=7, body="m7 " + says(PLAN)))

    def writers(msg: str) -> int:
        return len(w.b.sql("SELECT 1 FROM work_attempts WHERE task='commitments' AND subject=?",
                           (msg,)))
    assert "m7" in w.decisions() and writers("m7") == 0
    for n in range(1, 4):
        assert w.run()[0] == 0 and shares(w, "m6") == ["fresh", *["retry"] * n]
        assert writers("m7") == 0 and w.b.states(A_ID) == []
    service.bad = lambda text: None
    assert w.run()[0] == 0
    assert writers("m7") == 1 and {s for s, _ in w.b.states(A_ID)} == {LIST, PLAN}


def test_263_health_names_what_keeps_failing_its_attempts_and_what_it_holds(w) -> None:
    w.activated()
    service = Service(w)
    w.run(sent("m6", body=says(LIST, "2024-03-22")))
    w.run(sent("m7", day=7, body=f"m7 {BAD}. " + says(PLAN)), sent("m8", day=8, body="m8 plain"))
    w.at = LATER
    w.run()
    assert not w.b.ask(lambda c: failing(c, LATER))
    w.run()
    [found] = w.b.ask(lambda c: failing(c, LATER))
    assert (found.name, found.task, found.attempts) == (f"{SOURCE}:m7", "decision", 3)
    assert (found.messages, found.commitments) == (0, 1) or found.messages == 1
    assert w.due_signals() == []
    [said] = [c.message for c in conditions(w) if "keep failing" in c.message]
    assert f"{SOURCE}:m7: its decision failed 3 time(s)" in said and "commitment(s) past due" in said
    service.bad = lambda text: None
    w.run()
    assert not w.b.ask(lambda c: failing(c, LATER)) and len(w.due_signals()) == 1


def test_a_changed_basis_is_fresh_work_again(w) -> None:
    md, ct = email("m6", sent=False, frm=ALICE, day=6, body=f"m6 {BAD}")
    w.activated()
    service = Service(w)
    service.bad = lambda text: None if service.about[-1] == "m5" else Reply(200, {"choices": []})
    w.run(md, email("m5", sent=False, frm=BOB, day=5, thread="t5")[0])
    w.run()
    assert shares(w, "m6") == ["fresh", "retry"]
    service.bad = lambda text: None
    w.run(ct)
    assert shares(w, "m6") == ["fresh", "retry", "fresh"] and items(w.b.p) == 2


def test_the_record_is_never_edited(w) -> None:
    import sqlite3
    w.activated().run(got("m6"))
    for sql in ("UPDATE work_attempts SET share='retry'", "DELETE FROM work_attempts",
                "UPDATE work_attempt_ends SET outcome='failed'", "DELETE FROM work_attempt_ends"):
        with pytest.raises(sqlite3.IntegrityError):
            w.b.sql(sql)
    assert w.b.ask(attempts.fresh_since_repeat) == 1


# ── Withheld at reading, whatever projection has done (A58) ───────────────────

def test_252_a_commitment_the_pass_retracted_is_returned_by_no_reader(w, monkeypatch) -> None:
    """The bank still holds the copy the outbox confirmed, and the pass projects nothing."""
    from olo.discovery.candidates import gather
    from olo.memory.business_commitments import commitments_of, due_commitments
    from olo.memory.recall import _counterparty_label, _Registry
    w.activated()
    w.run(sent("m6", body="Hello. " + says(LIST, "2024-03-22")),
          got("m7", day=7, thread="t9"))
    [(cid,)] = w.b.sql("SELECT id FROM business_commitments")
    doc = f"bc:{cid}"
    copy = w.b.ask(lambda c: _Registry(c, "bank").current(doc))
    monkeypatch.setattr("olo.hindsight_replace.confirmed_renderings", lambda c, bank: {doc: copy})

    def read(c) -> tuple:
        return (_counterparty_label(_Registry(c, "bank"), doc, A_ID),
                LIST in str(gather(c, SOURCE, "m7", LATER)),
                any(d.commitment_id == cid for d in due_commitments(c, LATER)),
                [v.status for v in commitments_of(c, A_ID)])
    assert w.b.ask(read) == ("derived", True, True, ["open"])
    assert w.run(disagreeing("m6", (ALICE,), 6))[0] == 0
    assert w.b.ask(read) == (None, False, False, ["retracted"])
