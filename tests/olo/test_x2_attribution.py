"""Whose failure a failure is, and what failing work may cost (Fable's A57.6, A57.7): cases 277–284,
286–290 and 292.  Case 285 is in test_x2_schedule.py; 291, which A57.7.2 replaced, and 296–305 are in
test_x2_turns.py.

The scheduled worker runs through its entry point against a loopback service.  ``bad`` messages
are ones it never gives a usable answer to.
"""
from __future__ import annotations

import sqlite3

import pytest

from olo import attempts, work
from olo.attempts import DECISION, Work
from olo.health import assess
from olo.models import usage
from olo.models.usage import Ledger
from olo.store import connect
from olo.work import settings
from olo.work.report import failing
from olo.work.settings import REPEAT_BUDGET
from tests.olo.loopback_models import Reply
from tests.olo.test_x2_schedule import BAD, Service, ends, one, shares, spoil
from tests.olo.test_x2_work import LATER
from tests.olo.test_x2_work import w as _worker
from tests.olo.worker_rig import Worker

pytestmark = pytest.mark.not_integration

w = _worker
UNUSABLE = Reply(200, {"choices": []})
REFUSED = Reply(400, {"error": "no"})
DOWN = Reply(500, {"error": "down"})


def bad(count: int, day: int = 6) -> list:
    return [one(f"b{n}", n, BAD, day=day) for n in range(count)]


def last_shares(w: Worker, *names: str) -> set[str]:
    return {shares(w, m)[-1] for m in names}


def of_retries(w: Worker) -> set[str]:
    return {s for s, share, _ in ends(w) if share == "retry"}


def named(w: Worker) -> dict[str, tuple[int, str, bool]]:
    return {f.name.rpartition(":")[2]: (f.attempts, f.cause, f.own)
            for f in w.b.ask(lambda c: failing(c, LATER))}


def attention(w: Worker) -> str:
    from datetime import datetime
    return " / ".join(c.message for c in w.b.ask(
        lambda c: assess(c, now=datetime.fromisoformat(LATER))))


# ══ 278–280, 282: nothing usable, and one usable answer ══════════════════════

@pytest.mark.parametrize("reply", [UNUSABLE, REFUSED], ids=["278 unusable", "279 refused"])
def test_278_279_when_nothing_is_usable_the_job_fails_and_nothing_becomes_a_retry(
        w, reply) -> None:
    w.activated()
    service = Service(w)
    service.bad = lambda text: reply
    mail = [one(f"m{n}", n) for n in range(5)]
    for hour in range(1, 5):
        w.at = f"2024-03-20T0{hour}:00:00+00:00"
        code, said = w.run(*mail)
        mail = []
        assert code == 1 and "gave no usable answer: 3 piece(s)" in said
        assert len(service.forget()) == 3 and w.decisions() == {}
    assert of_retries(w) == set() and {o for *_, o in ends(w)} == {"unanswered"}
    service.bad = lambda text: None
    assert w.run()[0] == 0 and len(w.decisions()) == 5 and of_retries(w) == set()


def test_280_one_unusable_answer_among_usable_ones_is_the_pieces_own(w) -> None:
    w.activated()
    Service(w)
    assert w.run(*bad(1), one("m1", 1, day=8))[0] == 0 and "m1" in w.decisions()
    assert w.run()[0] == 0 and shares(w, "b0") == ["fresh", "retry"]


@pytest.mark.parametrize("day", [5, 8], ids=["earlier mail", "later mail"])
def test_281_a_later_pass_attributes_only_a_failure_of_its_own(w, day) -> None:
    w.activated()
    service = Service(w)
    code, said = w.run(*bad(1))
    assert code == 1 and "1 piece(s)" in said
    # Read by another pass's answer it would be a retry already.
    service.forget()
    assert w.run(one("m1", 1, day=day))[0] == 0
    assert service.forget()[0] == "m1"                     # what never failed goes first (A57.8)
    assert shares(w, "b0") == ["fresh", "fresh"] and "m1" in w.decisions()
    assert w.run()[0] == 0 and last_shares(w, "b0") == {"retry"}


def test_an_answer_in_a_pass_that_did_not_ask_the_piece_says_nothing_of_it(w) -> None:
    w.activated()
    service = Service(w)
    service.bad = lambda text: DOWN
    assert w.run(*(one(f"m{n}", n) for n in range(3)))[0] == 1
    service.bad = lambda text: DOWN if "m0" in text else None
    assert w.b.ask(lambda c: [p.seen.failed for p in work.turns.pieces(c, LATER)]) == [False] * 3
    assert w.run()[0] == 0 and set(w.decisions()) == {"m1", "m2"}
    assert shares(w, "m1") == ["fresh", "fresh"]


def test_282_three_that_never_can_be_answered_stop_no_one_behind_them(w) -> None:
    """And no further mail arrives."""
    w.activated()
    Service(w)
    code, _ = w.run(*bad(3), one("m1", 9, day=8))
    assert code == 1 and w.decisions() == {}
    assert w.run()[0] == 0 and set(w.decisions()) == {"m1"}
    for _ in range(2):
        assert w.run()[0] == 0
    assert last_shares(w, "b0", "b1", "b2") == {"retry"}


# ══ 283, 284, 292: what a retry's failure says ═══════════════════════════════

def test_283_a_retry_with_an_unusable_answer_fails_nothing(w) -> None:
    w.activated()
    service = Service(w)
    spoil(w, *(f"b{n}" for n in range(5)))
    service.forget()
    for n in range(1, 4):
        assert w.run()[0] == 0
        assert len(service.forget()) == 5 and w.health()["stopped"] == []       # nor stops the rest
    assert {o for _, share, o in ends(w) if share == "retry"} == {"failed"}


def test_284_three_retries_without_a_reply_stop_the_asking_and_fail_the_job(w) -> None:
    w.activated()
    service = Service(w)
    spoil(w, *(f"b{n}" for n in range(5)))
    service.bad = lambda text: DOWN
    service.forget()
    code, said = w.run()
    assert code == 1 and "3 piece(s)" in said and len(service.forget()) == 3
    service.bad = lambda text: None
    assert w.run()[0] == 0 and all(f"b{n}" in w.decisions() for n in range(5))


def test_a_refused_key_fails_the_job_though_only_retries_are_left(w) -> None:
    w.activated()
    service = Service(w)
    spoil(w, "b0")
    service.bad = lambda text: Reply(401, {"error": "no"})
    code, said = w.run()
    assert code == 1 and "HTTP 401" in said


def test_292_an_outage_that_begins_in_a_pass_fails_the_next_ones_job(w) -> None:
    w.activated()
    service = Service(w)
    service.bad = lambda text: None if "m0" in text else DOWN
    assert w.run(one("m0", 0, day=5), *(one(f"u{n}", 1 + n) for n in range(4)))[0] == 0
    assert "u3" not in {s for s, *_ in ends(w)} and set(w.decisions()) == {"m0"}
    assert "gave no usable answer" in w.health()["error"]              # said, and no failure
    assert w.run()[0] == 1
    service.bad = lambda text: None
    assert w.run()[0] == 0 and len(w.decisions()) == 5
    assert last_shares(w, "u0", "u1", "u2") == {"retry"}


# ══ 286, 287: outages ════════════════════════════════════════════════════════

def test_286_a_service_back_after_many_passes_attributes_none_of_them(w) -> None:
    w.activated()
    service = Service(w)
    service.bad = lambda text: DOWN
    w.run(*(one(f"m{n}", n) for n in range(6)))
    for hour in range(1, 9):
        w.at = f"2024-03-20T1{hour}:00:00+00:00"
        assert w.run()[0] == 1
    service.bad = lambda text: None
    assert w.run()[0] == 0 and len(w.decisions()) == 6 and of_retries(w) == set()


def test_287_an_answer_earlier_in_the_pass_attributes_its_last_attempt(w) -> None:
    w.activated()
    Service(w)
    assert w.run(one("m1", 1, day=5), *bad(1))[0] == 0
    assert [s for s, *_ in ends(w)] == ["m1", "b0"]
    assert w.run()[0] == 0 and last_shares(w, "b0") == {"retry"}


# ══ 288–290: no fresh mail ═══════════════════════════════════════════════════

def test_288_a_retry_gets_its_turn_among_what_is_not_attributed_and_is_the_witness(w) -> None:
    w.activated()
    service = Service(w)
    spoil(w, "b9")
    service.bad = lambda text: UNUSABLE
    assert w.run(*(one(f"u{n}", 10 + n, day=7) for n in range(3)))[0] == 1
    assert {s for s in of_retries(w)} <= {"b9"}
    service.bad = lambda text: None if "b9" in text else UNUSABLE
    before = len(ends(w))
    assert w.run()[0] == 0 and "b9" in w.decisions()
    failed_here = {s for s, _, o in ends(w)[before:] if o == "unanswered"}
    assert failed_here and w.run()[0] == 0
    assert last_shares(w, *failed_here) == {"retry"}


def test_289_290_nothing_answerable_is_named_each_pass_until_something_is(w) -> None:
    w.activated()
    service = Service(w)
    service.bad = lambda text: REFUSED if BAD in text else None
    mail = bad(5)
    for hour in range(1, 6):
        w.at = f"2024-03-20T0{hour}:00:00+00:00"
        assert w.run(*mail)[0] == 1 and len(service.forget()) == 3
        mail = []
    assert of_retries(w) == set()
    said = named(w)
    assert set(said) == {f"b{n}" for n in range(5)} and sum(n for n, *_ in said.values()) == 15
    assert all("HTTP 400" in cause and not own for _, cause, own in said.values())
    text = attention(w)
    assert all(f"b{n}: its decision failed {said[f'b{n}'][0]} time(s)" in text for n in range(5))
    assert "nothing yet says that the cause is its own" in text
    # 290: one that can be answered arrives.
    before = len(ends(w))
    assert w.run(one("m1", 99, day=9))[0] == 0 and "m1" in w.decisions()
    failed_here = {s for s, _, o in ends(w)[before:] if o == "unanswered"}
    assert failed_here and {m for m, (*_, own) in named(w).items() if own} == failed_here
    w.run()
    assert last_shares(w, *failed_here) == {"retry"}


def test_health_names_what_failed_once_while_no_one_knows_whose_doing_it_is(w) -> None:
    w.activated()
    Service(w)
    w.run(*bad(1))
    assert named(w)["b0"][::2] == (1, False)
    w.run(one("m1", 1, day=8))
    assert named(w) == {}                       # its own now, and not yet failing again and again


# ══ 277: the day's budget (A57.7) ═════════════════════════════════════════════

def test_277_retries_stop_at_their_part_of_the_days_budget(w, monkeypatch) -> None:
    w.activated()
    monkeypatch.setattr(settings, "Ledger", lambda conn: Ledger(conn, lambda: w.at))
    service = Service(w)
    names = [f"b{n}" for n in range(3)]
    spoil(w, *names)
    [(one_costs,)] = w.b.sql("SELECT MAX(cost_usd) FROM model_usage WHERE entry='admitted'")
    limit = 40 * one_costs
    w.configure(generative=w.section("generative", budget_usd_per_day=limit),
                jev=w.section("jev"))

    def spent() -> float:
        return w.b.sql("SELECT COALESCE(SUM(cost_usd),0) FROM model_usage WHERE again=1")[0][0]
    codes = []
    for hour in range(13, 21):                                      # passes all day
        w.at = f"2024-03-20T{hour}:00:00+00:00"
        service.forget()
        codes.append(w.run()[0])
    assert service.forget() == [] and w.health()["repeats_cut"]
    ceiling = REPEAT_BUDGET * limit
    assert ceiling <= spent() < ceiling + one_costs
    assert w.health()["run_status"] == "partial" and codes[-1] == 0
    assert codes[0] == 0
    text = attention(w)
    assert set(named(w)) == set(names) and "the day's budget for work that failed before" in text
    w.at = "2024-03-20T22:00:00+00:00"
    assert w.run(one("m1", 50, day=9))[0] == 0 and "m1" in w.decisions()
    assert service.forget() and not set(service.about) & set(names)
    w.at = "2024-03-21T00:30:00+00:00"                              # a new day
    service.forget()
    w.run()
    assert set(service.forget()) == set(names)


# ══ What the record keeps ════════════════════════════════════════════════════

class Killed(BaseException):
    """The process ended here."""


def test_a_piece_is_no_witness_of_itself(w) -> None:
    """Answered on one basis and failing on the next in one pass, with no other piece answered."""
    def go(c) -> list[bool]:
        def one_of(subject: str, basis: str, usable: bool) -> attempts.Record:
            of = Work(DECISION, "s", subject, basis)
            attempts.end(c, attempts.begin(c, of, attempts.FRESH, LATER, "r1"),
                         attempts.ANSWERED if usable else attempts.UNANSWERED, "", LATER, usable)
            return attempts.record(c, Work(DECISION, "s", "a", "y"))
        return [one_of("a", "x", True).failed, one_of("a", "y", False).failed,
                one_of("b", "x", True).failed]
    assert w.b.ask(go) == [False, False, True]


def test_a_pass_that_dies_leaves_what_it_could_not_attribute_as_it_was(w, monkeypatch) -> None:
    """The failure was recorded when it happened; only the attempt in hand never ended."""
    w.activated()
    service = Service(w)
    calls = []

    def answer(text):
        calls.append(text)
        return DOWN
    service.bad = answer
    real = work.run._Pass.decide

    def dies(self, piece, turns):
        if piece.work.subject == "m1":
            self.begin()
            raise Killed
        return real(self, piece, turns)
    monkeypatch.setattr(work.run._Pass, "decide", dies)
    with pytest.raises(Killed):
        w.run(one("m0", 0), one("m1", 1))
    monkeypatch.setattr(work.run._Pass, "decide", real)
    seen = {p.work.subject: (p.seen.failed, p.seen.attempts)
            for p in w.b.ask(lambda c: work.turns.pieces(c, LATER))}
    assert seen == {"m0": (False, 1), "m1": (True, 1)} and len(calls) == 1


def test_what_is_answered_from_kept_answers_shows_nothing_of_the_service(w, monkeypatch) -> None:
    """A decision whose every answer was kept is made while the service is down: what fails in that
    pass is no piece's own for it."""
    from olo.discovery import passes
    w.activated()
    service = Service(w)
    real = passes.apply

    def dies(*args):
        raise Killed
    monkeypatch.setattr(passes, "apply", dies)
    with pytest.raises(Killed):
        w.run(one("m0", 0))
    monkeypatch.setattr(passes, "apply", real)
    service.bad = lambda text: DOWN
    service.forget()
    assert w.run(one("m1", 1))[0] == 1
    assert "m0" in w.decisions() and service.forget() == ["m1"]
    assert w.b.ask(lambda c: [p.seen.failed for p in work.turns.pieces(c, LATER)]) == [False]


def test_a_database_from_before_reads_as_it_did(w) -> None:
    """An attempt recorded with no pass is attributed by no answer."""
    conn = connect(w.b.p.db)
    conn.executescript("""
        DROP TABLE work_attempt_ends; DROP TABLE work_attempts; DROP VIEW model_attempts;
        CREATE TABLE work_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT NOT NULL,
            source TEXT NOT NULL, subject TEXT NOT NULL, basis TEXT NOT NULL, share TEXT NOT NULL,
            at TEXT NOT NULL);
        CREATE TABLE work_attempt_ends (attempt INTEGER PRIMARY KEY, outcome TEXT NOT NULL,
            cause TEXT NOT NULL DEFAULT '', at TEXT NOT NULL);
        INSERT INTO work_attempts VALUES (1,'decision','s','a','x','fresh','t'),
                                         (2,'decision','s','b','x','fresh','t'),
                                         (3,'decision','s','c','x','retry','t'),
                                         (4,'decision','s','d','x','fresh','t');
        INSERT INTO work_attempt_ends VALUES (1,'unanswered','','t'), (2,'answered','','t');
        ALTER TABLE model_usage DROP COLUMN again;""")
    for _ in range(2):
        attempts.adopt(conn)
        usage.adopt(conn)
    seen = attempts.record(conn, Work(DECISION, "s", "a", "x"))
    assert (seen.attempts, seen.failed, seen.unattributed) == (1, False, True)
    assert attempts.fresh_since_repeat(conn) == 1
    ledger = Ledger(conn, lambda: LATER)
    ledger.again = True
    ledger.settle(ledger.admit("generative", "m", "p", usage.Charge(1, 1, 1, 0.5),
                               usage.Limits()), "answered", 200, usage.Charge(1, 1, 1, 0.2))
    assert ledger.on_repeats("generative") == pytest.approx(0.2)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE work_attempts SET run='x'")
    conn.close()
