"""The dispatcher's queue, claims and budgets (Fable's A50–A54.1): cases 238–244 and 264–268.

Items come of synthetic messages judged through discovery.  The launcher is a stand-in: it starts
no turn, and says what a launch came to.
"""
from __future__ import annotations

import dataclasses
import json
import multiprocessing
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from olo import agent_trigger
from olo.agent_trigger import Settings
from olo.discovery import discover, evidence
from olo.dispatch import NotStarted, Refused, claims, connect_store, dispatch, queue, settle
from olo.dispatch.run import claim, configured
from olo.store import connect
from tests.olo.promise_doubles import Business
from tests.olo.test_x2_boundary import b as _business
from tests.olo.test_x2_canonical import B_ID
from tests.olo.test_x2_discovery import Judge, advance, content, email, item, state
from tests.olo.test_x2_discovery_remediation import merged_into
from tests.olo.test_x2_participants import ALICE, BOB, CAROL, SOURCE, dispute

pytestmark = pytest.mark.not_integration

b = _business
NOW = datetime(2024, 4, 1, 12, tzinfo=UTC)
BOUNDS = Settings(attempts=2, runs_per_day=3, runs_per_tick=5)


class Rated(Judge):
    """Finds work, and triage says how urgent."""

    def __init__(self, level: str = "") -> None:
        super().__init__(confirm=())
        self.level = level

    def shared(self, request):
        said = super().shared(request)
        if not self.level:
            return said
        ev = said.evidence
        triage = dataclasses.replace(ev.triage, answers=(*ev.triage.answers,
                                                         ("urgency", self.level)))
        return dataclasses.replace(said, evidence=dataclasses.replace(ev, triage=triage))


class Launcher:
    """Starts nothing.  *does* maps the n-th launch to what it raises."""

    def __init__(self, **does) -> None:
        self.claims, self.does = [], does

    def __call__(self, made) -> str:
        self.claims.append(made)
        failure = self.does.get(f"n{len(self.claims)}")
        if failure:
            raise failure
        return f"pid {len(self.claims)}"


# ── Dispatchers in processes of their own ─────────────────────────────────────

SPAWN = multiprocessing.get_context("spawn")
KILLED = 9


def _claims_one(db: Path, path: Path, item_id: str, bounds: Settings, gate, said) -> None:
    """One dispatcher among several: waits for the others, then claims."""
    read, own = connect(db), connect_store(path)
    try:
        gate.wait(timeout=20)
        claim(read, own, item_id, 1, bounds, NOW)
        said.put("claimed")
    except Refused as exc:
        said.put(str(exc))
    finally:
        read.close()
        own.close()


def _dies_launching(db: Path, path: Path) -> None:
    """A dispatcher whose process ends at once in the middle of a launch."""
    agent_trigger.refusal = lambda: ""
    agent_trigger.budget_refusal = lambda settings: ""
    agent_trigger.unrestricted = list
    dispatch(connect(db), connect_store(path), BOUNDS, lambda: NOW,
             lambda made: os._exit(KILLED))


@pytest.fixture()
def store(tmp_path):
    conn = connect_store(tmp_path / "dispatcher.db")
    yield conn
    conn.close()


@pytest.fixture(autouse=True)
def allowed(monkeypatch):
    """A profile in which a turn may start."""
    monkeypatch.setattr(agent_trigger, "refusal", lambda: "")
    monkeypatch.setattr(agent_trigger, "budget_refusal", lambda settings: "")
    monkeypatch.setattr(agent_trigger, "unrestricted", list)


def work(b: Business, msg: str = "m7", level: str = "", day: int = 7, frm: str = ALICE) -> str:
    b.receive(content(msg, sent=False, frm=frm, day=day, thread=f"t-{msg}"))
    out = b.ask(lambda c: discover(c, SOURCE, msg, Rated(level), b.now()))
    assert out.status == "decided" and out.item
    return out.item


def by_metadata(b: Business, msg: str = "m6", day: int = 6) -> tuple:
    """An item opened on a message's metadata, and the content that makes it owed again."""
    md, ct = email(msg, sent=False, frm=ALICE, day=day, thread=f"t-{msg}")
    b.receive(md)
    out = b.ask(lambda c: discover(c, SOURCE, msg, Rated(), b.now()))
    assert out.item, out
    return out.item, ct


def queued(b: Business) -> list[str]:
    return [q.item for q in b.ask(queue)]


def run(b: Business, store, launcher=None, settings: Settings = BOUNDS, now: datetime = NOW):
    return b.ask(lambda c: dispatch(c, store, settings, lambda: now, launcher))


def rows(store) -> tuple[list, list]:
    return (store.execute("SELECT item, version, attempt FROM claims ORDER BY id").fetchall(),
            store.execute("SELECT claim, record, outcome FROM claim_records ORDER BY rowid"
                          ).fetchall())


def ledger(b: Business) -> str:
    return b.ask(lambda c: "\n".join(c.iterdump()))


# ── The queue (A50) ───────────────────────────────────────────────────────────

def test_238_the_queue_lists_the_eligible_items_and_each_condition_removes_one(b) -> None:
    undecided, ct = by_metadata(b)
    kept = work(b, "m7", day=7)
    prepared, handed = work(b, "m8", day=8), work(b, "m9", day=9)
    gone = work(b, "m10", day=10)
    assert set(queued(b)) == {kept, undecided, prepared, handed, gone}
    b.receive(ct)
    advance(b.p, prepared, "preparing")
    advance(b.p, handed, "handed_off", reason="a person decides")
    merged_into(b.p, gone, kept)
    assert queued(b) == [kept]


def test_238_a_statement_owed_keeps_it_out(b) -> None:
    md, ct = email("m7", sent=False, frm=ALICE, cc=(CAROL,), day=7, metadata_cc=())
    b.receive(md)
    first = b.ask(lambda c: discover(c, SOURCE, "m7", Rated(), b.now())).item
    assert queued(b) == [first]
    b.receive(ct)
    b.ask(lambda c: discover(c, SOURCE, "m7", Judge(), b.now()))
    assert state(b.p, first).status == "open" and state(b.p, first).statement is None
    assert queued(b) == []


def test_238_an_undetermined_audience_keeps_it_out(b) -> None:
    dispute(b.p, BOB, B_ID)
    b.receive(content("m7", sent=False, frm=BOB, day=7))
    out = b.ask(lambda c: discover(c, SOURCE, "m7", Judge(), b.now()))
    assert out.item is None or out.item not in queued(b)


def test_238_an_unactivated_source_keeps_it_out(tmp_path) -> None:
    """The item stands on a source whose activation is not there to be read."""
    from tests.olo.activation import activate
    b = Business(tmp_path)
    b.ask(lambda c: activate(c, at="2024-03-05T00:00:00+00:00"))
    first = work(b)
    assert queued(b) == [first]

    def without(c):
        c.execute("ATTACH ':memory:' AS none")
        from olo import boundary
        real = boundary.activated
        boundary.activated = lambda conn, source: None
        try:
            return queue(c)
        finally:
            boundary.activated = real
    assert b.ask(without) == []


def test_a_merged_items_undecided_signal_holds_its_survivor(b) -> None:
    kept, _ = by_metadata(b)
    gone, ct = by_metadata(b, "m7", 7)
    merged_into(b.p, gone, kept)
    assert queued(b) == [kept]
    b.receive(ct)
    assert queued(b) == []


def test_239_urgency_orders_it_then_the_opening_and_unscored_is_never_below_scored(b) -> None:
    low, high = work(b, "m6", "low", day=6), work(b, "m7", "high", day=7)
    top, none = work(b, "m8", "immediate", day=8), work(b, "m9", day=9)
    high_later = work(b, "m10", "high", day=10)
    assert queued(b) == [none, top, high, high_later, low]


def test_239_jevs_score_is_used_where_jev_answered(b) -> None:
    from olo.discovery.evidence import (
        ANSWERED,
        Conclusion,
        JevEvidence,
        PassEvidence,
        TriageEvidence,
    )
    first = work(b, "m6", "low", day=6)
    said = PassEvidence(JevEvidence(ANSWERED, "jev", "q", (("urgency", 0.9),)), TriageEvidence(
        (("work", "work"), ("urgency", "low")), "r", "m", "p"), "none",
        (Conclusion("work", True, "triage"),))

    def later(c):
        evidence.write(c, SOURCE, "m6", 99, "opened", "triage", "none", evidence.dumps(
            {"shared": {"evidence": said}}))
        c.commit()
    b.ask(later)
    [q] = b.ask(queue)
    assert (q.item, q.urgency) == (first, 0.9)


# ── Claims (A51, A51.1) ───────────────────────────────────────────────────────

def test_240_reading_and_claiming_write_nothing_to_the_ledger_and_change_no_status(
        b, store) -> None:
    first = work(b)
    before = ledger(b)
    uri = b.p.db.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        ran = dispatch(conn, store, BOUNDS, lambda: NOW, Launcher())
        dispatch(conn, store, BOUNDS, lambda: NOW)
    finally:
        conn.close()
    assert [c.item for c in ran.started] == [first]
    assert ledger(b) == before and state(b.p, first).status == "open"


def test_241_a_second_claim_of_the_same_attempt_is_refused_also_after_a_restart(
        b, store, tmp_path) -> None:
    first = work(b)
    made = b.ask(lambda c: claim(c, store, first, 1, BOUNDS, NOW))
    assert (made.item, made.version, made.attempt) == (first, 1, 1)
    store.close()
    again = connect_store(tmp_path / "dispatcher.db")
    for later in (NOW, NOW + timedelta(days=30)):
        with pytest.raises(Refused, match="claimed already"):
            b.ask(lambda c: claim(c, again, first, 1, BOUNDS, later, attempt=1))
    assert rows(again) == ([(first, 1, 1)], [])
    again.close()


def test_241_the_store_itself_refuses_a_second_and_keeps_every_record(b, store) -> None:
    first = work(b)
    made = b.ask(lambda c: claim(c, store, first, 1, BOUNDS, NOW))
    claims.started(store, made, "pid 1", NOW)
    for sql in ("INSERT INTO claims (item, version, attempt, at) SELECT item, version, attempt,"
                " at FROM claims",
                "UPDATE claims SET attempt=9", "DELETE FROM claims",
                "UPDATE claim_records SET record='not_started'", "DELETE FROM claim_records",
                "INSERT INTO claim_records (claim, record, at) VALUES (1, 'not_started', 'x')"):
        with pytest.raises(sqlite3.IntegrityError):
            store.execute(sql)
    settle(store, made, claims.ENDED, "exit 1", NOW)
    with pytest.raises(sqlite3.IntegrityError):
        settle(store, made, claims.ACCEPTED, "again", NOW)
    assert rows(store)[1] == [(1, "started", ""), (1, "settled", "ended")]


def test_a_claim_alone_never_says_a_turn_started(b, store) -> None:
    made = b.ask(lambda c: claim(c, store, work(b), 1, BOUNDS, NOW))
    with pytest.raises(sqlite3.IntegrityError):
        settle(store, made, claims.ENDED, "no start was recorded", NOW)
    with pytest.raises(ValueError):
        claims.started(store, made, "  ", NOW)
    assert rows(store)[1] == []


def test_242_a_new_version_can_be_claimed_a_stale_one_or_a_merged_item_cannot(b, store) -> None:
    first, second = work(b, "m6", day=6), work(b, "m7", day=7)
    made = b.ask(lambda c: claim(c, store, first, 1, BOUNDS, NOW))
    claims.started(store, made, "pid 1", NOW)
    advance(b.p, first, "preparing", "open")
    current = state(b.p, first).version
    with pytest.raises(Refused, match="not its current one"):
        b.ask(lambda c: claim(c, store, first, 1, BOUNDS, NOW, attempt=None))
    assert b.ask(lambda c: claim(c, store, first, current, BOUNDS, NOW)).attempt == 1
    merged_into(b.p, second, first)
    with pytest.raises(Refused, match="merged"):
        b.ask(lambda c: claim(c, store, second, state(b.p, second).version, BOUNDS, NOW))


# ── Accounting (A51.3) ────────────────────────────────────────────────────────

def test_243_the_daily_ceiling_counts_started_and_unknown_not_a_not_started_one(b, store) -> None:
    items = [work(b, f"m{n}", day=n) for n in range(6, 11)]
    two = dataclasses.replace(BOUNDS, runs_per_day=2)

    def go(n: int, now=NOW):
        return b.ask(lambda c: claim(c, store, items[n], 1, two, now))
    claims.not_started(store, go(0), "no such executable", NOW)
    claims.started(store, go(1), "pid 1", NOW)
    go(2)                                                         # unknown
    with pytest.raises(Refused, match="day's turns"):
        go(3)
    assert claims.spent(store, NOW) == 2
    go(3, NOW + timedelta(hours=24, seconds=1))


def test_244_a_further_attempt_waits_for_proof_that_the_earlier_one_ended(b, store) -> None:
    first = work(b)

    def go():
        return b.ask(lambda c: claim(c, store, first, 1, BOUNDS, NOW))
    one = go()
    with pytest.raises(Refused, match="may be running"):
        go()                                                      # unknown
    claims.started(store, one, "pid 1", NOW)
    with pytest.raises(Refused, match="is running"):
        go()                                                      # unsettled
    settle(store, one, claims.ENDED, "exit 1", NOW)
    two = go()
    assert two.attempt == 2
    claims.started(store, two, "pid 2", NOW)
    settle(store, two, claims.ENDED, "exit 1", NOW)
    with pytest.raises(Refused, match="waits for a person"):
        go()
    said = run(b, store, Launcher())
    assert [q.item for q in said.queue] == [first]                # never open and unlisted
    assert "waits for a person" in said.refused[first]


def test_244_an_accepted_outcome_ends_the_versions_attempts(b, store) -> None:
    first = work(b)
    one = b.ask(lambda c: claim(c, store, first, 1, BOUNDS, NOW))
    claims.started(store, one, "pid 1", NOW)
    settle(store, one, claims.ACCEPTED, "a proposal", NOW)
    with pytest.raises(Refused, match="accepted outcome"):
        b.ask(lambda c: claim(c, store, first, 1, BOUNDS, NOW))


def test_244_an_unknown_attempt_counts_toward_the_ceiling(b, store) -> None:
    first = work(b)
    one = dataclasses.replace(BOUNDS, attempts=1)
    made = b.ask(lambda c: claim(c, store, first, 1, one, NOW))
    assert claims.attempts(store, first, 1) == 1
    claims.started(store, made, "pid 1", NOW)                     # proven, and ended
    settle(store, made, claims.ENDED, "exit 1", NOW)
    with pytest.raises(Refused, match="waits for a person"):
        b.ask(lambda c: claim(c, store, first, 1, one, NOW))


# ── Refusals (A51.2) ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("why", ["profile", "gateway bound", "restriction", "no ceiling"])
def test_264_a_refusal_for_the_profile_leaves_no_record(b, store, monkeypatch, why) -> None:
    first, launcher, settings = work(b), Launcher(), BOUNDS
    if why == "profile":
        monkeypatch.setattr(agent_trigger, "refusal", lambda: "it has no executor")
    elif why == "gateway bound":
        monkeypatch.setattr(agent_trigger, "budget_refusal", lambda s: "no bound")
    elif why == "restriction":
        monkeypatch.setattr(agent_trigger, "unrestricted", lambda: ["terminal"])
    else:
        settings = dataclasses.replace(BOUNDS, attempts=None)
    said = run(b, store, launcher, settings)
    assert said.refused and launcher.claims == [] and rows(store) == ([], [])
    assert claims.spent(store, NOW) == 0 and [q.item for q in said.queue] == [first]


def test_264_a_refusal_for_the_item_or_the_budget_leaves_no_record(b, store) -> None:
    first, ct = by_metadata(b)
    b.receive(ct)
    version = state(b.p, first).version
    with pytest.raises(Refused, match="owed a decision"):
        b.ask(lambda c: claim(c, store, first, version, BOUNDS, NOW))
    with pytest.raises(Refused, match="not its current one"):
        b.ask(lambda c: claim(c, store, first, version + 1, BOUNDS, NOW))
    assert rows(store) == ([], [])
    one = dataclasses.replace(BOUNDS, runs_per_day=1)
    work(b, "m8", day=8), work(b, "m9", day=9)
    said = run(b, store, Launcher(), one)
    assert len(said.started) == 1 and list(said.refused.values()) == [claims.BUDGET]
    assert len(rows(store)[0]) == 1


def test_an_item_that_moves_between_the_listing_and_the_claim_is_refused(b, store) -> None:
    first, second = work(b, "m6", day=6), work(b, "m7", day=7)

    class Moves(Launcher):
        def __call__(self, made):
            advance(b.p, second, "preparing")
            return super().__call__(made)
    said = run(b, store, Moves())
    assert [c.item for c in said.started] == [first] and second in said.refused


# ── The launch (A51.1, A51.2, A54.1) ──────────────────────────────────────────

def test_a_claim_followed_by_started(b, store) -> None:
    first = work(b)
    said = run(b, store, Launcher())
    assert [c.item for c in said.started] == [first]
    assert rows(store) == ([(first, 1, 1)], [(1, "started", "")])


def test_265_a_launch_that_creates_no_process_uses_no_budget_and_no_attempt(b, store) -> None:
    first = work(b)
    said = run(b, store, Launcher(n1=NotStarted("no such executable")))
    assert [c.item for c in said.not_started] == [first] and said.started == ()
    assert rows(store)[1] == [(1, "not_started", "")]
    assert (claims.spent(store, NOW), claims.attempts(store, first, 1)) == (0, 0)
    assert [c.attempt for c in run(b, store, Launcher()).started] == [2]


def test_265_not_started_attempts_never_reach_the_ceiling(b, store) -> None:
    first = work(b)
    for n in range(1, 5):
        said = run(b, store, Launcher(n1=NotStarted("no such executable")))
        assert [c.attempt for c in said.not_started] == [n]
    assert claims.attempts(store, first, 1) == 0


def test_266_a_dispatcher_that_dies_after_the_claim_leaves_it_unknown_and_counted(
        b, store, tmp_path) -> None:
    first = work(b)
    store.close()
    dying = SPAWN.Process(target=_dies_launching, args=(b.p.db, tmp_path / "dispatcher.db"))
    dying.start()
    dying.join(timeout=30)
    assert dying.exitcode == KILLED
    again = connect_store(tmp_path / "dispatcher.db")
    launcher = Launcher()
    for later in (NOW, NOW + timedelta(days=30)):
        said = run(b, again, launcher, now=later)
        assert "may be running" in said.refused[first] and launcher.claims == []
    assert rows(again) == ([(first, 1, 1)], [])
    assert (claims.spent(again, NOW), claims.attempts(again, first, 1)) == (1, 1)
    again.close()


def test_a_launch_that_fails_in_any_other_way_is_unknown(b, store) -> None:
    """Only a launcher that knows no process was created says so."""
    first = work(b)
    with pytest.raises(OSError):
        run(b, store, Launcher(n1=OSError("lost the pipe")))
    assert rows(store) == ([(first, 1, 1)], [])


def test_267_two_dispatchers_at_the_last_unit_of_budget_make_one_claim(b, tmp_path) -> None:
    items = [work(b, "m6", day=6), work(b, "m7", day=7)]
    one = dataclasses.replace(BOUNDS, runs_per_day=1)
    for round_ in range(3):
        path = tmp_path / f"d{round_}.db"
        connect_store(path).close()
        gate, said = SPAWN.Barrier(4), SPAWN.Queue()
        each = [SPAWN.Process(target=_claims_one, args=(
            b.p.db, path, items[n % 2], one, gate, said)) for n in range(4)]
        for process in each:
            process.start()
        for process in each:
            process.join(timeout=30)
        assert [process.exitcode for process in each] == [0] * 4
        answers = [said.get(timeout=5) for _ in each]
        assert answers.count("claimed") == 1, answers
        store = connect_store(path)
        assert len(rows(store)[0]) == 1
        store.close()


def test_268_with_no_launcher_a_run_lists_the_queue_and_changes_nothing(
        b, store, tmp_path, monkeypatch, capsys) -> None:
    """Through the command an operator runs, in a profile that would refuse a turn."""
    import argparse

    from olo.hermes_plugin import cli_dispatch
    first = work(b, level="high")
    b.ask(lambda c: (c.execute("INSERT INTO olo_bindings (name, value, bound_at) VALUES"
                               " ('business_id', 'biz', '2024-01-01')"), c.commit()))
    before = ledger(b)
    assert [q.item for q in run(b, store).queue] == [first] and rows(store) == ([], [])
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr("olo.paths.business_ledger", lambda: b.p.db)
    parser = argparse.ArgumentParser()
    cli_dispatch.register(parser.add_subparsers())
    args = parser.parse_args(["dispatch"])
    args.func(args)
    said = capsys.readouterr().out
    assert said.startswith("Queued: 1 ") and f"{first} v1  urgency 0.67" in said
    assert ledger(b) == before and list(home.rglob("*dispatcher*")) == []


@pytest.mark.parametrize(("given", "ok"), [
    ({"attempts": 3}, True), ({}, True), ({"attempts": 0}, False), ({"tries": 3}, False)])
def test_the_ceiling_is_the_profiles_configuration(tmp_path, monkeypatch, given, ok) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text(json.dumps({"olo": {"dispatch": given}}))
    if ok:
        assert configured().attempts == given.get("attempts")
    else:
        with pytest.raises(ValueError):
            configured()
