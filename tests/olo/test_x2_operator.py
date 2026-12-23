"""What the operator sees and the owner commands, for work (X2 Stage 2 increment 6): K3's single
view, merged handoff reasons (I13), what is owed and what holds it up, the scheduled pass's
health, and ``hermes olo boundary|retry-policy|source``.
"""
from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta

import pytest

from olo.discovery.items import current, merge, open_item, transition
from olo.health import assess, backlog, processing
from olo.hermes_plugin import cli, cli_operator, cli_owner, cli_source
from olo.purges import WITHHELD
from olo.store import acquire_run, connect, finish_run, migrate, purge_content
from olo.work import report
from tests.olo.activation import use_policy
from tests.olo.test_x2_canonical import A_ID, B_ID
from tests.olo.test_x2_discovery import content, item
from tests.olo.test_x2_participants import ALICE, BOB, OWNER, SOURCE
from tests.olo.worker_rig import BOUNDARY, Worker

pytestmark = pytest.mark.not_integration

SHARED = "shared@z.example"
NOW = datetime(2024, 3, 20, 12, tzinfo=UTC)


@pytest.fixture
def w(tmp_path, monkeypatch):
    worker = Worker(tmp_path, monkeypatch)
    for module in (cli_owner, cli_source):
        monkeypatch.setattr(module, "_now", lambda: worker.at)
    monkeypatch.setattr("olo.paths.db_path", lambda: worker.b.p.db)
    yield worker
    worker.close()


def got(msg: str, frm=ALICE, day: int = 6, **kw):
    return content(msg, sent=False, frm=frm, day=day, body=kw.pop("body", "Please reply."), **kw)


def hand_off(w: Worker, item_id: str, reason: str) -> None:
    w.b.ask(lambda c: transition(c, item_id, current(c, item_id).version, "handed_off", reason,
                                 w.at))


def review(capsys) -> str:
    capsys.readouterr()
    cli_operator._cmd_review(argparse.Namespace())
    return capsys.readouterr().out


def told(w: Worker, now: datetime = NOW) -> str:
    return "\n".join(f"{c.severity} {c.stage}: {c.message}" for c in w.b.ask(
        lambda c: assess(c, now)))


# ══ One matter, once (K3) ════════════════════════════════════════════════════

def contested(w: Worker) -> str:
    """A message from an address two contacts claim, and the item it opened."""
    def claim(c) -> None:
        c.execute("INSERT INTO identifier_conflicts (identifier_type, identifier_value,"
                  " existing_contact_id, new_contact_id, source, detected_at) VALUES"
                  " ('email',?,?,?,?,?)", (SHARED, A_ID, B_ID, SOURCE, w.at))
    w.b.ask(claim)
    w.run(got("m6", frm=f"Someone <{SHARED}>"))
    return item(w.b.p, "m6")


def test_an_undetermined_item_and_its_identity_question_are_one_matter(w, capsys) -> None:
    w.activated().b.ask(use_policy)
    mine = contested(w)
    assert w.b.ask(lambda c: current(c, mine)).kind.value == "undetermined"
    for status in ("open", "handed_off"):
        if status == "handed_off":
            hand_off(w, mine, "Who is this?")
        said = review(capsys)
        assert said.count(mine) == 1 and f"{mine} ({status}) waits for this answer" in said
        assert "Work items handed to a person: 0" in said
        waiting = w.b.ask(lambda c: processing(c)["awaiting_operator"])
        assert waiting["identity_ambiguous"] == 1 and waiting["handoffs"] == 0
    w.b.ask(lambda c: transition(c, mine, current(c, mine).version, "done", "", w.at))
    assert mine not in review(capsys)


def test_an_item_whose_recipients_cannot_see_one_another_is_a_handoff_from_the_start(
        w, capsys) -> None:
    """Olo never prepares it (K3), so it is a person's whether or not anything handed it off."""
    from olo.dispatch.queue import queue
    w.activated().run(content("m6", sent=True, to=(OWNER,), bcc=(ALICE, BOB), day=6))
    mine = item(w.b.p, "m6")
    now = w.b.ask(lambda c: current(c, mine))
    assert (now.kind.value, now.status) == ("hidden", "open") and w.b.ask(queue) == []
    said = review(capsys)
    assert "Work items handed to a person: 1" in said and "cannot see one another" in said
    assert "1 work item(s) handed to a person" in told(w)
    w.b.ask(lambda c: transition(c, mine, now.version, "dismissed", "", w.at))
    assert mine not in review(capsys)


# ══ Handoffs and their reasons (I13) ═════════════════════════════════════════

def two(w: Worker) -> tuple[str, str]:
    """Two items of Alice's, the first opened first."""
    from olo.discovery.audience import Kind, contact_member
    w.activated().run(got("m6"))
    first = item(w.b.p, "m6")
    second = w.b.ask(lambda c: open_item(c, SOURCE, "elsewhere", Kind.PARTIES,
                                         frozenset({contact_member(A_ID)}), "Another matter.", "",
                                         "2024-03-21T00:00:00+00:00"))
    return first, second


def test_a_survivor_handed_off_without_a_reason_shows_the_absorbed_items(w, capsys) -> None:
    first, second = two(w)
    hand_off(w, second, "The price needs the owner's word.")
    assert w.b.ask(lambda c: merge(c, first, second, True, w.at)) == first
    assert w.b.ask(lambda c: current(c, first)).reason == ""       # never carried across (T4)
    [h] = w.b.ask(report.handoffs)
    assert (h.item_id, h.reasons) == (first, ("The price needs the owner's word.",))
    said = review(capsys)
    assert "reason: The price needs the owner's word." in said and "Work items handed to a" \
        " person: 1" in said
    assert "1 work item(s) handed to a person" in told(w)
    assert w.b.ask(lambda c: processing(c)["awaiting_operator"])["handoffs"] == 1


def test_a_survivors_own_reason_stands_alone(w) -> None:
    first, second = two(w)
    hand_off(w, second, "Theirs.")
    hand_off(w, first, "Its own.")
    w.b.ask(lambda c: merge(c, first, second, True, w.at))
    assert [h.reasons for h in w.b.ask(report.handoffs)] == [("Its own.",)]


def test_a_handoff_taken_back_is_no_ones_and_a_purged_reason_is_not_shown(w, capsys) -> None:
    w.activated().run(got("m6"))
    mine = item(w.b.p, "m6")
    hand_off(w, mine, "ZORVEX: the price needs the owner's word.")
    w.b.ask(lambda c: transition(c, mine, current(c, mine).version, "open", "", w.at))
    assert w.b.ask(report.handoffs) == []
    hand_off(w, mine, "ZORVEX: the price needs the owner's word.")
    assert "ZORVEX" in review(capsys)
    w.b.ask(lambda c: purge_content(SOURCE, c))
    said = review(capsys)
    assert "ZORVEX" not in said and f"reason: {WITHHELD}" in said


# ══ What is owed, blocked and late ═══════════════════════════════════════════

def test_what_is_owed_a_decision_is_counted_with_the_oldest(w) -> None:
    w.activated()
    w.brain.down = True
    w.run(got("m8", day=8), got("m6"), got("h1", day=1))
    left = w.b.ask(backlog)["work"]["undecided"]
    assert left["owed"] == 2 and left["owed_oldest"].startswith("2024-03-06T")
    assert "2 message(s) owed a decision, the oldest from 2024-03-06" in told(w)
    w.brain.down = False
    w.run()
    assert "owed a decision" not in told(w)


def test_a_failed_identity_is_counted_undecided(w, monkeypatch) -> None:
    from olo import runner
    w.activated()
    with monkeypatch.context() as m:
        m.setattr(runner, "_participant_outcome", lambda *a, **k: 1 / 0)
        w.run(got("m6"))
    left = w.b.ask(backlog)["work"]["undecided"]
    assert left["blocked"]["identity settlement failed"] == 1 and left["owed"] == 0
    assert "message(s) cannot be decided yet, the oldest from" in told(w)
    assert "1 identity settlement failed" in told(w)
    w.run()
    assert "identity settlement failed" not in w.b.ask(backlog)["work"]["undecided"]["blocked"]
    assert w.decisions() == {"m6": ["opened"]}


def test_a_pass_that_never_ran_or_stopped_running_is_stalled(w) -> None:
    from tests.olo.activation import activate
    w.b.ask(lambda c: activate(c, SOURCE, at=BOUNDARY))
    assert "stalled work: no scheduled work pass has finished since ever" in told(w)
    w.run()
    assert "no scheduled work pass" not in told(w)
    assert "stalled work: no scheduled work pass has finished since 2024-03-20T12:00" in told(
        w, NOW + timedelta(hours=3))


def test_health_says_how_jev_stands_and_that_it_dismisses_nothing(w, capsys) -> None:
    from tests.olo.loopback_models import JevScript
    from tests.olo.worker_rig import JEV
    w.activated()
    w.jev = JevScript(model=JEV, status=500)
    w.run(got("m6"))
    assert w.b.ask(backlog)["work"]["jev"] == {"version": JEV, "may_dismiss": False}
    assert "Jev has not answered since 2024-03-20T12:00" in told(w) and "degraded work" not in told(w)


def test_status_prints_every_section(w, capsys) -> None:
    w.activated().at = "2024-04-01T00:00:00+00:00"
    w.run(content("m6", sent=True, to=(ALICE,), day=6, body="PROMISE Send it|2024-03-22"))
    w.b.ask(cli._print_health)
    said = capsys.readouterr().out
    assert ('due_signals={"fired": 1, "held": 0, "held_oldest": null, "late_at_most": 1}') in said
    assert "work_items=" in said and "decisions=" in said and "may_dismiss=False" in said


def test_configuration_only_the_owner_settles_is_listed_once_begun(w, capsys) -> None:
    w.unactivated()
    w.unconfigure()
    w.run(got("m6"))
    assert w.b.ask(report.configuration) == []
    w.activated().run()
    assert w.b.ask(report.configuration) == ["no retry policy is approved",
                                             "no decision model is configured"]
    said = review(capsys)
    assert "Configuration only the owner settles: 2" in said


def test_a_partly_initialised_database_reports_without_failing(tmp_path) -> None:
    """The operations table is there and the retirements table is not."""
    from olo.hindsight_unsettled import conditions
    conn = connect(tmp_path / "olo.db")
    migrate(conn)
    conn.execute("INSERT INTO hindsight_operations (operation_id, bank_id, source, kind,"
                 " status, submitted_at, doc_count, prose_count) VALUES"
                 " ('op', 'bank', 's', 'retain', 'submitted', 'x', 0, 0)")
    conn.execute("DROP TABLE IF EXISTS hindsight_pending_retirements")
    assert conditions(conn) == []
    conn.close()


def test_status_lists_runs_in_the_order_they_were_recorded(w, capsys) -> None:
    """The host's clock steps back: the newest run is the last recorded."""
    def runs(c) -> None:
        for i, minute in enumerate((9, 8, 7, 6, 5, 4)):
            rid = acquire_run(f"s{i}", "o", c, clock=lambda m=minute: datetime(
                2026, 1, 5, 12, m, tzinfo=UTC))
            finish_run(f"s{i}", rid, "succeeded", c)
    w.b.ask(runs)
    cli._cmd_status(argparse.Namespace())
    said = capsys.readouterr().out
    assert said.index(" s5 ") < said.index(" s1 ") and " s0 " not in said


# ══ The owner's commands ═════════════════════════════════════════════════════

def owner(w: Worker, capsys, *words: str):
    """Run ``hermes olo <words>``; what it printed."""
    parser = argparse.ArgumentParser()
    cli_source.register(parser.add_subparsers(dest="olo_cmd"))
    args = parser.parse_args(list(words))
    capsys.readouterr()
    args.func(args)
    return json.loads(capsys.readouterr().out)


def bound(w: Worker) -> str:
    from olo.memory.vault import owner_identity
    return w.b.ask(owner_identity)


POLICY = ("retry-policy", "approve", "--steps", "60", "360", "--minimum-elapsed", "600",
          "--quiet-period", "518400")
WRITES = [("boundary", "set", "--source", SOURCE, "--at", BOUNDARY), POLICY,
          ("source", "lost", "--source", SOURCE), ("source", "back", "--source", SOURCE)]


@pytest.mark.parametrize("words", WRITES, ids=lambda w: "-".join(w[:2]))
def test_an_owner_command_is_refused_with_no_owner_bound(w, capsys, words) -> None:
    w.unactivated()
    w.b.ask(lambda c: c.execute("DELETE FROM owner_identities"))
    with pytest.raises(SystemExit, match="no owner identity is bound"):
        owner(w, capsys, *words)
    for table in ("source_activations", "wait_policies", "source_losses"):
        assert w.b.sql(f"SELECT COUNT(*) FROM {table}") == [(0,)]


def test_the_owner_activates_a_source_and_the_next_run_decides(w, capsys) -> None:
    w.unactivated().run(got("m6"), got("h1", day=1))
    assert w.decisions() == {}
    done = owner(w, capsys, "boundary", "set", "--source", SOURCE, "--at", BOUNDARY,
                 "--reference", "call of 5 March")
    assert (done["version"], done["approved_by"]) == (1, bound(w))
    assert done["approval"] == "operator command line: call of 5 March"
    assert w.run()[0] == 0
    assert w.decisions() == {"h1": ["not_asked"], "m6": ["opened"]}
    owner(w, capsys, "boundary", "set", "--source", SOURCE, "--at", "2024-02-01T00:00:00+00:00")
    assert [v["version"] for v in owner(w, capsys, "boundary", "show")[SOURCE]] == [1, 2]
    w.run()
    assert len(w.decisions()["h1"]) == 2 and w.decisions()["m6"] == ["opened"]


@pytest.mark.parametrize("words, why", [
    (("boundary", "set", "--source", SOURCE, "--at", "yesterday"), "ISO-8601"),
    (("boundary", "set", "--source", "gmail_bizz", "--at", BOUNDARY), "read nothing from"),
    (("source", "lost", "--source", "gmail_bizz"), "read nothing from"),
    ((*POLICY[:3], "360", "60", *POLICY[5:]), "lengthens"),
    ((*POLICY[:3], "0", *POLICY[5:]), "positive")])
def test_a_wrong_value_is_refused_and_nothing_written(w, capsys, words, why) -> None:
    w.run()
    before = w.b.sql("SELECT * FROM source_activations"), w.b.sql("SELECT * FROM wait_policies")
    with pytest.raises(SystemExit, match=why):
        owner(w, capsys, *words)
    assert (w.b.sql("SELECT * FROM source_activations"),
            w.b.sql("SELECT * FROM wait_policies")) == before


def test_the_owner_approves_the_retry_policy_and_declares_a_source_lost_and_back(
        w, capsys) -> None:
    w.run()
    assert owner(w, capsys, "retry-policy", "show") is None
    done = owner(w, capsys, *POLICY)
    assert (done["steps"], done["version"]) == ([60, 360], 1)
    assert owner(w, capsys, "retry-policy", "show") == done
    for word, now in (("lost", True), ("lost", True), ("back", False)):
        assert owner(w, capsys, "source", word, "--source", SOURCE) == {"source": SOURCE,
                                                                        "lost": now}
    assert w.b.sql("SELECT lost, approved_by FROM source_losses ORDER BY id") == [
        (1, bound(w)), (0, bound(w))]
