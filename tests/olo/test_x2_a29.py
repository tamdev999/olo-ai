"""Fable's A29–A35: what passes wrote from a message the owner has since purged is withheld, by
provenance and to its end, and the structured record of what the business knows and owes is kept.
Cases 150–170, and case 141 against statements written before the purge.

A purge is of a whole mailbox, so what must stay readable comes from a second one (``OTHER``).  The
judges here are careless: each writes every word it is shown into its statement and its reason, so
a word a reader finds tells where it came from.  ``ZORVEX`` is in the purged mailbox alone.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
from datetime import UTC, datetime

import pytest

from olo.adapters.gmail_full import build_email_content_signal
from olo.discovery import discover, restate
from olo.discovery.evidence import (
    NOT_ASKED,
    JevEvidence,
    PassEvidence,
    TriageEvidence,
    decision_record,
)
from olo.discovery.items import (
    current,
    readable_versions,
    restate_audience,
    transition,
    usable,
)
from olo.discovery.passes import (
    EQUALLY_APPLICABLE,
    ParticipantAnswer,
    SelectionAnswer,
    neutralise,
)
from olo.discovery.wording import CHECK
from olo.health import backlog
from olo.hermes_plugin import cli
from olo.memory.business_commitments import (
    due_commitments,
    record_commitment,
    unsettled_counterparties,
)
from olo.memory.documents import counterparty_documents
from olo.memory.outcomes import record_outcome
from olo.memory.recall import recall_counterparty
from olo.memory.timeline import read_handle, timeline
from olo.models.answers import AnswerBook, Asked, Kept
from olo.promises import write_commitments
from olo.promises.requests import CHANGES, FULFILLED, REPEATS
from olo.purges import (
    WITHHELD,
    WITHHELD_COMMITMENT,
    item_as_read,
    latest_purge,
    statement_owed,
)
from olo.runner import run_source
from olo.signals import NormalizedSignal
from olo.store import migrate
from tests.olo.activation import activate
from tests.olo.loopback_models import TriageScript
from tests.olo.promise_doubles import (
    Business,
    Decider,
    PromiseDouble,
    Says,
    dumped,
    told_of_gaps,
)
from tests.olo.test_s5_pipeline import Adapter
from tests.olo.test_x2_a23_a24 import W, receive, tick
from tests.olo.test_x2_a23_a24 import purge as only_purge
from tests.olo.test_x2_a23_a24 import b as business
from tests.olo.test_x2_a25 import CAL, purge_calendar
from tests.olo.test_x2_a26 import EVENT_WORDS, Careless, calendar_run, leaks, meeting, told
from tests.olo.test_x2_canonical import A_ID, raw
from tests.olo.test_x2_discovery import Judge, Writer, advance, content, email, state
from tests.olo.test_x2_discovery import item as item_of
from tests.olo.test_x2_model_discovery import decide_with, models
from tests.olo.test_x2_participants import ALICE, BOB, OWNER, SOURCE
from tests.olo.test_x2_replacement import Delta
from tests.olo.test_x2_waits import GONE, Mailbox

pytestmark = pytest.mark.not_integration

b = business
OTHER = "gmail_second"
ZORVEX = "Zorvex"
ASKED = "Please send the Zorvex list."
PROMISE = "Send the Zorvex list."
DUE, LATER = "2027-01-05", "2027-02-09"
NOW = "2027-03-01T00:00:00+00:00"


# ── The world ────────────────────────────────────────────────────────────────

def purge(b: Business) -> None:
    """The owner's purge of the first mailbox, then the clock's next pass, which ends the waits for
    what it removed (A24) and asks the mailbox for nothing."""
    only_purge(b)
    box = Mailbox(GONE)
    tick(b, 0, box)
    assert box.asked == []


def other(b: Business, msg: str, *, sent: bool = False, to=None, cc=(), day: int = 5,
          body: str = "A message.", thread: str = "") -> None:
    """A message of the second mailbox, received with its content and in a thread of its own."""
    r = raw(msg, sent=sent, frm=OWNER if sent else ALICE, to=to or ((ALICE,) if sent else (OWNER,)),
            cc=cc, day=day, body=body)
    r["threadId"] = thread or f"t-{msg}"
    feed = Adapter()
    feed.source = OTHER
    feed.queue = [build_email_content_signal(OTHER, r, "1")]
    assert not run_source(feed, db_path=b.p.db, clock=b.clock()).error
    b.ask(lambda c: activate(c, OTHER))


class Echo(Judge):
    """Writes every message, commitment and candidate statement it is shown, and as the reason too:
    in the shared pass and in each party's own."""

    def __init__(self, **kw) -> None:
        super().__init__(**{"confirm": (), **kw})
        self.contexts: list[tuple[str, object]] = []

    @staticmethod
    def words(c) -> str:
        said = [v.text for v in (c.signal, *c.thread)] + [i.statement for i in c.candidates]
        return " / ".join([*said, *(c.counterparty.open_commitments if c.counterparty else ())])

    def shared(self, request):
        self.contexts.append(("shared", request.context))
        self.statement = self.words(request.context)
        return super().shared(request)

    def participant(self, request) -> ParticipantAnswer:
        self.contexts.append(("participant", request.context))
        super().participant(request)
        if request.gaps:
            return ParticipantAnswer(frozenset(), **told_of_gaps(request, "no_work"))
        return ParticipantAnswer(frozenset(), PassEvidence(JevEvidence(NOT_ASKED), TriageEvidence(
            (("same_matter", ()),), self.words(request.context), "double", "double"), "none"))


def judge(b: Business, msg: str, by=None, source: str = OTHER) -> tuple[object, object]:
    """``(the decision's outcome, its judge)``."""
    by = by or Echo()
    out = b.ask(lambda c: discover(c, source, msg, by, b.now()))
    assert out.status == "decided", out
    return out, by


def promises(b: Business, msg: str, says, *, does=None, source: str = SOURCE, day: int = 1) -> None:
    """The business sends Alice *msg*, which promises *says*; decided and written."""
    b.writer.says[msg] = tuple(says)
    if does is not None:
        b.writer.does[msg] = does
    if source == SOURCE:
        receive(b, content(msg, sent=True, to=(ALICE,), day=day, thread=f"t-{msg}"))
    else:
        other(b, msg, sent=True, day=day)
    judge(b, msg, Decider("promise"), source)
    out = b.ask(lambda c: write_commitments(c, source, msg, b.writer, b.now()))
    assert out.settled, out


def asks(b: Business, msg: str = "m1", *, by=None, day: int = 2) -> str:
    """Alice's message to the purged mailbox, judged; the item it opened."""
    receive(b, content(msg, sent=False, frm=ALICE, day=day, body=ASKED, thread=f"t-{msg}"))
    judge(b, msg, by, SOURCE)
    return item_of(b.p, msg)


def seen(b: Business, item_id: str):
    return b.ask(lambda c: item_as_read(c, current(c, item_id)))


def shown_now(b: Business, msg: str = "z9") -> str:
    """Every word a new message's passes are shown now."""
    other(b, msg, day=20)
    _, by = judge(b, msg)
    return " || ".join(by.words(c) for _, c in by.contexts)


def decision(b: Business, msg: str, source: str = OTHER) -> dict:
    return b.ask(lambda c: decision_record(c, source, msg, c.execute(
        "SELECT MAX(seq) FROM processed_signals WHERE source=? AND canonical_id=?",
        (source, msg)).fetchone()[0]))


def commitment(b: Business) -> tuple:
    """Alice's one commitment: its current version as stored, and how many it has."""
    [versions] = b.history(A_ID).values()
    return versions[-1][:3], len(versions)


def readers(b: Business) -> list[str]:
    """Alice's commitments' wording for each reader: her timeline, the records it opens, memory
    and a request."""
    entries = [e for e in b.ask(timeline, A_ID) if e.kind == "business_commitment"]
    opened = [b.ask(read_handle, e.handle)["record"]["promise"] for e in entries]
    memory = [d["content"] for d in b.ask(lambda c: counterparty_documents(c, "s"))
              if d["document_id"].startswith("bc:")]
    return [entries[-1].summary, opened[-1], *memory, shown_now(b, f"r{b.minute}")]


FORGOTTEN = ("derived_texts", "withheld_texts", "purge_effects", "work_restatements_owed")


def unlisted(b: Business, *kinds: str) -> None:
    """The texts so far were written by a build that kept no record of what it showed."""
    marks = ",".join("?" * len(kinds))

    def forget(c) -> None:
        kept = c.execute(f"SELECT * FROM derived_texts WHERE kind NOT IN ({marks})",
                         kinds).fetchall() if kinds else []
        c.execute("DROP TABLE derived_texts")
        migrate(c)
        c.executemany("INSERT INTO derived_texts VALUES (?,?,?)", [tuple(r) for r in kept])
    b.ask(forget)


def by_an_earlier_build(b: Business) -> None:
    """Neither what was shown nor any purge's effect was recorded."""
    b.ask(lambda c: [c.execute(f"DROP TABLE {t}") for t in FORGOTTEN])


# ══ 150–152: work statements ═════════════════════════════════════════════════

def test_150_a_statement_written_before_the_purge_reaches_no_reader(
        b, monkeypatch, capsys) -> None:
    item = asks(b)
    before = b.sql("SELECT * FROM work_item_versions")
    assert ASKED in seen(b, item).statement and ASKED in shown_now(b)
    purge(b)
    assert ZORVEX not in shown_now(b, "z8")
    said = told(b, monkeypatch, capsys)
    del said["statements"]                                     # the stored rows, read raw
    assert leaks(said, ZORVEX) == []
    versions = b.ask(lambda c: readable_versions(c, item, current(c, item).audience))
    assert [v.statement for v in versions] == [CHECK] and ZORVEX not in versions[0].reason
    assert b.sql("SELECT * FROM work_item_versions")[:len(before)] == before


def test_151_its_item_stays_open_in_the_neutral_wording_and_is_owed_a_restatement(b) -> None:
    item = asks(b)
    assert b.ask(backlog)["purged"] == {"texts_withheld": 0, "restatements_owed": 0}
    purge(b)
    now = seen(b, item)
    assert (now.status, now.statement, now.version, now.reason) == ("open", CHECK, 1, WITHHELD)
    [(owed, version, by)] = b.sql("SELECT item_id, version, purge FROM work_restatements_owed")
    assert (owed, version, by) == (item, 1, b.ask(latest_purge))
    assert b.ask(backlog)["purged"]["restatements_owed"] == 1
    assert CHECK in shown_now(b)                               # it is still a candidate
    advance(b.p, item, "done", now=b.now())
    assert b.ask(backlog)["purged"]["restatements_owed"] == 0


def test_151_so_it_is_after_the_owners_command(b, monkeypatch, capsys) -> None:
    item = asks(b)
    monkeypatch.setattr("olo.paths.db_path", lambda: b.p.db)
    cli._cmd_purge_content(argparse.Namespace(source=SOURCE, confirm=True))
    assert "1 open work item(s) are owed a new statement" in capsys.readouterr().out
    assert b.sql("SELECT item_id, purge FROM work_restatements_owed") == [
        (item, b.ask(latest_purge))]
    assert seen(b, item).statement == CHECK


def test_151_a_statement_the_rules_supplied_is_not_owed_another(b) -> None:
    item = asks(b)
    fixed = asks(b, "m3", by=Judge(confirm=(), statement=CHECK), day=3)
    purge(b)
    assert b.sql("SELECT item_id FROM work_restatements_owed") == [(item,)]
    assert seen(b, fixed).statement == CHECK


def test_152_a_statement_written_after_the_purge_is_shown(b) -> None:
    asks(b)
    purge(b)
    other(b, "n1", body="The Marlow order.")
    judge(b, "n1")
    assert seen(b, b.ask(lambda c: c.execute(
        "SELECT id FROM work_items WHERE opened_canonical='n1'").fetchone()[0])
        ).statement == state(b.p, item_of(b.p, "n1", OTHER)).statement
    assert "The Marlow order." in shown_now(b)
    unlisted(b)                                                # nor by a later reader's record
    b.ask(migrate)
    assert "The Marlow order." in shown_now(b, "z8")


# ══ 153–157: a commitment survives, its wording withheld ═════════════════════

def test_153_154_157_a_commitment_keeps_everything_but_its_words(b) -> None:
    promises(b, "m1", [Says(PROMISE, due=DUE)])
    [cid] = b.history(A_ID)
    kept = b.history(A_ID), b.sql("SELECT * FROM commitment_assertions"), b.outcomes("m1")
    due = b.ask(due_commitments, NOW)
    assert [d.commitment_id for d in due] == [cid]
    assert all(PROMISE in r for r in readers(b))
    purge(b)
    assert (b.history(A_ID), b.sql("SELECT * FROM commitment_assertions"),
            b.outcomes("m1")) == kept
    told_now = readers(b)
    assert all(WITHHELD_COMMITMENT in r and ZORVEX not in r for r in told_now), told_now
    assert "due Tuesday 5 January 2027" in told_now[-1] and "2027-01-05" in told_now[-2]
    assert b.ask(due_commitments, NOW) == due and not b.ask(unsettled_counterparties)
    b.writer.forget()
    assert b.settle() == [] and b.writer.asked("m1") == (0, 0)  # nothing is derived again
    read = b.ask(read_handle, f"bc:{cid}:v1")
    assert (read["record"]["contact_id"], read["record"]["status"]) == (A_ID, "open")
    assert read["original"] == f"sig:{SOURCE}:c:m1"


def test_155_a_later_message_that_changes_it_gives_it_words_again(b) -> None:
    promises(b, "m1", [Says(PROMISE, due=DUE)])
    purge(b)
    promises(b, "n1", [Says("Send the Marlow list.", due=LATER)],
             does=lambda c: (CHANGES, "Send the Marlow list."), source=OTHER, day=6)
    assert all("Send the Marlow list." in r and WITHHELD_COMMITMENT not in r for r in readers(b))
    [request] = [r for r in b.writer.matchings if b.writer.message(r) == "n1"]
    [view] = request.commitments
    assert (view.promise, "5 January 2027" in view.due) == (WITHHELD_COMMITMENT, True)
    assert commitment(b)[1] == 2


def test_155_so_does_one_that_sets_the_same_words(b) -> None:
    promises(b, "m1", [Says(PROMISE, due=DUE)])
    promises(b, "n1", [Says(PROMISE, due=DUE)], does=lambda c: (CHANGES, PROMISE), source=OTHER,
             day=6)
    purge(b)
    assert commitment(b)[1] == 1 and all(PROMISE in r for r in readers(b))


def test_169_a_purged_message_that_sets_the_same_words_again_withholds_them(b) -> None:
    promises(b, "n1", [Says(PROMISE, due=DUE)], source=OTHER, day=1)
    promises(b, "m2", [Says(PROMISE, due=DUE)], does=lambda c: (CHANGES, PROMISE), day=2)
    purge(b)
    assert all(WITHHELD_COMMITMENT in r for r in readers(b))


def test_156_one_that_repeats_it_leaves_them_withheld(b) -> None:
    promises(b, "m1", [Says(PROMISE, due=DUE)])
    purge(b)
    promises(b, "n1", [Says("As I said, the list.")],
             does=lambda c: (REPEATS, "As I said, the list."), source=OTHER, day=6)
    assert len(b.history(A_ID)) == 1 and commitment(b)[1] == 1
    assert all(WITHHELD_COMMITMENT in r for r in readers(b))


def test_156_nor_does_the_copy_a_later_run_of_its_own_message_keeps(b) -> None:
    """m1 is judged again before the purge and repeats itself: the words it keeps are the first
    run's, whatever the second was shown."""
    promises(b, "m1", [Says(PROMISE, due=DUE)])
    [(shown,)] = b.sql("SELECT shown FROM derived_texts WHERE kind='promises'")
    assert json.loads(shown) == {"signals": [[SOURCE, "m1"]], "texts": []}
    receive(b, email("m1", sent=True, to=(ALICE,), day=1, thread="t-m1", metadata_cc=(BOB,))[0])
    judge(b, "m1", Decider("promise"), SOURCE)
    assert b.settle() == [("m1", "written")]
    assert len(b.sql("SELECT 1 FROM commitment_assertions WHERE worded_by IS NOT NULL")) == 1
    purge(b)
    assert all(WITHHELD_COMMITMENT in r for r in readers(b)[:2])


def test_157_a_replay_a_purged_message_owes_does_not_hold_the_commitments_back(b) -> None:
    """A30: it cannot be judged again, and what it asserts stands; so the clock still finds it."""
    promises(b, "m2", [Says(PROMISE, due=DUE)], day=4)
    promises(b, "n1", [Says("The Marlow parcel.", due=LATER)], source=OTHER, day=1)
    assert b.ask(unsettled_counterparties) == {A_ID}           # m2's replay is owed
    stands = b.history(A_ID)
    purge(b)
    assert not b.ask(unsettled_counterparties) and b.history(A_ID) == stands
    assert len(b.ask(due_commitments, NOW)) == 2
    assert b.outcomes("m2")[-1] == (f"purge:{b.ask(latest_purge)}", "nothing")
    promises(b, "n0", [Says("The Marlow crate.")], source=OTHER, day=2)
    b.settle()
    assert not b.ask(unsettled_counterparties) and b.writer.asked("m2") == (1, 0)


# ══ 158–160: decisions, answers and proposals ════════════════════════════════

def test_158_a_decision_reads_as_before_without_its_reason(b) -> None:
    asks(b)
    before = decision(b, "m1", SOURCE)
    row = b.sql("SELECT * FROM decision_evidence")
    assert ASKED in before["reason"]
    purge(b)
    after = decision(b, "m1", SOURCE)
    assert after["reason"] == WITHHELD and ZORVEX not in json.dumps(after)
    said, was = after["evidence"]["shared"], before["evidence"]["shared"]
    assert said["evidence"].pop("triage") == {**was["evidence"].pop("triage"), "reason": WITHHELD}
    assert said == was and (after["decision"], after["decider"], after["thresholds"]) == (
        before["decision"], before["decider"], before["thresholds"])
    assert b.sql("SELECT * FROM decision_evidence") == row


def proposal(b: Business, item: str) -> int:
    advance(b.p, item, "preparing", "awaiting_approval", now=b.now(), reason="Proposed: Zorvex.")
    version = state(b.p, item).version
    assert b.ask(usable, item, version)
    return version


@pytest.mark.parametrize("status", ["awaiting_approval", "preparing"])
def test_159_a_pending_proposal_is_superseded_and_unusable(b, status) -> None:
    item = asks(b)
    version = proposal(b, item)
    if status == "preparing":
        advance(b.p, item, "preparing", now=b.now())
        version += 1
    purge(b)
    now = seen(b, item)
    assert (now.version, now.cause) == (version + 1, f"superseded by purge {b.ask(latest_purge)}")
    assert now.status == ("open" if status == "awaiting_approval" else status)
    assert not b.ask(usable, item, version) and ZORVEX not in now.reason + now.statement
    for wanted in ("done", "handed_off", "awaiting_approval"):
        assert not b.ask(lambda c, w=wanted: transition(c, item, version, w, "", b.now()))
    assert [v.reason for v in b.ask(lambda c: readable_versions(c, item, current(c, item).audience))
            if ZORVEX in v.reason] == []


def test_159_so_is_one_that_rests_on_a_withheld_commitment(b) -> None:
    """Its own messages are untouched; its preparation could be shown the commitment (A34)."""
    promises(b, "m1", [Says(PROMISE, due=DUE)])
    other(b, "n1", body="Any news?")
    judge(b, "n1")
    item = item_of(b.p, "n1", OTHER)
    version = proposal(b, item)
    purge(b)
    assert not b.ask(usable, item, version)


def test_160_one_prepared_after_the_purge_is_usable(b) -> None:
    item = asks(b)
    purge(b)
    version = proposal(b, item)
    b.ask(migrate)
    purge_calendar(b)                                          # a purge of something else
    assert b.ask(usable, item, version) and state(b.p, item).status == "awaiting_approval"


# ══ 161, 162: with no record of what was shown ═══════════════════════════════

def unavailable(msg: str) -> NormalizedSignal:
    return NormalizedSignal(source=SOURCE, external_id=f"u:{msg}", kind="email.content_unavailable",
                            occurred_at=W, subject=None,
                            payload={"message_id": msg, "reason": "not found"})


@pytest.mark.parametrize("listed", [True, False], ids=["listed", "unlisted"])
def test_161_a_text_from_a_later_message_of_the_thread_is_withheld(b, listed) -> None:
    """m2's own content was never held, so no purge covers it."""
    receive(b, content("m1", sent=False, frm=ALICE, day=2, body=ASKED, thread="t1"))
    judge(b, "m1", Echo(work=False), SOURCE)
    receive(b, email("m2", sent=False, frm=ALICE, day=5, thread="t1")[0], unavailable("m2"))
    judge(b, "m2", None, SOURCE)
    item = item_of(b.p, "m2")
    assert ASKED in seen(b, item).statement
    if not listed:
        unlisted(b)
    purge(b)
    assert seen(b, item).statement == CHECK
    assert decision(b, "m2", SOURCE)["reason"] == WITHHELD


@pytest.mark.parametrize("listed", [True, False], ids=["listed", "unlisted"])
def test_162_one_from_an_unrelated_thread_of_the_same_party_is_not(b, listed) -> None:
    receive(b, content("m1", sent=False, frm=ALICE, day=2, body=ASKED, thread="t1"))
    judge(b, "m1", Echo(work=False), SOURCE)
    other(b, "n1", body="The Marlow order.")
    judge(b, "n1")
    if not listed:
        unlisted(b)
    purge(b)
    assert "The Marlow order." in seen(b, item_of(b.p, "n1", OTHER)).statement
    assert "The Marlow order." in decision(b, "n1")["reason"]


def test_a_later_member_of_the_item_withholds_its_unlisted_statement(b) -> None:
    """A29's third clause: the purged message joined the item another opened."""
    other(b, "n1", body="The Marlow order.")
    judge(b, "n1")
    item = item_of(b.p, "n1", OTHER)
    receive(b, content("m1", sent=False, frm=ALICE, day=9, body=ASKED, thread="t9"))
    judge(b, "m1", Echo(confirm=(item,)), SOURCE)
    assert item_of(b.p, "m1") == item
    purge(b)
    assert "The Marlow order." in seen(b, item).statement      # listed: it was not shown m1
    by_an_earlier_build(b)
    b.ask(migrate)
    assert seen(b, item).statement == CHECK
    assert decision(b, "n1")["reason"] == WITHHELD


class Both(Decider):
    """The message is work, and makes a promise."""

    def shared(self, request):
        said = super().shared(request)
        triage = dataclasses.replace(said.evidence.triage, answers=(
            ("work", "work"), ("promise", "promise")))
        return dataclasses.replace(said, work=True, statement="The Marlow order.",
                                   evidence=dataclasses.replace(said.evidence, triage=triage))


@pytest.mark.parametrize("listed", [True, False], ids=["listed", "unlisted"])
def test_so_it_does_a_commitments_unlisted_wording(b, listed) -> None:
    b.writer.says["n1"] = (Says("Send the Marlow list."),)
    other(b, "n1", sent=True)
    judge(b, "n1", Both())
    assert b.ask(lambda c: write_commitments(c, OTHER, "n1", b.writer, b.now())).settled
    receive(b, content("m1", sent=False, frm=ALICE, day=9, body=ASKED, thread="t9"))
    judge(b, "m1", Echo(confirm=(item_of(b.p, "n1", OTHER),)), SOURCE)
    if not listed:
        unlisted(b)
    purge(b)
    assert all(("Send the Marlow list." in r) == listed for r in readers(b))


@pytest.mark.parametrize("listed", [True, False], ids=["listed", "unlisted"])
def test_a_text_of_a_pass_shown_a_withheld_statement_is_withheld(b, listed) -> None:
    """A34: m1's item was only a candidate; the message joined nothing."""
    asks(b)
    other(b, "n1", body="The Marlow order.")
    judge(b, "n1")
    if not listed:
        unlisted(b)
    purge(b)
    assert seen(b, item_of(b.p, "n1", OTHER)).statement == CHECK
    assert decision(b, "n1")["reason"] == WITHHELD


# ══ 163–168: a chain, followed to its end ════════════════════════════════════

def chain(b: Business) -> tuple[str, str]:
    """m1 promises; n1's pass is shown the promise; n2 keeps it; n3's pass is shown n1's
    statement and no commitment.  The items n1 and n3 opened."""
    promises(b, "m1", [Says(PROMISE, due=DUE)])
    other(b, "n1", body="Any news?", day=5)
    judge(b, "n1")
    promises(b, "n2", [], does=FULFILLED, source=OTHER, day=6)
    other(b, "n3", body="And the invoice?", day=7)
    _, by = judge(b, "n3")
    [(_, context)] = by.contexts
    assert context.counterparty.open_commitments == () and PROMISE in by.words(context)
    return item_of(b.p, "n1", OTHER), item_of(b.p, "n3", OTHER)


@pytest.mark.parametrize("listed", [True, False], ids=["listed", "unlisted"])
def test_163_164_166_the_chain_is_withheld_and_what_is_structured_is_not(b, listed) -> None:
    first, second = chain(b)
    assert PROMISE in seen(b, first).statement and PROMISE in decision(b, "n3")["reason"]
    if not listed:
        unlisted(b)
    purge(b)
    assert seen(b, first).statement == seen(b, second).statement == CHECK
    assert decision(b, "n1")["reason"] == decision(b, "n3")["reason"] == WITHHELD
    assert decision(b, "n3")["decision"] == "opened"
    assert (seen(b, first).status, seen(b, second).status) == ("open", "open")
    (promise, due, status), versions = commitment(b)
    assert (promise, due[:10], status, versions) == (PROMISE, DUE, "fulfilled", 2)
    [_, entry] = [e.summary for e in b.ask(timeline, A_ID) if e.kind == "business_commitment"]
    assert entry == f"fulfilled: {WITHHELD_COMMITMENT}"
    assert ZORVEX not in shown_now(b)


def test_165_a_text_written_after_the_purge_for_the_same_party_is_shown(b) -> None:
    chain(b)
    purge(b)
    other(b, "n4", body="The Marlow order.", day=8)
    judge(b, "n4")
    assert "The Marlow order." in seen(b, item_of(b.p, "n4", OTHER)).statement
    assert "The Marlow order." in decision(b, "n4")["reason"]
    assert ZORVEX not in state(b.p, item_of(b.p, "n4", OTHER)).statement


def test_167_unlisted_a_partys_own_pass_is_reached_through_their_commitment(b) -> None:
    """The message is to Alice and Bob: the shared pass is shown no one's commitments, Alice's own
    is shown hers."""
    other(b, "n0", body="For Alice.", day=1)
    judge(b, "n0")                                             # an item only Alice may see
    promises(b, "m1", [Says(PROMISE, due=DUE)])
    other(b, "n1", sent=True, to=(ALICE, BOB), body="The Marlow order.", day=5)
    judge(b, "n1")
    alice = f"contact:{A_ID}"
    assert PROMISE in decision(b, "n1")["evidence"]["participants"][alice]["triage"]["reason"]
    unlisted(b)
    purge(b)
    after = decision(b, "n1")
    assert after["evidence"]["participants"][alice]["triage"]["reason"] == WITHHELD
    assert "The Marlow order." in after["reason"]
    assert "The Marlow order." in seen(b, item_of(b.p, "n1", OTHER)).statement


@pytest.mark.parametrize("listed", [True, False], ids=["listed", "unlisted"])
def test_168_a_list_without_the_commitment_keeps_the_text_readable(b, listed) -> None:
    """n1 was judged before the promise was recorded.  Without its list that cannot be told."""
    other(b, "n1", body="The Marlow order.", day=5)
    judge(b, "n1")
    promises(b, "m1", [Says(PROMISE, due=DUE)])
    if not listed:
        unlisted(b, "item", "decision")
    purge(b)
    item = seen(b, item_of(b.p, "n1", OTHER))
    assert ("The Marlow order." in item.statement) == listed
    assert (decision(b, "n1")["reason"] == WITHHELD) != listed
    assert (item.statement == CHECK) != listed


@pytest.mark.parametrize("listed", [True, False], ids=["listed", "unlisted"])
def test_the_reason_of_a_selection_is_withheld_with_what_it_was_shown(b, listed) -> None:
    """Selection is asked last, in the author's view, and shown two items by their statements."""
    asks(b, "m1", day=2)
    asks(b, "m3", day=3)
    pair = (item_of(b.p, "m1"), item_of(b.p, "m3"))

    def choose(request) -> SelectionAnswer:
        return SelectionAnswer((), EQUALLY_APPLICABLE, TriageEvidence(
            (), " / ".join(c.statement for c in request.context.candidates), "double", "double"))
    other(b, "n1", body="The Marlow order.")
    judge(b, "n1", Judge(confirm=pair, select=choose))

    def reason() -> str:
        return decision(b, "n1")["evidence"]["selections"][0]["reason"]
    assert ASKED in reason()
    keys = [json.loads(k) for (k,) in b.sql("SELECT key FROM derived_texts WHERE kind='decision'")]
    assert sorted(k[3] for k in keys if k[1] == "n1") == ["selection", "shared"]
    if not listed:
        unlisted(b)
    purge(b)
    assert reason() == WITHHELD


# ══ 169, 170: never an earlier wording ═══════════════════════════════════════

def test_169_170_the_words_are_the_last_setters_or_no_ones(b) -> None:
    promises(b, "n1", [Says("Send the Marlow list.", due=DUE)], source=OTHER, day=1)
    promises(b, "m2", [Says(PROMISE, due=LATER)], does=lambda c: (CHANGES, PROMISE), day=2)
    purge(b)
    now = readers(b)
    assert all(WITHHELD_COMMITMENT in r for r in now[:3])
    assert not any("Marlow list" in r or ZORVEX in r for r in (now[0], now[1], now[2]))
    assert "due Tuesday 9 February 2027" in now[-1] and "Marlow list" not in now[-1]
    entries = [e.summary for e in b.ask(timeline, A_ID) if e.kind == "business_commitment"]
    assert entries == ["open: Send the Marlow list.", f"open: {WITHHELD_COMMITMENT}"]
    promises(b, "n3", [Says("Send the Tarrant list.", due=LATER)],
             does=lambda c: (CHANGES, "Send the Tarrant list."), source=OTHER, day=6)
    [request] = [r for r in b.writer.matchings if b.writer.message(r) == "n3"]
    assert request.commitments[0].promise == WITHHELD_COMMITMENT
    assert all("Send the Tarrant list." in r for r in readers(b))


# ══ 141, against what was written before the purge ═══════════════════════════

def test_141_no_reader_is_given_what_was_written_before_the_purge(b, monkeypatch, capsys) -> None:
    b.ask(lambda c: activate(c, CAL))
    calendar_run(b, meeting())
    judge(b, meeting().external_id, Careless(confirm=()), CAL)
    promises(b, "m0", [Says(PROMISE, due=DUE)])
    asks(b)
    other(b, "n1", body="Any news?")
    judge(b, "n1")
    before = told(b, monkeypatch, capsys)
    for words in (ZORVEX, EVENT_WORDS):
        assert set(leaks(before, words)) >= {"statements", "memory", "timeline", "records"}
    purge(b)
    purge_calendar(b)
    other(b, "n2", body="And now?", day=8)
    b.writer.forget()
    said = told(b, monkeypatch, capsys)
    del said["statements"]                                     # the stored rows, read raw
    assert "And now?" in said["requests"]
    assert leaks(said, ZORVEX) == leaks(said, EVENT_WORDS) == []
    items = [seen(b, i) for (i,) in b.sql("SELECT id FROM work_items")]
    assert not [i for i in items if ZORVEX in i.statement or EVENT_WORDS in i.statement]


# ══ A purge recorded while something is judged ═══════════════════════════════

def nowhere(b: Business) -> None:
    """Nothing written since the purge repeats the purged words."""
    assert not b.sql("SELECT 1 FROM work_items WHERE opened_canonical IN ('n1','n9')")
    assert not b.sql(f"SELECT 1 FROM model_answers WHERE answer LIKE '%{ZORVEX}%'")


@pytest.mark.parametrize("shown", ["statement", "commitment"])
def test_a_purge_while_a_pass_reads_derived_text_voids_its_judgement(b, shown) -> None:
    """n1's own mailbox is untouched: all it is shown of m1 is what was written from it."""
    if shown == "statement":
        asks(b)
    else:
        promises(b, "m1", [Says(PROMISE, due=DUE)])
    other(b, "n1", body="Any news?")
    by = Echo(during=lambda: purge(b))
    out = b.ask(lambda c: discover(c, OTHER, "n1", by, b.now()))
    assert by.words(by.contexts[0][1]).count(ZORVEX) == 1
    assert out.status == "stale" and ZORVEX in by.words(by.contexts[0][1])
    nowhere(b)
    _, again = judge(b, "n1")
    assert ZORVEX not in again.words(again.contexts[0][1])
    assert ZORVEX not in state(b.p, item_of(b.p, "n1", OTHER)).statement


def test_a_purge_while_the_model_answers_keeps_no_answer(b, tmp_path) -> None:
    asks(b)
    script = TriageScript()
    fired: list[int] = []

    def during(request):
        if not fired:
            fired.append(1)
            purge(b)
        return script(request)
    receive(b, email("n9", sent=False, frm=ALICE, day=5, thread="t9")[0], unavailable("n9"))
    with models(tmp_path, triage=during) as m:
        assert decide_with(b.p, "n9", m, b.now()).status == "stale"
        assert b.sql("SELECT COUNT(*) FROM model_answers") == [(0,)]
        assert decide_with(b.p, "n9", m, b.now()).status == "decided"
    assert b.sql("SELECT COUNT(*) FROM model_answers")[0][0] > 0


def test_a_saved_selection_is_asked_again_when_a_statement_it_was_shown_is_withheld(b) -> None:
    """A31: its question names the two items, whose versions a purge does not change."""
    pair = (asks(b, "m1", day=2), asks(b, "m3", day=3))
    other(b, "n1", body="The Marlow order.")
    asked: list[Asked] = []

    def choose(request) -> SelectionAnswer:
        asked.append(request.basis)
        if len(asked) == 1:
            purge(b)
        return SelectionAnswer((), EQUALLY_APPLICABLE)

    def judged() -> str:
        return b.ask(lambda c: discover(c, OTHER, "n1", Judge(
            confirm=pair, select=choose), b.now())).status
    assert (judged(), judged()) == ("stale", "decided")
    before, after = asked
    assert before != after


def test_an_answer_is_kept_only_if_no_purge_was_recorded_since_it_was_asked(b) -> None:
    def ask(c, since: int) -> int:
        book, asked = AnswerBook(c), Asked(SOURCE, "m1", "shared", f"d{since}", since)
        book.offer(asked, "p", "m", None, Kept(ZORVEX, "model", ""))
        book.accept(asked)
        return c.execute("SELECT COUNT(*) FROM model_answers").fetchone()[0]
    asks(b)
    assert b.ask(ask, 0) == 1
    purge(b)
    assert b.ask(ask, 0) == 1 and b.ask(ask, b.ask(latest_purge)) == 2


@pytest.mark.parametrize("step", ["extract", "match"])
def test_a_purge_while_the_commitment_writer_answers_writes_nothing(b, step) -> None:
    """n1 is matched against m1's promise, whose words the purge withholds."""
    promises(b, "m1", [Says(PROMISE, due=DUE)])
    other(b, "n1", sent=True, day=6)
    writer = PromiseDouble({"n1": (Says("As before."),)}, {"n1": (CHANGES, "As before.")})
    judge(b, "n1", Decider("promise"))
    fail = writer.fail
    writer.fail = lambda kind, _: bool(kind == step and (setattr(writer, "fail", fail), purge(b)
                                                         )[0])

    def run(c):
        return write_commitments(c, OTHER, "n1", writer, b.now())
    kept = b.history(A_ID)
    assert b.ask(run).status == "stale" and b.history(A_ID) == kept
    assert b.ask(run).status == "written"
    assert writer.matchings[-1].commitments[0].promise == WITHHELD_COMMITMENT
    assert ZORVEX not in dumped(writer.matchings[-1])


def expanded(b: Business, item: str) -> None:
    """The item's audience grew, by someone the same party is identified as: its statement is owed
    again (E4), and the message may still be shown to everyone in it."""
    def widen(c) -> None:
        c.execute("BEGIN IMMEDIATE")
        now = current(c, item)
        [party] = now.audience
        restate_audience(c, item, now.kind, frozenset({"address:x@y.example"}), {}, b.now())
        c.execute("INSERT INTO work_item_identified VALUES (?,?,?,?)",
                  (item, "address:x@y.example", party[len("contact:"):], b.now()))
        c.execute("COMMIT")
    b.ask(widen)
    assert state(b.p, item).statement is None


class Restater(Writer):
    """Writes every message it is shown."""

    def __init__(self, during=None) -> None:
        super().__init__()
        self.during = during

    def restate(self, request):
        said = " / ".join(s.text for s in request.signals)
        if self.during:
            self.during()
        return said or "Nothing readable.", "restated"


def test_a_purge_while_a_statement_is_written_again_leaves_nothing_written_from_it(b) -> None:
    item = asks(b)
    expanded(b, item)
    assert not b.ask(lambda c: restate(c, item, Restater(lambda: purge(b)), b.now()))
    assert state(b.p, item).statement is None
    # Nothing is left to write one from: the rule's wording stands, and one is still owed (A59).
    assert not b.ask(lambda c: restate(c, item, Restater(), b.now()))
    assert b.ask(lambda c: neutralise(c, item, b.now()))
    assert state(b.p, item).statement == CHECK and b.ask(statement_owed, item)


def test_a_statement_written_again_before_the_purge_is_withheld(b) -> None:
    item = asks(b)
    expanded(b, item)
    assert b.ask(lambda c: restate(c, item, Restater(), b.now()))
    assert ASKED in seen(b, item).statement
    version = state(b.p, item).version
    [(shown,)] = b.sql("SELECT shown FROM derived_texts WHERE kind='item' AND key=?",
                       (json.dumps([item, version]),))
    assert json.loads(shown) == {"signals": [[SOURCE, "m1"]], "texts": []}
    purge(b)
    assert seen(b, item).statement == CHECK


# ══ The upgrade ══════════════════════════════════════════════════════════════

def test_an_earlier_builds_purge_withholds_everything_until_the_upgrade(b) -> None:
    """Then what it reaches, by the conservative rule, and what came after it is readable."""
    item = asks(b)
    promises(b, "m0", [Says(PROMISE, due=DUE)])
    version = proposal(b, item)
    purge(b)
    other(b, "n1", body="The Marlow order.")
    judge(b, "n1", Judge(confirm=(), statement="The Marlow order."))
    since = item_of(b.p, "n1", OTHER)
    by_an_earlier_build(b)
    b.sql("SELECT 1")
    assert seen(b, since).statement == seen(b, item).statement == CHECK
    assert b.ask(backlog)["purged"] == {"texts_withheld": 0, "restatements_owed": 0}
    b.ask(migrate)
    assert seen(b, since).statement == "The Marlow order."
    assert seen(b, item).statement == CHECK and not b.ask(usable, item, version)
    assert all(WITHHELD_COMMITMENT in r for r in readers(b))
    written = [b.sql(f"SELECT * FROM {t}") for t in FORGOTTEN[1:]]
    b.ask(migrate)
    assert [b.sql(f"SELECT * FROM {t}") for t in FORGOTTEN[1:]] == written


def test_the_records_are_append_only(b) -> None:
    import sqlite3
    asks(b)
    purge(b)
    for table in FORGOTTEN:
        for change in (f"DELETE FROM {table}", f"UPDATE {table} SET rowid=rowid"):
            with pytest.raises(sqlite3.IntegrityError):
                b.sql(change)


# ══ Memory, and what was recorded without the writer ═════════════════════════

def test_the_document_of_a_purged_message_is_retired_and_its_words_leave_memory(b) -> None:
    b.p.hindsight = Delta()
    promises(b, "m1", [Says(PROMISE, due=DUE)])
    receive(b, content("m2", sent=False, frm=ALICE, day=3, body=ASKED, thread="t2"))
    judge(b, "m2", None, SOURCE)
    b.p.run(clock=b.clock())
    docs = b.p.hindsight.docs(b.p.bank)
    assert f"sig:{SOURCE}:c:m2" in docs and ZORVEX in json.dumps(docs, default=str)

    def recalled() -> str:
        return json.dumps([(r.document_id, r.text) for r in b.ask(
            lambda c: recall_counterparty(c, b.p.hindsight, b.p.bank, A_ID, "?")).items])
    assert ZORVEX in recalled()
    purge(b)
    assert ZORVEX not in recalled()                            # though the server still holds it
    b.p.run(clock=b.clock())
    b.p.run(clock=b.clock())
    docs = b.p.hindsight.docs(b.p.bank)
    assert [d for d in docs if d.startswith("sig:") and d.endswith(("c:m1", "c:m2"))] == []
    assert ZORVEX not in json.dumps(docs, default=str)
    assert [d for d in docs if d.startswith("bc:")]            # the commitment is still known
    assert b.sql("SELECT COUNT(*) FROM hindsight_retirements WHERE document_id LIKE 'sig:%'"
                 )[0][0] >= 1
    assert ZORVEX not in recalled()


def test_what_was_recorded_without_the_writer_is_judged_by_its_source(b) -> None:
    """A commitment and an outcome from m1; the owner's own words of it stay."""
    receive(b, content("m1", sent=True, to=(ALICE,), day=1, body=ASKED))
    at = datetime(2026, 12, 21, tzinfo=UTC).isoformat()

    def write(c) -> None:
        for status in ("open", "fulfilled"):
            record_commitment(c, "c1", contact_id=A_ID, promise=PROMISE, status=status,
                              source_handle=f"sig:{SOURCE}:c:m1", derived_by="t", recorded_at=at)
        record_outcome(c, "o1", contact_id=A_ID, action_type="message.reply",
                       facets={"message_role": "answer"}, proposal=PROMISE, decision="approved", result="executed",
                       source_handle=f"sig:{SOURCE}:c:m1", decided_at=at, recorded_at=at,
                       owner_reason="Because I said so.")
    b.ask(write)
    purge(b)
    docs = b.ask(lambda c: {d["document_id"]: d["content"] for d in counterparty_documents(
        c, "s")})
    assert WITHHELD_COMMITMENT in docs["bc:c1"]
    assert f"Proposed: {WITHHELD}" in docs["outcome:o1"] and "Because I said so." in docs[
        "outcome:o1"]
    opened = b.ask(read_handle, "outcome:o1")["record"]
    assert (opened["proposal"], opened["decision"]) == (WITHHELD, "approved")
    assert ZORVEX not in json.dumps([b.ask(read_handle, f"bc:c1:v{n}") for n in (1, 2)])
