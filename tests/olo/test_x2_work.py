"""The scheduled work pass, through the worker's own entry point (``olo.runner.main``): the clock,
the waits, discovery, the commitment writer and restatement, in one run (C20.4, A1, A7, A15, A31, E3).

The rig (``tests/olo/worker_rig.py``) serves both models on loopback and reads them from the
worker's ``config.yaml``.  The boundary is 5 March 2024.
"""
from __future__ import annotations

import threading
from datetime import timedelta

import pytest

from olo import runner, work
from olo.discovery import decision_owed
from olo.discovery.items import blocked
from olo.discovery.wording import CHECK
from olo.promises.requests import FULFILLED
from olo.purges import item_as_read, statement_owed
from olo.store import acquire_run, connect, finish_run, purge_content
from olo.waits import Absent, Found
from olo.waits.records import waits
from olo.work import run as work_run
from olo.work.settings import models_from
from tests.olo.activation import use_policy
from tests.olo.loopback_models import JevScript
from tests.olo.promise_doubles import disagreeing
from tests.olo.test_x2_canonical import A_ID, B_ID
from tests.olo.test_x2_discovery import advance, content, email, item, items, state
from tests.olo.test_x2_participants import ALICE, BOB, CAROL, OWNER, SOURCE
from tests.olo.test_x2_waits import Mailbox
from tests.olo.worker_rig import JEV, Worker

pytestmark = pytest.mark.not_integration

LIST, PLAN = "Send the price list", "Send the plan"
LATER = "2024-04-01T00:00:00+00:00"


@pytest.fixture
def w(tmp_path, monkeypatch):
    worker = Worker(tmp_path, monkeypatch)
    yield worker
    worker.close()


def says(words: str, due: str = "") -> str:
    return f"PROMISE {words}|{due}"


def sent(msg: str, to=(ALICE,), day: int = 6, body: str = "Hello.", **kw):
    return content(msg, sent=True, to=to, day=day, body=body, **kw)


def got(msg: str, frm=ALICE, day: int = 6, body: str = "Please reply.", **kw):
    return content(msg, sent=False, frm=frm, day=day, body=body, **kw)


# ══ One run ══════════════════════════════════════════════════════════════════

def test_one_run_decides_writes_fires_and_decides_what_it_fired(w) -> None:
    """History opens nothing and is asked of no one; its promise is written; at its due time the
    clock fires it, and the same run opens one item for it.  A second run finds nothing to do."""
    w.activated().at = LATER
    code, said = w.run(sent("h1", day=1, body=says(LIST, "2024-03-22")), got("h2", day=2))
    assert (code, said) == (0, "")
    [(due, who, at, late)] = w.due_signals()
    assert who == A_ID and at.startswith("2024-03-22T23:59:59") and late
    decided = w.decisions()
    assert decided.pop(due) == ["opened"] and decided == {"h1": ["not_asked"], "h2": ["not_asked"]}
    assert items(w.b.p) == 1 and w.b.states(A_ID) == [(LIST, "open")]
    asked = w.asked()
    assert [LIST in str(p) for p in asked] == [True, True]          # the writer, then triage
    assert w.health()["run_status"] == "succeeded" and w.health()["fired"] == 1
    before = w.b.sql("SELECT COUNT(*) FROM processed_signals"), w.b.versions()
    assert w.run() == (0, "") and w.asked() == []
    assert (w.b.sql("SELECT COUNT(*) FROM processed_signals"), w.b.versions()) == before


def test_a_promise_kept_before_its_due_time_in_the_same_run_does_not_fire(w) -> None:
    """The clock fires for what the messages already here leave open."""
    w.activated().at = LATER
    assert w.run(sent("m6", body=says(LIST, "2024-03-22")), sent("m9", day=9, body="KEPT"))[0] == 0
    assert w.b.states(A_ID) == [(LIST, FULFILLED)] and w.due_signals() == []


def test_one_kept_in_time_by_a_message_this_run_brings_does_not_fire(w) -> None:
    """The clock is last: the message is older than the due time, and arrives after it."""
    w.activated().run(sent("m6", body=says(LIST, "2024-03-22")))
    w.at = LATER
    assert w.run(sent("m9", day=9, body="KEPT"))[0] == 0
    assert w.b.states(A_ID) == [(LIST, FULFILLED)] and w.due_signals() == []


def test_a_failed_collection_does_not_stop_the_pass(w) -> None:
    w.activated()
    w.unconfigure()
    w.run(sent("m6", body=says(LIST, "2024-03-22")))
    w.configure()
    w.failing, w.at = RuntimeError("the mailbox is unreachable"), LATER
    code, said = w.run()
    assert code == 1 and "unreachable" in said
    assert w.b.states(A_ID) == [(LIST, "open")] and len(w.due_signals()) == 1


# ══ Models: absent, down, over budget, refused ═══════════════════════════════

def test_without_models_only_what_needs_none_is_done(w) -> None:
    w.activated().unconfigure()
    code, said = w.run(got("h1", day=1), got("m6"), sent("m7", day=7))
    assert code == 1 and "2 signal(s) left undecided (no decision model is configured)" in said
    assert w.decisions() == {"h1": ["not_asked"]} and w.asked() == w.asked("jev") == []
    w.configure()
    assert w.run()[0] == 0
    assert set(w.decisions()) == {"h1", "m6", "m7"} and items(w.b.p) == 1


@pytest.mark.parametrize("model", ["down", "none configured"])
def test_rules_and_the_clock_need_no_model(w, model) -> None:
    """C20.4: support lost is taken back, and what is due fires, without any model."""
    w.activated()
    w.run(sent("m6", body=says(LIST, "2024-03-22")), sent("m7", to=(BOB,), day=7,
                                                          body=says(PLAN, "2024-03-22")))
    assert w.b.states(A_ID) == [(LIST, "open")]
    w.brain.down, w.at = True, LATER
    if model != "down":
        w.unconfigure()
    code, said = w.run(disagreeing("m6", (ALICE,), 6))
    assert w.b.states(A_ID) == [(LIST, "retracted")]
    assert [who for _, who, *_ in w.due_signals()] == [B_ID]
    assert code == 1 and "left undecided" in said


@pytest.mark.parametrize("fault", ["down", "over budget"])
def test_a_model_that_cannot_answer_leaves_it_owed_and_the_next_run_decides_it_once(
        w, fault) -> None:
    w.activated()
    if fault == "down":
        w.brain.down = True
    else:
        w.configure(generative=w.section("generative", budget_usd_per_day=1e-9))
    code, said = w.run(got("m6"), sent("m7", day=7, body=says(LIST)))
    assert code == 1 and "2 signal(s) left undecided" in said
    assert ("a whole day's generative budget" in said) == (fault == "over budget")
    assert w.decisions() == {} and items(w.b.p) == w.b.versions() == 0
    assert bool(w.asked()) == (fault == "down")                     # over budget: never sent
    assert w.b.ask(decision_owed, SOURCE, "m6")
    w.brain.down = False
    w.configure()
    assert w.run() == (0, "")
    assert all(len(d) == 1 for d in w.decisions().values()) and set(w.decisions()) == {"m6", "m7"}
    assert w.b.states(A_ID) == [(LIST, "open")]


def test_a_writer_that_fails_leaves_its_outcome_owed(w) -> None:
    """The decision stands; the commitment is written by a later run, from the same decision."""
    w.activated()

    def outage(request) -> None:
        w.brain.during = outage
        w.brain.down = "parties" in request
    w.brain.during = outage
    code, said = w.run(sent("m6", body=says(LIST)))
    assert "1 message(s) whose commitments were not written" in said
    assert w.b.versions() == 0 and len(w.decisions()["m6"]) == 1
    assert sum("parties" in p for p in w.asked()) == 1              # asked once in the run
    assert (code, w.run()[0]) == (1, 1)  # a decision's answer says nothing of the writer (A57.6.6)
    w.brain.during, w.brain.down = None, False
    assert w.run()[0] == 0
    assert w.b.states(A_ID) == [(LIST, "open")] and len(w.decisions()["m6"]) == 1


def test_jev_never_dismisses(w) -> None:
    """No threshold set is in force: a certain "no work" is triage's to conclude."""
    w.activated()
    w.jev = JevScript({"work": 0.0}, model=JEV)
    assert w.run(got("m6"))[0] == 0
    assert w.decisions() == {"m6": ["opened"]}
    [shared] = [p for p in w.asked() if "jev_may_dismiss" in p]
    assert shared["jev_may_dismiss"] is False and len(w.asked("jev")) == 1
    assert w.b.sql("SELECT DISTINCT decider, thresholds FROM decision_evidence") == [
        ("triage", "none")]


REFUSED = {
    "an alias": ("jev", {"model": "jev-latest"}, "named version"),
    "another version": ("jev", {"model": "jev-1.14.0"}, "must be jev-1.16.0"),
    "no word on reasoning": ("generative", {"request_options": {}}, "thinking"),
    "an unknown setting": ("generative", {"temprature": 0}, "unknown generative settings"),
    "no key file": ("generative", {"key_file": "/nowhere/key"}, "key file not found"),
}


@pytest.mark.parametrize("case", REFUSED)
def test_a_model_section_that_is_not_right_is_refused_and_said(w, case) -> None:
    name, changed, why = REFUSED[case]
    sections = {n: w.section(n) for n in ("generative", "jev")}
    sections[name].update(changed)
    w.activated().configure(**sections)
    code, said = w.run(got("m6"))
    assert code == 1 and why in said and "loopback-test-key" not in said
    assert w.decisions() == ({"m6": ["opened"]} if name == "jev" else {})
    assert w.asked("jev") == []


def test_a_section_that_is_not_there_is_refused_by_name(w) -> None:
    refused = w.b.ask(lambda c: models_from(c, {"jevv": {}})).refused
    assert refused == ("olo.models.jevv: no such section",)
    assert w.b.ask(lambda c: models_from(c, ["x"])).refused == ("olo.models: not a mapping",)


# ══ Order, late arrivals, upgrades ═══════════════════════════════════════════

def test_a_message_that_arrives_late_is_replayed_in_message_order(w) -> None:
    """C19: the promise is older than the message that kept it, and arrives after."""
    w.activated()
    assert w.run(sent("m9", day=9, body="KEPT"))[0] == 0
    assert w.b.states(A_ID) == []
    assert w.run(sent("m6", body=says(LIST, "2024-03-22")))[0] == 0
    assert w.b.states(A_ID) == [(LIST, FULFILLED)]
    w.at = LATER
    assert w.run()[0] == 0 and w.due_signals() == []
    w.b.recomputed()


def test_a_content_upgrade_runs_the_promise_check_once_and_duplicates_nothing(w) -> None:
    md, ct = email("m6", sent=True, to=(ALICE,), day=6, body=says(LIST))
    w.activated().run(md)
    assert w.b.versions() == 0
    w.asked()
    assert w.run(ct)[0] == 0
    assert sum("parties" in p for p in w.asked()) == 1
    assert w.b.states(A_ID) == [(LIST, "open")] and items(w.b.p) == 1
    assert w.run(ct) == (0, "") and w.asked() == [] and w.b.versions() == 1


# ══ Waits (A7, A14, A15) ═════════════════════════════════════════════════════

def test_missing_content_is_asked_for_and_decided_once_it_is_read(w) -> None:
    w.activated().b.ask(use_policy)
    md, ct = email("m6", sent=True, to=(ALICE,), day=6, body=says(LIST))
    w.mailbox = Mailbox(TimeoutError("no answer"), Absent("not found"), Found((ct,)))
    w.unconfigure()                                                # no model has any part in it
    w.run(sent("own0", to=(OWNER,), thread="own"), md)
    [wait] = [x for x in w.b.ask(waits, SOURCE, "m6") if x.missing == "content"]
    assert w.mailbox.asked == ["m6"] and wait.unanswered_since and not wait.absences
    w.run()
    [wait] = [x for x in w.b.ask(waits, SOURCE, "m6") if x.missing == "content"]
    assert len(wait.absences) == 1
    w.run()
    assert w.mailbox.asked == ["m6"] * 2                           # its next attempt is not due
    w.at = "2024-03-20T13:00:00+00:00"
    w.run()                                                        # read; settled by the next run
    w.configure()
    assert w.run()[0] == 0
    assert w.b.states(A_ID) == [(LIST, "open")] and len(w.mailbox.asked) == 3


@pytest.mark.parametrize("step", ["_participant_outcome", "record_identity_resolved"])
def test_a_failed_identity_settlement_is_recovered(w, monkeypatch, step) -> None:
    """Obligation 6: recorded as failed, or left pending because it could not be recorded."""
    w.activated()
    real, broken = getattr(runner, step), {"on": True}

    def settle(*args, **kw):
        if broken["on"]:
            raise RuntimeError("the address book is locked")
        return real(*args, **kw)
    monkeypatch.setattr(runner, step, settle)
    code, said = w.run(got("m6"))
    assert code == 1 and "failed resolution" in said and w.decisions() == {}
    assert w.run()[0] == 1                                         # still failing: said every run
    broken["on"] = False
    assert w.run() == (0, "") and w.decisions() == {"m6": ["opened"]}


# ══ Statements owed (E3, A31) ════════════════════════════════════════════════

def purge(w: Worker) -> None:
    w.b.ask(lambda c: purge_content(SOURCE, c))


def test_a_withheld_statement_is_written_again_from_what_may_be_read(w) -> None:
    w.activated()
    w.run(got("m6", body="The ZORVEX order."))
    opened = item(w.b.p, "m6")
    purge(w)
    w.asked()
    # Nothing can be read: the neutral wording stands, no model is asked, and it stays owed.
    assert w.run() == (0, "") and w.asked() == []
    assert w.health()["unreadable"] == 1 and w.b.ask(statement_owed, opened)
    assert w.b.ask(lambda c: item_as_read(c, state(w.b.p, opened))).statement == CHECK
    # A later message of theirs in the same item can be read.
    assert w.run(got("m7", day=7, body="About the crate."))[0] == 0
    [restated] = [p for p in w.asked() if "signals" in p]
    assert "About the crate." in str(restated) and "ZORVEX" not in str(restated)
    assert "crate" in w.b.ask(lambda c: item_as_read(c, state(w.b.p, opened))).statement
    assert not w.b.ask(statement_owed, opened) and items(w.b.p) == 1
    assert w.run() == (0, "") and w.asked() == []


def test_an_expanded_item_is_restated_and_what_waited_on_it_is_decided(w) -> None:
    """E3 and E4 in one run: Carol is found on the message Alice's item answers; nothing Alice
    alone could see is in the request; a message that needs the item waits for the statement."""
    md0, _ = email("m0", sent=False, frm=ALICE, day=6, body="Alice's own words.")
    md, ct = email("m1", sent=False, frm=ALICE, cc=(CAROL,), day=7, metadata_cc=())
    w.activated().run(md0, md)
    first = item(w.b.p, "m1")
    w.asked()
    code, said = w.run(ct)
    assert (code, said) == (0, "") and w.health()["restated"] == 1
    [restated] = [p for p in w.asked() if "signals" in p]
    assert "Alice's own words." not in str(restated)
    assert state(w.b.p, first).statement.startswith("Restated")


def test_253_an_expanded_item_with_nothing_readable_takes_the_neutral_wording_by_rule(w) -> None:
    """Case 253 (A59): no model is asked to write from nothing, the block lifts, so nothing that
    needs the item waits for good, and a statement is still owed until something can be read."""
    md, ct = email("m1", sent=False, frm=ALICE, cc=(CAROL,), day=7, metadata_cc=())
    w.activated().run(md)
    w.unconfigure()
    w.run(ct)
    w.configure()
    w.brain.during = lambda p: setattr(w.brain, "down", "signals" in p)
    w.run()
    w.brain.down = False
    first = item(w.b.p, "m1")
    assert state(w.b.p, first).statement is None
    purge(w)
    w.asked()
    w.run()
    now = state(w.b.p, first)
    assert (now.statement, now.reason) == (CHECK, "") and not blocked(now)
    assert w.asked() == [] and w.b.ask(statement_owed, first)
    assert w.run()[0] == 0 and state(w.b.p, first) == now              # once
    assert w.asked() == [] and w.health()["unreadable"] == 1
    # A later message both may read joins the item: the statement owed is written from it.
    w.run(got("m8", cc=(CAROL,), day=8, body="About the crate."))
    w.run()
    assert not w.b.ask(statement_owed, first)
    assert "crate" in state(w.b.p, first).statement and items(w.b.p) == 1


def test_a_failed_restatement_is_said_and_tried_again(w) -> None:
    w.activated().run(got("m6", body="The ZORVEX order."))
    purge(w)

    def outage(request) -> None:
        w.brain.during = outage
        w.brain.down = "signals" in request
    w.brain.during = outage
    code, said = w.run(got("m7", day=7, body="About the crate."))
    assert code == 1 and "1 work item(s) still owed a statement" in said     # alone in its kind
    assert sum("signals" in p for p in w.asked()) == 1              # asked once in the run
    w.brain.during, w.brain.down = None, False
    assert w.run()[0] == 0 and not w.b.ask(statement_owed, item(w.b.p, "m6"))


# ══ Crash, concurrency, the lease ════════════════════════════════════════════

class Killed(BaseException):
    """The process ended here."""


@pytest.mark.parametrize("where", ["generative", "after a decision", "the writer", "the clock"])
def test_a_run_killed_anywhere_is_finished_by_a_later_one_with_nothing_twice(
        w, monkeypatch, where) -> None:
    w.activated().at = LATER
    signals = [sent("h1", day=1, body=says(LIST, "2024-03-22")), got("m6"), got("m7", frm=BOB,
                                                                              day=7)]
    import olo.clock
    import olo.discovery
    import olo.promises.stage
    targets = {"generative": (olo.discovery, "discover", 1), "after a decision":
               (olo.discovery, "discover", 2), "the writer": (olo.promises.stage, "_apply", 1),
               "the clock": (olo.clock, "fire", 1)}
    module, name, at = targets[where]
    real, calls = getattr(module, name), []

    def dies(*args, **kw):
        calls.append(1)
        if len(calls) == at:
            raise Killed
        return real(*args, **kw)
    with monkeypatch.context() as m:
        m.setattr(module, name, dies)
        m.setattr(work_run, "finish_run", lambda *a, **k: True)     # it never got to that
        with pytest.raises(Killed):
            w.run(*signals)
    code, said = w.run()
    assert code == 0 and "skipped (another is running)" in said     # its lease still stands
    w.at = "2024-04-01T00:16:00+00:00"
    assert w.run() == (0, "")
    assert all(len(d) == 1 for d in w.decisions().values()) and len(w.decisions()) == 4
    assert len(w.due_signals()) == 1 and w.b.versions() == 1 and items(w.b.p) == 2
    w.b.recomputed()


def test_two_runs_at_once_do_each_thing_once(w) -> None:
    """Another source's run finds the pass taken: it says so, and succeeds."""
    w.activated().at = LATER
    inside, go, second = threading.Event(), threading.Event(), {}

    def during(_) -> None:
        inside.set()
        go.wait(20)
    w.brain.during = during
    w.queue += [got("m6"), sent("m7", day=7, body=says(LIST, "2024-03-22"))]

    def other() -> None:
        inside.wait(20)
        conn = connect(w.b.p.db)
        try:
            second["worked"] = work.run_pass(conn, "other", work.configured(conn),
                                             clock=runner.utc_now)
        finally:
            conn.close()
            go.set()
    thread = threading.Thread(target=other)
    thread.start()
    code = runner.main(["--source", "gmail", "--option", "account=biz"])
    thread.join(30)
    assert code == 0 and second["worked"].status == "busy"
    assert all(len(d) == 1 for d in w.decisions().values()) and len(w.due_signals()) == 1


def test_what_changes_while_a_model_is_asked_is_judged_again(w) -> None:
    """The item it would join is finished while triage reads: the answer is not used, and the
    same run judges it again on what is now so."""
    w.activated().run(got("m6"))
    w.asked()
    w.brain.during = lambda _: advance(w.b.p, item(w.b.p, "m6"), "done")
    assert w.run(got("m7", day=7)) == (0, "")
    assert len([p for p in w.asked() if "jev_may_dismiss" in p]) == 2
    assert len(w.decisions()["m7"]) == 1 and w.health()["decided"] == {"reopened": 1}
    assert state(w.b.p, item(w.b.p, "m6")).status == "open" and items(w.b.p) == 1


def test_a_purge_while_a_model_reads_leaves_nothing_it_wrote(w) -> None:
    w.activated()
    w.brain.during = lambda _: purge(w)
    w.run(got("m6", body="The ZORVEX order."))
    w.asked()
    w.run(got("m7", day=7, body="About the crate."))
    assert "ZORVEX" not in str(w.asked()) + str(w.asked("jev")[1:])
    assert "ZORVEX" not in str(w.b.sql("SELECT statement, reason FROM work_item_versions"))


def test_a_pass_whose_lease_was_taken_stops_and_reports_no_success(w) -> None:
    w.activated()

    def taken(_) -> None:
        w.at = "2024-03-20T12:30:00+00:00"                         # the request outlived the lease
        w.b.ask(lambda c: acquire_run(work_run.work_key(c), "successor", c, clock=runner.utc_now))
    w.brain.during = taken
    code, said = w.run(got("m6"), got("m7", day=7))
    assert code == 1 and "LeaseLost" in said
    assert len(w.asked()) <= 2 and "m7" not in w.decisions()
    assert w.b.sql("SELECT COUNT(*) FROM pipeline_health WHERE stage='work'") == [(0,)]


def test_a_pass_starts_nothing_after_its_bound_but_still_fires(w, monkeypatch) -> None:
    w.activated().run(sent("m6", body=says(LIST, "2024-03-22")))
    w.asked()
    monkeypatch.setattr(work_run._Pass, "hold", lambda self: (_ for _ in ()).throw(
        work_run._TimeUp()))
    w.at = LATER
    assert w.run(got("m7", day=7, frm=BOB))[0] == 0                # Alice's would hold it (A44)
    assert w.asked() == [] and w.health()["run_status"] == "partial" and len(w.due_signals()) == 1
    monkeypatch.undo()


def test_the_bound_is_kept_by_the_pass_itself(w) -> None:
    w.activated().unconfigure()
    w.run(got("m6"))

    def go(c):
        w.configure()
        return work.run_pass(c, "t", work.configured(c), clock=runner.utc_now,
                             bound=timedelta(0))
    done = w.b.ask(go)
    assert done.status == "partial" and w.asked() == [] and w.decisions() == {}


def test_a_step_that_fails_stops_no_other(w, monkeypatch) -> None:
    w.activated().at = LATER
    monkeypatch.setattr("olo.waits.tend", lambda *a, **k: 1 / 0)
    code, said = w.run(sent("m6", body=says(LIST, "2024-03-22")))
    assert code == 1 and "information failed: ZeroDivisionError" in said
    assert len(w.due_signals()) == 1 and w.health()["run_status"] == "failed"


def test_one_signal_that_breaks_holds_up_no_other(w, monkeypatch) -> None:
    import olo.discovery
    real = olo.discovery.discover

    def breaks(conn, source, canonical, *args):
        if canonical == "m6":
            raise KeyError(canonical)
        return real(conn, source, canonical, *args)
    monkeypatch.setattr(olo.discovery, "discover", breaks)
    code, said = w.activated().run(got("m6"), got("m7", frm=BOB, day=7))
    assert code == 1 and "1 signal(s) left undecided (KeyError)" in said
    assert w.decisions() == {"m7": ["opened"]}


def test_the_clock_stepping_back_changes_nothing(w, monkeypatch) -> None:
    """Every read of the pass's clock is 0.7 s before the last, and then a day."""
    from datetime import UTC, datetime
    now = {"at": datetime(2024, 4, 1, tzinfo=UTC), "step": timedelta(seconds=0.7)}

    def back():
        now["at"] -= now["step"]
        return now["at"]
    monkeypatch.setattr(runner, "utc_now", back)
    signals = [sent("m6", body=says(LIST, "2024-03-22")), got("m7", day=7)]
    assert w.activated().run(*signals)[0] == 0
    now["at"] -= timedelta(days=1)
    assert w.run() == (0, "") and len(w.due_signals()) == 1
    assert all(len(d) == 1 for d in w.decisions().values())


# ══ Isolation; a business not begun ══════════════════════════════════════════

def test_no_request_about_one_party_holds_anothers(w) -> None:
    w.activated().at = LATER
    w.run(sent("m6", to=(ALICE,), body=says(LIST, "2024-03-22")), got("m7", day=7, body="ALICE-ONLY"),
          sent("m8", to=(BOB,), day=8, body=says(PLAN, "2024-03-22")),
          got("m9", frm=BOB, day=9, body="BOB-ONLY"))
    assert len(w.due_signals()) == 2
    sent_ = [str(p) for p in w.asked()] + [str(p) for p in w.asked("jev")]
    assert any(LIST in p for p in sent_) and any(PLAN in p for p in sent_)
    for p in sent_:
        alices = any(x in p for x in (LIST, "ALICE-ONLY", ALICE))
        assert not (alices and any(x in p for x in (PLAN, "BOB-ONLY", BOB)))


def test_before_the_owner_activates_a_source_nothing_of_it_is_asked_or_fired(w) -> None:
    w.unactivated().at = LATER
    code, said = w.run(sent("m6", body=says(LIST, "2024-03-22")), got("m7", day=7))
    assert (code, said) == (0, "")
    assert w.decisions() == {} and w.due_signals() == [] and w.asked() == []


def test_the_pass_holds_no_sources_lease_and_leaves_none(w) -> None:
    w.activated()
    held = []
    w.brain.during = lambda _: held.extend(w.b.sql("SELECT source FROM source_leases"))
    w.run(got("m6"))
    assert held == [("work:unbound",)] and w.b.sql("SELECT * FROM source_leases") == []
    w.b.ask(lambda c: finish_run("x", "x", "failed", c))
