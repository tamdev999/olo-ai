"""Failures judged within one kind of work, what a spent repeat budget slows, and whose turn it is in
one pass after another (Fable's A57.6.6, A57.7.1–A57.7.4, A57.8): cases 296–305
and 308.

The scheduled worker runs through its entry point against a loopback service that fails each kind of
work separately.
"""
from __future__ import annotations

import pytest

from olo.attempts import COMMITMENTS, DECISION, STATEMENT, Record, Work
from olo.models.usage import Charge, Ledger, Limits
from olo.store import purge_content
from olo.work import run as work_run
from olo.work import settings
from olo.work.settings import REPEAT_BUDGET
from olo.work.turns import FRESH_PER_RETRY, Kinds, Piece, Turns
from tests.olo.loopback_models import Reply, payload
from tests.olo.test_x2_attribution import DOWN, UNUSABLE, named
from tests.olo.test_x2_discovery import email
from tests.olo.test_x2_participants import SOURCE
from tests.olo.test_x2_schedule import BAD, Service, Time, bound, one, people, shares, spoil
from tests.olo.test_x2_schedule import time_ as _time
from tests.olo.test_x2_work import LIST, PLAN, got, says, sent
from tests.olo.test_x2_work import w as _worker
from tests.olo.worker_rig import Worker

pytestmark = pytest.mark.not_integration

w, time_ = _worker, _time


def kind_of(p: dict) -> str:
    return (COMMITMENTS if "parties" in p or "commitments" in p else
            STATEMENT if "signals" in p else DECISION)


class ByKind(Service):
    """*fails*: what each kind of work gets for a message's text instead of an answer (None: its
    answer)."""

    def __init__(self, w: Worker, clock: Time | None = None, cost: float = 0.0, **fails) -> None:
        super().__init__(w, clock, cost)
        self.bad = lambda text: None
        self.fails = fails

    def __call__(self, seen) -> Reply:
        p = payload(seen)
        fails = self.fails.get(kind_of(p))
        text = p.get("context", {}).get("signal", {}).get("text", "")
        self.bad = lambda _: fails(text) if fails else None
        return super().__call__(seen)


def unusable(text: str) -> Reply:
    return UNUSABLE


def is_bad(text: str) -> Reply | None:
    return UNUSABLE if BAD in text else None


def down(text: str) -> Reply:
    return DOWN


def promised(msg: str, n: int, day: int = 6, word: str = ""):
    """The business promises something to someone with nothing to do with anyone else."""
    return sent(msg, to=(people(n),), day=day, body=f"{msg} {word} " + says(LIST),
                thread=f"t-{msg}")


def log(w: Worker, after: int = 0) -> list[tuple[str, str, str, str]]:
    """Every attempt since the first *after*: its kind, message, share and end."""
    return w.b.sql("SELECT a.task, a.subject, a.share, e.outcome FROM work_attempts a LEFT JOIN"
                   " work_attempt_ends e ON e.attempt=a.id ORDER BY a.id")[after:]


def of(kind: str, attempts: list[tuple]) -> list[str]:
    return [subject for task, subject, *_ in attempts if task == kind]


# ══ 296–298: one kind says nothing of another (A57.6.6) ══════════════════════

def test_296_a_fault_of_commitments_alone_stops_only_them_and_fails_the_job(w) -> None:
    w.activated()
    ByKind(w, commitments=unusable)
    mail = [promised(f"p{n}", n) for n in range(5)] + [one("m1", 50, day=8)]
    for _ in range(3):
        before = len(log(w))
        code, said = w.run(*mail)
        mail = []
        assert code == 1 and "3 piece(s) of work left owed (commitments: " in said
        assert len(of(COMMITMENTS, log(w, before))) == 3
    assert set(w.decisions()) == {*(f"p{n}" for n in range(5)), "m1"}
    kinds = [task for task, *_ in log(w)[:9]]
    assert DECISION in kinds[kinds.index(COMMITMENTS):][5:]          # it went on deciding
    assert {share for _, _, share, _ in log(w)} == {"fresh"}
    ByKind(w)
    assert w.run()[0] == 0 and {share for _, _, share, _ in log(w)} == {"fresh"}
    assert w.b.sql("SELECT COUNT(DISTINCT canonical_id) FROM commitment_outcomes") == [(5,)]


def test_297_a_messages_own_decision_attributes_nothing_of_its_commitments(w) -> None:
    w.activated()
    ByKind(w, commitments=is_bad)
    code, said = w.run(promised("p0", 0, word=BAD))
    assert code == 1 and "p0" in w.decisions() and "1 piece(s)" in said
    assert named(w)["p0"][::2] == (1, False)
    assert w.run(promised("p1", 1, day=7))[0] == 0                   # another's are answered
    assert w.run()[0] == 0
    assert [(m, share) for task, m, share, _ in log(w) if task == COMMITMENTS and m == "p0"] == [
        ("p0", "fresh"), ("p0", "fresh"), ("p0", "retry")]


def test_a_pieces_own_answer_on_an_earlier_basis_excuses_no_failure(w, monkeypatch) -> None:
    """m0 is decided, its text arrives in the same pass, and the new decision fails: it is alone in
    its kind."""
    w.activated()
    service = ByKind(w)
    md, ct = email("m0", sent=False, frm=people(9), cc=(people(8),), day=6, metadata_cc=())
    w.brain._triage.answer = lambda kind, p: (                      # so no item keeps it
        {"work": "no_work", "statement": ""} if kind == "shared" else None)
    real, texts = work_run._Pass.due, [ct]

    def arrives(self) -> bool:
        if texts:
            w.b.receive(texts.pop())
            service.fails = {DECISION: unusable}
            return True
        return real(self)
    monkeypatch.setattr(work_run._Pass, "due", arrives)
    code, said = w.run(md)
    assert code == 1 and "1 piece(s) of work left owed (decision: " in said
    assert [end for *_, end in log(w)] == ["answered", "unanswered"]


def test_a_usable_answer_ends_a_run_of_failures(w) -> None:
    w.activated()
    ByKind(w, decision=is_bad)
    mail = [one(m, n, BAD if m[0] == "b" else "", day=5 + n)
            for n, m in enumerate(("b0", "b1", "m0", "b2", "b3"))]
    assert w.run(*mail)[0] == 0 and w.health()["stopped"] == []
    assert of(DECISION, log(w)) == ["b0", "b1", "m0", "b2", "b3"]


def test_an_error_in_olos_code_is_the_pieces_own_at_once(w, monkeypatch) -> None:
    w.activated()
    ByKind(w)
    real = work_run._Pass.decide

    def breaks(self, piece, turns):
        self.begin()
        raise RuntimeError("broken")
    monkeypatch.setattr(work_run._Pass, "decide", breaks)
    assert w.run(one("m0", 0))[0] == 1
    monkeypatch.setattr(work_run._Pass, "decide", real)
    assert w.run()[0] == 0 and shares(w, "m0") == ["fresh", "retry"]


def owed_of_every_kind(w: Worker) -> None:
    """Four statements a purge left owed, and the commitments of four messages."""
    ByKind(w)
    assert w.run(*(one(f"s{n}", 10 + n) for n in range(4)))[0] == 0
    w.b.ask(lambda c: purge_content(SOURCE, c))
    ByKind(w, statement=down, commitments=down)
    w.run(*(got(f"r{n}", frm=people(10 + n), day=7, body=f"r{n} About the crate.",
                thread=f"t-s{n}") for n in range(4)), *(promised(f"p{n}", n) for n in range(4)))


def test_298_a_service_that_is_down_is_asked_three_times_for_each_kind(w) -> None:
    w.activated()
    owed_of_every_kind(w)
    before = len(log(w))
    service = ByKind(w, statement=down, commitments=down, decision=down)
    code, said = w.run(*(one(f"m{n}", 30 + n, day=8) for n in range(5)))
    asked = log(w, before)
    assert {k: len(of(k, asked)) for k in (STATEMENT, COMMITMENTS, DECISION)} == {
        STATEMENT: 3, COMMITMENTS: 3, DECISION: 3}
    assert code == 1 and "9 piece(s)" in said and len(service.about) == 9
    ByKind(w)
    assert w.run()[0] == 0 and {share for *_, share, _ in log(w)} == {"fresh"}
    assert w.health()["restated"] == 4 and all(f"m{n}" in w.decisions() for n in range(5))


# ══ 299–302: past the ceiling of the day's budget (A57.7.1–A57.7.4) ══════════

def spent(w: Worker, only: str = "1=1") -> float:
    return w.b.sql(f"SELECT COALESCE(SUM(cost_usd),0) FROM model_usage WHERE {only}")[0][0]


def on_its_own_day(w: Worker, monkeypatch) -> None:
    """The budget's day is the pass's own."""
    monkeypatch.setattr(settings, "Ledger", lambda conn: Ledger(conn, lambda: w.at))


def budget(w: Worker, requests: int) -> float:
    """A day's budget of *requests* of the dearest seen so far."""
    [(dearest,)] = w.b.sql("SELECT MAX(cost_usd) FROM model_usage WHERE entry='admitted'")
    limit = requests * dearest
    w.configure(generative=w.section("generative", budget_usd_per_day=limit), jev=w.section("jev"))
    return limit


def until_cut(w: Worker, limit: float, hours: range = range(1, 12)) -> int:
    """Passes until what failed before is past its ceiling; the hour after."""
    for hour in hours:
        w.at = f"2024-03-21T{hour:02}:00:00+00:00"
        w.run()
        if spent(w, "again=1") >= REPEAT_BUDGET * limit:
            return hour + 1
    raise AssertionError("the ceiling was never reached")


def test_299_what_an_outage_past_the_ceiling_left_is_decided_once_the_service_is_back(
        w, monkeypatch) -> None:
    w.activated()
    on_its_own_day(w, monkeypatch)
    ByKind(w, decision=down)
    names = [f"m{n}" for n in range(6)]
    w.run(*(one(m, n) for n, m in enumerate(names)))
    limit = budget(w, 60)
    hour = until_cut(w, limit)
    for n in range(3):                                              # and the outage goes on
        w.at = f"2024-03-21T{hour + n:02}:00:00+00:00"
        before = len(log(w))
        assert w.run()[0] == 1 and len(log(w, before)) == 1
    ByKind(w)
    w.at = f"2024-03-21T{hour + 3:02}:00:00+00:00"
    assert w.run()[0] == 0 and set(w.decisions()) == set(names)
    assert {share for *_, share, _ in log(w)} == {"fresh"} and spent(w) < 2 * limit


def test_300_past_the_ceiling_a_retry_waits_for_the_next_day(w, monkeypatch) -> None:
    """Also while what is no one's failure is still asked about."""
    w.activated()
    on_its_own_day(w, monkeypatch)
    Service(w)
    spoil(w, "b0")
    assert w.run(one("b1", 7, BAD))[0] == 1
    hour = until_cut(w, budget(w, 40))
    for n in range(4):
        w.at = f"2024-03-21T{hour + n:02}:00:00+00:00"
        before = len(log(w))
        assert w.run()[0] == 1 and w.health()["repeats_cut"]
        assert of(DECISION, log(w, before)) == ["b1"]
    w.at = "2024-03-22T00:30:00+00:00"
    before = len(log(w))
    w.run()
    assert set(of(DECISION, log(w, before))) == {"b0", "b1"}


def test_301_past_the_ceiling_each_pass_asks_once_of_a_kind_and_the_job_fails(
        w, monkeypatch) -> None:
    """It replaces case 291, in which nothing was asked."""
    w.activated()
    on_its_own_day(w, monkeypatch)
    ByKind(w, commitments=unusable)
    w.run(*(promised(f"p{n}", 20 + n) for n in range(3)))
    service = ByKind(w, commitments=unusable, decision=unusable)
    names = [f"b{n}" for n in range(3)]
    assert w.run(*(one(m, n) for n, m in enumerate(names)))[0] == 1
    hour = until_cut(w, budget(w, 60))
    asked = []
    for n in range(6):
        w.at = f"2024-03-21T{hour + n:02}:00:00+00:00"
        before = len(log(w))
        code, said = w.run()
        assert code == 1 and "gave no usable answer: 2 piece(s)" in said
        assert w.health()["repeats_cut"] and w.health()["run_status"] == "failed"
        assert sorted(task for task, *_ in log(w, before)) == [COMMITMENTS, DECISION]
        asked += of(DECISION, log(w, before))
    assert sorted(asked[:3]) == sorted(asked[3:]) == names          # least recently asked first
    assert {share for *_, share, _ in log(w)} == {"fresh"} and set(names) <= set(named(w))
    # A message that can be answered comes: the others are each asked once more, and known.
    service.fails[DECISION] = lambda text: None if "n1" in text else UNUSABLE
    before = len(log(w))
    w.run(one("n1", 60, day=9))
    again = of(DECISION, log(w, before))
    assert again[0] == "n1" and sorted(again[1:]) == names
    before = len(log(w))
    w.run()
    assert of(DECISION, log(w, before)) == []                       # retries now, past the ceiling


def test_308_a_turn_due_past_the_ceiling_asks_one_failed_piece_then_what_never_failed(
        w, monkeypatch) -> None:
    w.activated()
    on_its_own_day(w, monkeypatch)
    ByKind(w, decision=down)
    w.run(*(one(f"u{n}", n) for n in range(3)))
    hour = until_cut(w, budget(w, 60))

    def asked(*mail) -> list[str]:
        nonlocal hour
        w.at, before = f"2024-03-21T{hour:02}:00:00+00:00", len(log(w))
        hour += 1
        assert w.run(*mail)[0] == 1 and w.health()["repeats_cut"]
        return of(DECISION, log(w, before))
    # No turn is due: what never failed is asked, and three of it end the asking.
    assert asked(*(one(f"n{n}", 10 + n, day=7) for n in range(4))) == ["n0", "n1", "n2"]
    last = {subject: n for n, subject in enumerate(of(DECISION, log(w)))}
    oldest = min((m for m in last if m[0] == "u"), key=last.get)
    # Now one is due, and n3 was never asked.
    assert asked() == [oldest, "n3"]
    assert w.decisions() == {} and {share for *_, share, _ in log(w)} == {"fresh"}


def two_retries(w: Worker, monkeypatch) -> tuple[float, float]:
    """The commitments of p0, which take two requests since Alice was promised something before, and
    those of p1 after it: a day's budget, and the dearest request."""
    w.activated()
    on_its_own_day(w, monkeypatch)
    ByKind(w, commitments=is_bad)
    w.run(sent("m5", day=5, body=says(LIST), thread="t5"))
    assert w.run(sent("p0", day=6, body=f"p0 {BAD} " + says(PLAN), thread="t6"),
                 promised("p1", 1, day=7, word=BAD), promised("p2", 2, day=8))[0] == 0
    assert set(named(w)) == set()                                   # both are retries now
    w.at = "2024-03-21T01:00:00+00:00"
    limit = budget(w, 40)
    return limit, limit / 40


TODAY = "service='generative' AND day='2024-03-21'"


def charge(w: Worker, usd: float, again: bool = False) -> None:
    def go(c) -> None:
        ledger = Ledger(c, lambda: w.at)
        ledger.again = again
        ledger.admit("generative", "m", "p", Charge(1, 1, 1, usd), Limits())
    w.b.ask(go)


def test_302_a_piece_begun_under_the_ceiling_is_finished_and_no_other_is_begun(
        w, monkeypatch) -> None:
    limit, _ = two_retries(w, monkeypatch)
    charge(w, REPEAT_BUDGET * limit - 1e-9, again=True)             # a hair of the ceiling is left
    service = ByKind(w)
    assert w.run()[0] == 0 and service.about == ["p0", "p0"]
    assert w.b.outcomes("p0") and not w.b.outcomes("p1") and w.health()["repeats_cut"]
    assert spent(w, f"{TODAY} AND again=1") > REPEAT_BUDGET * limit and spent(w, TODAY) < limit


def test_302_a_piece_begun_never_passes_the_days_budget(w, monkeypatch) -> None:
    """There is room for its first request alone, and the service does not say what that cost."""
    limit, dearest = two_retries(w, monkeypatch)
    charge(w, limit - 1.1 * dearest)
    service = ByKind(w)

    def unpriced(seen) -> Reply:
        said = service(seen)
        said.body.pop("usage", None)
        return said
    w.servers["generative"].script = unpriced
    assert w.run()[0] == 0 and w.health()["stopped"] == ["the day's budget is spent"]
    assert service.about == ["p0"] and not w.b.outcomes("p0")
    total = 0.0                                                     # at every request
    for (cost,) in w.b.sql(f"SELECT cost_usd FROM model_usage WHERE {TODAY} ORDER BY id"):
        total += cost
        assert total <= limit + 1e-12


def three_retries(w: Worker, time_: Time, monkeypatch) -> tuple[ByKind, float]:
    """b0, b1 and b2 on a new day, a turn of theirs being due, and the day's budget: every request
    takes 50 seconds, and the service does not say what it cost."""
    w.activated()
    on_its_own_day(w, monkeypatch)
    service = ByKind(w, time_, decision=is_bad)
    spoil(w, "b0", "b1", "b2")
    limit, service.cost, w.at = budget(w, 40), 50.0, "2024-03-21T01:00:00+00:00"
    return service, limit


def named_limits(w: Worker) -> tuple[bool, bool, list[str]]:
    found = w.health()
    assert found["run_status"] == "partial"
    return found["retries_cut"], found["repeats_cut"], found["stopped"]


def test_past_the_days_ceiling_that_is_named_and_not_the_share_of_the_time(
        w, time_, monkeypatch) -> None:
    """A56.1: the next pass has time for the retries, and will not ask them either."""
    _, limit = three_retries(w, time_, monkeypatch)
    charge(w, REPEAT_BUDGET * limit - 1e-9, again=True)
    bound(monkeypatch, 100)                                        # the first retry takes the share
    before = len(log(w))
    assert w.run()[0] == 0 and len(log(w, before)) == 1
    assert named_limits(w) == (False, True, [])


def test_the_days_ceiling_is_named_though_the_time_ran_out(w, time_, monkeypatch) -> None:
    _, limit = three_retries(w, time_, monkeypatch)
    charge(w, REPEAT_BUDGET * limit, again=True)
    bound(monkeypatch, 90)
    assert w.run(*(one(f"m{n}", 50 + n, day=8) for n in range(4)))[0] == 0
    assert named_limits(w) == (False, True, ["its time ran out"])


def test_with_the_days_budget_spent_that_alone_is_named(w, time_, monkeypatch) -> None:
    service, limit = three_retries(w, time_, monkeypatch)
    charge(w, limit - 1.1 * limit / 40)                            # room for one request

    def unpriced(seen) -> Reply:
        said = service(seen)
        said.body.pop("usage", None)
        return said
    w.servers["generative"].script = unpriced
    bound(monkeypatch, 190)
    before = len(log(w))
    assert w.run(one("m0", 50, day=8))[0] == 0
    assert of(DECISION, log(w, before)) == ["b0", "m0"] and w.health()["attempts"] == {"retry": 1}
    assert named_limits(w) == (False, False, ["the day's budget is spent"])


# ══ 303–305: whose turn it is, pass after pass (A57.8) ═══════════════════════

def one_attempt_a_pass(w: Worker, clock: Time, monkeypatch, **fails) -> ByKind:
    bound(monkeypatch, 40)
    return ByKind(w, clock, 50.0, **fails)


def test_303_new_mail_is_decided_in_three_passes_of_four(w, time_, monkeypatch) -> None:
    w.activated()
    one_attempt_a_pass(w, time_, monkeypatch, decision=is_bad)
    mail = [one("b0", 0, BAD), *(one(f"m{n:02}", 1 + n, day=8) for n in range(12))]
    failed = []
    for n in range(1, 14):
        w.at = f"2024-03-20T{n:02}:00:00+00:00"
        failed.append(w.run(*mail)[0])
        mail = []
        assert len(log(w)) == n
    order = of(DECISION, log(w))
    assert [n for n, m in enumerate(order) if m == "b0"] == [0, 3, 7, 11]
    assert [n for n, code in enumerate(failed) if code] == [0, 3, 7, 11]
    assert [m for m in order if m != "b0"] == [f"m{n:02}" for n in range(9)]
    assert len(w.decisions()) == 9 and set(shares(w, "b0")) == {"fresh"}
    assert named(w)["b0"][::2] == (4, False)


@pytest.mark.parametrize("asked_before", [True, False], ids=["failed before", "both new"])
def test_304_the_answerable_one_is_not_kept_waiting(w, time_, monkeypatch, asked_before) -> None:
    """Where neither was ever asked, the earliest is asked first and the other in the next pass."""
    w.activated()
    one_attempt_a_pass(w, time_, monkeypatch, decision=is_bad)
    if asked_before:
        assert w.run(one("b0", 0, BAD))[0] == 1
        assert w.run(one("m1", 1, day=8))[0] == 0
    else:
        assert w.run(one("b0", 0, BAD), one("m1", 1, day=8))[0] == 1
        assert w.run()[0] == 0
    assert set(w.decisions()) == {"m1"} and of(DECISION, log(w)) == ["b0", "m1"]


def test_305_what_never_failed_goes_first_then_the_rest_by_message_time(
        w, time_, monkeypatch) -> None:
    w.activated()
    service = one_attempt_a_pass(w, time_, monkeypatch, decision=unusable)
    assert w.run(one("late", 1, BAD, day=7))[0] == 1               # the later one was asked first
    assert w.run(one("early", 2, day=6))[0] == 1
    service.fails, service.cost = {DECISION: is_bad}, 0.0
    before = len(log(w))
    assert w.run(one("new", 3, day=9))[0] == 0
    assert of(DECISION, log(w, before)) == ["new", "early", "late"]
    assert set(w.decisions()) == {"new", "early"}
    assert w.run()[0] == 0 and shares(w, "late") == ["fresh", "fresh", "retry"]


def test_what_is_no_ones_failure_is_asked_though_retries_have_used_their_time(
        w, time_, monkeypatch) -> None:
    w.activated()
    service = Service(w, time_)
    spoil(w, "b0", "b1")
    assert w.run(one("u0", 7, BAD))[0] == 1
    service.cost = 300.0
    bound(monkeypatch, 1000)                                       # retries may take 250
    before = len(log(w))
    w.run()
    asked = of(DECISION, log(w, before))
    assert len(asked) == 2 and asked[1] == "u0"


# ══ The rule itself ══════════════════════════════════════════════════════════

def piece(name: str, at: int, seen: Record = Record(), kind: str = DECISION,
          by_rule: bool = False) -> Piece:
    return Piece(Work(kind, "s", name), (str(at), "s", name, 1), by_rule, seen)


def order(left: list[Piece], kinds: Kinds, since: int = 0, **may) -> list[str]:
    """Every turn there is, were nothing learned on the way."""
    turns = Turns(sorted(left, key=lambda p: p.order), since, kinds)
    out = []
    while (turn := turns.next(**{"may_ask": True, "may_retry": True, "covered": True,
                                 **may})) is not None:
        turns.attempted(turn)
        out.append(turn.piece.work.subject)
    return out


NO_ONES, OWN = Record(1, 5, False, "x"), Record(1, 3, True, "x")


def test_one_turn_in_four_is_what_failed_befores_whosever_failure_it_was() -> None:
    fresh = [piece(f"f{n}", 10 + n) for n in range(7)]
    old = [piece("u", 1, NO_ONES), piece("r", 2, OWN)]
    assert order([*fresh, *old], Kinds()) == [
        "f0", "f1", "f2", "r", "f3", "f4", "f5", "u", "f6"]
    assert order([*fresh[:1], *old], Kinds(), since=FRESH_PER_RETRY) == ["r", "f0", "u"]
    answered = Kinds(answered={DECISION})
    assert order([*fresh[:4], *old], answered) == ["u", "f0", "f1", "r", "f2", "f3"]


def test_an_answer_of_one_kind_frees_nothing_of_another() -> None:
    left = [piece("u", 1, NO_ONES, COMMITMENTS), piece("f", 9)]
    assert order(left, Kinds(answered={DECISION})) == ["f", "u"]
    assert order(left, Kinds(answered={COMMITMENTS})) == ["u", "f"]
    assert order(left, Kinds(silent={COMMITMENTS})) == ["f"]


def test_past_the_ceiling_only_what_shows_or_follows_an_answer_is_asked() -> None:
    left = [piece("u", 1, NO_ONES), piece("r", 2, OWN), piece("rule", 3, by_rule=True)]
    assert order(left, Kinds(), covered=False) == ["rule", "u"]
    assert order(left, Kinds(asked={DECISION}), covered=False) == ["rule"]
    assert order(left, Kinds(asked={DECISION}, answered={DECISION}), covered=False) == ["u", "rule"]
    assert order(left, Kinds(), may_ask=False) == ["rule"]


def test_what_a_limit_holds_is_told_from_what_waits_for_something_else() -> None:
    def said(*left: Piece, **learned) -> tuple[bool, bool]:
        turns = Turns(list(left), 0, Kinds(**learned))
        return turns.retries, turns.repeats
    new, unknown, own = piece("f", 1), piece("u", 2, NO_ONES), piece("r", 3, OWN)
    assert said(new) == (False, False) and said(own) == (True, True)
    assert said(own, silent={DECISION}) == (False, True)
    assert said(unknown) == (False, False)                              # it is the next test
    assert said(unknown, asked={DECISION}) == (False, True)
    assert said(unknown, asked={DECISION}, answered={DECISION}) == (False, False)


def test_a_kind_that_went_silent_is_said_though_another_kind_failed_the_job(w) -> None:
    """The decisions' failures are their own, the commitments' no one's: both are told."""
    w.activated()
    ByKind(w, commitments=unusable, decision=lambda text: None if "p0" in text else UNUSABLE)
    code, _ = w.run(promised("p0", 0, day=5), *(one(f"b{n}", 1 + n) for n in range(4)))
    said = w.health()["error"]
    assert code == 1 and "1 piece(s) of work left owed (commitments: " in said
    assert w.health()["stopped"] == ["the generative service gave no usable answer (decision)"]
    assert "left for the next pass: the generative service gave no usable answer (decision)" in said
