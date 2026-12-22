"""Fable's A36: a refresh owed after a deletion is settled by the confirmed completion of an
operation requested for it, in the order olo.db recorded, and never by comparing times (cases
171–174); and Fable's rulings on the choices made for A29–A35 (cases 175–180).

``Server`` keeps its operations and its clock as Hindsight 1.2.1 does: newest first, a request folded
into the refresh of that model still waiting to start, and the reply silent about it.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from olo.discovery.wording import CHECK
from olo.hindsight.client import HindsightError
from olo.memory.business_commitments import due_commitments, unsettled_counterparties
from olo.memory.documents import counterparty_documents
from olo.memory.mental_models import MENTAL_MODELS
from olo.memory.outcomes import record_outcome
from olo.memory.timeline import read_handle, timeline
from olo.projection import ProjectionConfig, run_projection_stage
from olo.promises.records import asserted_by
from olo.purges import WITHHELD, latest_purge
from olo.store import migrate
from tests.olo.memory.test_business_bank_stage import (
    BIZ,
    SOURCE,
    TwoBanks,
    build,
    clock,
    owner_fact,
)
from tests.olo.memory.test_vault import executor_config
from tests.olo.promise_doubles import Says
from tests.olo.test_s5_pipeline import Guard
from tests.olo.test_x2_a23_a24 import b as business
from tests.olo.test_x2_a29 import (
    DUE,
    LATER,
    NOW,
    OTHER,
    PROMISE,
    Judge,
    by_an_earlier_build,
    decision,
    item_of,
    judge,
    other,
    promises,
    purge,
    seen,
    unlisted,
)
from tests.olo.test_x2_canonical import A_ID
from tests.olo.test_x2_discovery import content
from tests.olo.test_x2_a23_a24 import receive
from tests.olo.test_x2_participants import ALICE, BOB
from tests.olo.test_x2_participants import SOURCE as MAIL

pytestmark = pytest.mark.not_integration

b = business
OPERATIONS, RESPONSES = (m["id"] for m in MENTAL_MODELS)
EVERY = [OPERATIONS, RESPONSES]


# ══ 171–174: what settles an owed refresh ════════════════════════════════════

class Server(TwoBanks):
    def __init__(self) -> None:
        super().__init__()
        self.time = clock()
        self.rows: list[dict] = []           # newest first
        self.asked: list[str] = []
        self.folds = ("pending",)
        self.arrives, self.reply_lost, self.unlistable = True, False, False

    def begin(self, model: str, status: str = "pending") -> str:
        op = f"srv-{len(self.rows) + 1}"
        self.rows.insert(0, {"id": op, "task_type": "refresh_mental_model",
                             "mental_model_id": model, "created_at": self.time.isoformat()})
        self.ops[op] = status
        return op

    def finish(self, *ops: str, status: str = "completed") -> None:
        for op in ops or [o for o, s in self.ops.items() if s in ("pending", "processing")]:
            self.ops[op] = status
            row = next(r for r in self.rows if r["id"] == op)
            if status == "completed":
                self.models[(BIZ, row["mental_model_id"])].update(
                    content="refreshed", last_refreshed_at=self.time.isoformat())

    def refresh_mental_model(self, model_id, bank_id=None):
        self.asked.append(model_id)
        op = None
        if self.arrives:
            op = next((r["id"] for r in self.rows if r["mental_model_id"] == model_id
                       and self.ops[r["id"]] in self.folds), None) or self.begin(model_id)
        if self.reply_lost:
            raise HindsightError("connection reset")
        return {"operation_id": op}

    def list_operations(self, limit=10, status=None, bank_id=None, offset=0, task_type=None):
        if task_type != "refresh_mental_model":
            return super().list_operations(limit, status, bank_id, offset, task_type)
        if self.unlistable:
            raise HindsightError("unavailable")
        rows = [{**r, "status": self.ops[r["id"]]} for r in self.rows]
        rows = sorted((r for r in rows if status in (None, r["status"])),
                      key=lambda r: r["created_at"], reverse=True)
        return {"operations": rows[offset:offset + limit], "total": len(rows)}


class Refreshing:
    """A business bank, projected, with one fact deleted from it whenever ``delete`` is called."""

    def __init__(self, tmp_path) -> None:
        self.conn = build(tmp_path)
        self.hs = Server()
        self.cfg = ProjectionConfig(client=self.hs, bank_id=BIZ, usage_guard=Guard(),
                                    role="business", enforced_config=executor_config(tmp_path),
                                    await_commitment=False)
        self.time = clock()                                    # Olo's clock
        for fact in ("hours", "parking"):
            owner_fact(self.conn, fact, f"About {fact}.")
        self.run()
        self.hs.asked.clear()

    def run(self, minutes: float = 1) -> str | None:
        self.time += timedelta(minutes=minutes)
        self.hs.time = self.time
        return run_projection_stage(self.conn, SOURCE, self.cfg,
                                    lambda: self.time).get("mental_models_refresh")

    def delete(self, fact: str) -> None:
        owner_fact(self.conn, fact, f"About {fact}.", retract=True,
                   stated_at="2026-12-11T09:00:00+00:00")

    @property
    def owed(self) -> bool:
        return self.conn.execute("SELECT COUNT(*) FROM hindsight_refresh_due").fetchone()[0] == 1


@pytest.fixture
def r(tmp_path):
    world = Refreshing(tmp_path)
    yield world
    world.conn.close()


@pytest.mark.parametrize("back", [0, 0.05, 0.7, 3600], ids=lambda s: f"back_{s}s")
def test_171_completion_settles_whatever_the_clock_did(r, back) -> None:
    """The server finishes a moment after the request, by a clock that has stepped back since."""
    r.delete("hours")
    assert r.run() == "owed" and r.hs.asked == EVERY
    r.hs.time = r.time - timedelta(seconds=back)
    r.hs.finish()
    r.time -= timedelta(seconds=back)
    assert r.run(0) == "done" and not r.owed
    assert r.run() is None and r.hs.asked == EVERY


@pytest.mark.parametrize("beyond", [False, True], ids=["in_the_list", "beyond_the_list"])
def test_a_request_folded_into_an_old_operation_put_back_settles_nothing(
        r, monkeypatch, beyond) -> None:
    """An operation that had ended, and is running again when the request arrives, was started
    before it: also where it is older than every one noted, so that no list named it."""
    from olo.hindsight import refresh
    old = {model: r.hs.begin(model, "completed") for model in EVERY}
    for _ in range(refresh._NOTED if beyond else 1):
        r.hs.time += timedelta(milliseconds=1)
        r.hs.begin("another", "completed")
    r.hs.folds = ("processing",)
    listed = refresh._listed

    def then_requeued(*args):
        found = listed(*args)
        r.hs.ops.update(dict.fromkeys(old.values(), "processing"))
        assert beyond != (old[EVERY[0]] in found.refreshes)
        return found
    monkeypatch.setattr(refresh, "_listed", then_requeued)
    r.delete("hours")
    assert r.run() == "owed" and r.hs.asked == EVERY
    monkeypatch.setattr(refresh, "_listed", listed)
    r.hs.finish(*old.values())
    assert r.run() == "owed" and r.owed and r.hs.asked == EVERY * 2     # asked for again
    r.hs.finish()
    assert r.run() == "done" and not r.owed


@pytest.mark.parametrize("back", [0, 600], ids=["steady", "stepped_back"])
def test_172_an_operation_requested_before_the_deletion_settles_nothing(r, back) -> None:
    """By a clock that stepped back, that request even looks later than the deletion."""
    r.delete("hours")
    r.run()
    before = list(r.hs.ops)
    r.time -= timedelta(seconds=back)
    r.delete("parking")
    assert r.run(0) == "waiting" and r.hs.asked == EVERY       # none beside the running ones
    r.hs.finish(*[op for op in before if op.startswith("srv-")])
    assert r.run(0) == "owed" and r.owed and r.hs.asked == EVERY * 2
    r.hs.finish()
    assert r.run() == "done" and not r.owed


@pytest.mark.parametrize("known", [False, True], ids=["the_servers_own", "one_olo_knew"])
@pytest.mark.parametrize("before,state", [
    ("processing", "processing"), ("processing", "completed"), ("pending", "processing"),
    ("processing", "requeued"), ("processing", "unreadable"), ("completed", "completed")])
def test_173_a_request_folded_into_one_already_started_settles_nothing(r, before, state,
                                                                        known) -> None:
    """*before* when Olo listed it, *state* when it asked after the request; and more than a page
    of the other model's refreshes are newer than one still in flight."""
    r.hs.folds = ("pending", "processing", "completed")
    r.delete("hours")
    status = r.hs.get_operation_status
    running = r.hs.begin(OPERATIONS, before)
    if before != "completed":
        for _ in range(101):
            r.hs.ops[r.hs.begin(RESPONSES)] = "failed"
    if known:
        r.conn.execute("INSERT INTO hindsight_operations (operation_id, bank_id, source,"
                       " submitted_at, doc_count, prose_count, status, kind) VALUES"
                       " (?,?,'',?,0,0,'completed','mental_model')",
                       (running, BIZ, r.time.isoformat()))
        r.conn.commit()

    def asked_after(op, bank_id=None):
        if op != running or not r.hs.asked:
            return status(op, bank_id=bank_id)
        if state == "unreadable":
            raise HindsightError("timed out")
        return {"status": "pending", "retry_count": 1} if state == "requeued" else {
            "status": state}
    r.hs.get_operation_status = asked_after
    assert r.run() == "owed" and r.hs.asked == EVERY
    r.hs.get_operation_status = status
    r.hs.folds = ("pending",)
    r.hs.finish()
    assert r.run() == "owed" and r.owed
    assert r.hs.asked == [*EVERY, OPERATIONS]                  # that model alone, once more
    r.hs.finish()
    assert r.run() == "done" and r.hs.asked == [*EVERY, OPERATIONS]


def test_173_one_folded_into_a_refresh_still_waiting_to_start_settles_it(r) -> None:
    r.delete("hours")
    waiting = r.hs.begin(OPERATIONS)
    assert r.run() == "owed" and r.hs.asked == EVERY
    assert [row["id"] for row in r.hs.rows if row["mental_model_id"] == OPERATIONS] == [waiting]
    r.hs.finish()
    assert r.run() == "done" and r.hs.asked == EVERY


def test_174_with_no_confirmation_it_is_asked_again_after_the_timeout(r) -> None:
    """The reply was lost and the server has no operation for it."""
    r.hs.reply_lost, r.hs.arrives = True, False
    r.delete("hours")
    r.run()
    r.hs.reply_lost, r.hs.arrives = False, True
    for minutes in (1, 30, 28):
        assert r.run(minutes) == "requested" and r.owed and r.hs.asked == EVERY
    assert r.run(2) == "owed" and r.owed and r.hs.asked == EVERY * 2
    r.hs.finish()
    assert r.run() == "done"


def test_174_one_still_running_past_the_timeout_is_joined_by_no_other(r) -> None:
    """A timeout settles nothing, and a second refresh could be overwritten by the first (§5)."""
    r.delete("hours")
    r.run()
    for minutes in (61, 600):
        assert r.run(minutes) == "waiting" and r.owed and r.hs.asked == EVERY
    r.hs.finish(status="failed")
    assert r.run() == "owed" and r.hs.asked == EVERY * 2


def test_a_lost_reply_is_never_matched_to_what_another_request_began(r) -> None:
    r.hs.reply_lost, r.hs.arrives = True, False
    r.delete("hours")
    r.run()
    r.hs.reply_lost, r.hs.arrives = False, True
    theirs = r.hs.begin(OPERATIONS, "completed")
    r.conn.execute("INSERT INTO hindsight_operations (operation_id, bank_id, source, submitted_at,"
                   " doc_count, prose_count, status, kind) VALUES"
                   " (?,?,'',?,0,0,'completed','mental_model')", (theirs, BIZ, r.time.isoformat()))
    r.conn.commit()
    assert r.run() == "requested" and r.owed
    assert r.conn.execute("SELECT COUNT(*) FROM hindsight_operations WHERE operation_id LIKE"
                          " 'intent:%'").fetchone()[0] == 2


@pytest.mark.parametrize("gone", [False, True], ids=["listed", "no_longer_listed"])
def test_a_lost_reply_is_never_matched_to_an_older_operation(r, gone) -> None:
    """The server's clock was ahead when it began them, so they look newer than the request; and
    when the oldest noted is no longer listed, one below it cannot be told from a new one."""
    r.delete("hours")
    unnoted = [r.hs.begin(m, "completed") for m in EVERY]
    r.hs.time = r.time + timedelta(minutes=10)
    older = [r.hs.begin(m, "completed") for m in EVERY * 50]
    r.hs.reply_lost, r.hs.arrives = True, False
    r.run()
    r.hs.reply_lost, r.hs.arrives = False, True
    if gone:
        r.hs.rows = [row for row in r.hs.rows if row["id"] != older[0]]
    assert r.run() == "requested" and r.owed
    assert not r.conn.execute("SELECT 1 FROM hindsight_operations WHERE operation_id IN"
                              " (SELECT value FROM json_each(?))",
                              (json.dumps(older + unnoted),)).fetchone()


def test_a_lost_reply_is_matched_to_neither_of_two_new_operations(r) -> None:
    """The server began one of its own at the same time: which was requested is not known."""
    r.delete("hours")
    r.hs.reply_lost, real = True, r.hs.begin

    def begin(model, status="pending"):
        if model == OPERATIONS:
            real(model, "completed")
        return real(model, status)
    r.hs.begin = begin
    r.run()
    r.hs.reply_lost, r.hs.begin = False, real
    r.hs.finish()
    assert r.run() == "requested" and r.owed and r.hs.asked == EVERY
    assert r.run(61) == "owed" and r.hs.asked == [*EVERY, OPERATIONS]


@pytest.mark.parametrize("back", [0, 0.4, 7200], ids=lambda s: f"back_{s}s")
@pytest.mark.parametrize("already", [1, 60], ids=["few_before", "more_than_a_page_before"])
def test_a_lost_reply_is_matched_to_the_operation_it_began(r, back, already) -> None:
    """After the server's clock stepped back it lists the new one below older ones."""
    old = []
    for n in range(already):
        r.hs.time = r.time - timedelta(hours=already - n)
        old += [r.hs.begin(m, "completed") for m in EVERY]
    r.delete("hours")
    r.hs.reply_lost = True
    real = r.hs.begin

    def begin(model, status="pending"):
        r.hs.time = r.time - timedelta(seconds=back)
        return real(model, status)
    r.hs.begin = begin
    r.run()
    r.hs.reply_lost = False
    r.hs.finish()
    assert r.run() == "done" and r.hs.asked == EVERY
    assert not r.conn.execute("SELECT 1 FROM hindsight_operations WHERE operation_id IN"
                              " (SELECT value FROM json_each(?))", (json.dumps(old),)).fetchone()


def test_nothing_is_requested_while_the_order_could_not_be_shown(r) -> None:
    r.delete("hours")
    r.hs.unlistable = True
    r.run()
    assert r.owed and r.hs.asked == []
    r.hs.unlistable = False
    assert r.run() == "owed" and r.hs.asked == EVERY


def test_an_operation_the_server_does_not_name_settles_nothing(r) -> None:
    r.delete("hours")
    r.hs.arrives = False
    r.run()
    r.hs.arrives = True
    assert r.run() == "owed" and r.hs.asked == EVERY * 2


def test_no_refresh_is_requested_before_the_learned_memory_is_cleared(r) -> None:
    """The clear waits for a consolidation the server is running (§5); a refresh begun before it
    would be over what the deletion left, and would settle the requirement."""
    r.hs.server_consolidations.append((BIZ, "theirs"))
    r.hs.ops["theirs"] = "processing"
    r.delete("hours")
    assert r.run() == "waiting" and r.owed and r.hs.asked == []
    r.hs.ops["theirs"] = "completed"
    r.run()
    assert r.hs.asked == EVERY


def test_only_the_model_whose_refresh_failed_is_asked_for_again(r) -> None:
    r.delete("hours")
    r.run()
    first = {row["mental_model_id"]: row["id"] for row in r.hs.rows}
    r.hs.finish(first[OPERATIONS])
    r.hs.finish(first[RESPONSES], status="failed")
    assert r.run() == "owed" and r.hs.asked == [*EVERY, RESPONSES]
    r.hs.finish()
    assert r.run() == "done"


def test_an_earlier_builds_lost_reply_is_matched_to_nothing(r) -> None:
    """What the server listed before that request was not recorded."""
    r.hs.reply_lost, r.hs.arrives = True, False
    r.delete("hours")
    r.run()
    r.hs.reply_lost, r.hs.arrives = False, True
    r.conn.execute("ALTER TABLE hindsight_operations DROP COLUMN listed_before")
    r.conn.commit()
    migrate(r.conn)
    for model in EVERY:
        r.hs.begin(model, "completed")
    assert r.run() == "waiting" and r.owed and r.hs.asked == EVERY
    assert r.run(61) == "owed" and r.hs.asked == EVERY * 2


def test_an_earlier_builds_request_settles_nothing_after_the_upgrade(r) -> None:
    """It did not record whether what it named had already started."""
    r.delete("hours")
    r.run()
    r.conn.execute("ALTER TABLE hindsight_operations DROP COLUMN listed_before")
    r.conn.commit()
    migrate(r.conn)
    r.hs.finish()
    assert r.run() == "owed" and r.hs.asked == EVERY * 2
    migrate(r.conn)
    r.hs.finish()
    assert r.run() == "done"


# ══ 175–180: the rulings on what was built for A29–A35 ═══════════════════════

@pytest.mark.parametrize("to,withheld", [((ALICE,), True), ((ALICE, BOB), False)],
                         ids=["175_one_party", "176_two_parties"])
def test_175_176_the_shared_pass_of_a_message_to_one_party_is_that_partys(b, to, withheld) -> None:
    """The pass wrote no word of the promise: that it could have been shown it is enough."""
    promises(b, "m1", [Says(PROMISE, due=DUE)])
    other(b, "n2", sent=True, to=to, body="The Marlow order.", day=5)
    judge(b, "n2", Judge(confirm=(), work=False, statement="The Marlow order."))
    assert decision(b, "n2")["reason"] == "The Marlow order."
    other(b, "n1", sent=True, to=to, body="The Marlow order.", day=6)
    judge(b, "n1", Judge(confirm=(), statement="The Marlow order."))
    item = item_of(b.p, "n1", OTHER)
    unlisted(b)
    assert seen(b, item).statement == "The Marlow order."
    purge(b)
    assert (seen(b, item).statement == CHECK) == withheld
    for msg in ("n1", "n2"):                                # n2 was shown no item, and opened none
        assert (decision(b, msg)["reason"] == WITHHELD) == withheld


def owes_a_replay(b) -> None:
    promises(b, "m2", [Says(PROMISE, due=DUE)], day=4)
    promises(b, "n1", [Says("The Marlow parcel.", due=LATER)], source=OTHER, day=1)
    assert b.ask(unsettled_counterparties) == {A_ID}


def gaps_with(b, contact: str) -> list:
    return [e for e in b.ask(timeline, contact) if e.kind == "information_gap"]


def test_177_the_replay_of_a_purged_message_is_closed_and_covers_no_one(b) -> None:
    owes_a_replay(b)
    stands = b.ask(asserted_by, MAIL, "m2"), b.history(A_ID)
    asked = b.writer.asked("m2")
    covering = b.sql("SELECT COUNT(*) FROM commitment_outcomes WHERE contacts LIKE ?",
                     (f"%{A_ID}%",))
    assert stands[0] and not gaps_with(b, A_ID)
    purge(b)
    [(closing, cause, result, contacts, unresolved)] = b.sql(
        "SELECT id, cause, result, contacts, unresolved FROM commitment_outcomes WHERE"
        " canonical_id='m2' ORDER BY id DESC LIMIT 1")
    assert (cause, result) == (f"purge:{b.ask(latest_purge)}", "nothing")
    assert json.loads(contacts) == [] == json.loads(unresolved)
    assert b.sql("SELECT COUNT(*) FROM commitment_assertions WHERE outcome_id=?",
                 (closing,)) == [(0,)]
    assert (b.ask(asserted_by, MAIL, "m2"), b.history(A_ID)) == stands
    assert b.sql("SELECT COUNT(*) FROM commitment_outcomes WHERE contacts LIKE ?",
                 (f"%{A_ID}%",)) == covering
    assert not b.ask(unsettled_counterparties) and b.writer.asked("m2") == asked
    assert len(gaps_with(b, A_ID)) == 1


def test_178_its_counterpartys_due_commitment_is_eligible_to_fire(b) -> None:
    """Eligible under A6.  That it fires is shown by tests/olo/test_x2_clock.py."""
    owes_a_replay(b)
    assert b.ask(due_commitments, NOW) == []
    purge(b)
    assert len(b.ask(due_commitments, NOW)) == 2


def test_179_text_with_no_order_against_a_purge_is_withheld(b) -> None:
    """n0 was stored before that purge, and judged after it; n1 was first stored after it."""
    receive(b, content("m1", sent=False, frm=ALICE, day=2, body="Hello.", thread="t1"))
    other(b, "n0", body="The Marlow parcel.", day=3)
    promises(b, "m2", [Says(PROMISE, due=DUE)], day=4)
    purge(b)
    said = Judge(confirm=(), statement="The Marlow order.")
    judge(b, "n0", said)
    other(b, "n1", body="The Marlow order.")
    judge(b, "n1", said)
    by_an_earlier_build(b)
    b.ask(migrate)
    assert seen(b, item_of(b.p, "n0", OTHER)).statement == CHECK
    assert seen(b, item_of(b.p, "n1", OTHER)).statement == "The Marlow order."
    assert b.sql("SELECT COUNT(*) FROM work_restatements_owed") == [(1,)]


def test_180_the_owners_typed_reason_is_read_and_the_proposal_is_not(b) -> None:
    promises(b, "m1", [Says(PROMISE, due=DUE)])
    at = datetime.fromisoformat("2026-12-21T00:00:00+00:00").isoformat()
    b.ask(lambda c: record_outcome(
        c, "o1", contact_id=A_ID, action_type="message.reply", facets={"message_role": "answer"},
        proposal=PROMISE, decision="approved", result="executed", source_handle=f"sig:{MAIL}:c:m1",
        decided_at=at, recorded_at=at, owner_reason="Because I said so."))
    purge(b)
    document = {d["document_id"]: d["content"] for d in b.ask(counterparty_documents, "s")}[
        "outcome:o1"]
    opened = json.dumps(b.ask(read_handle, "outcome:o1"), default=str)
    for read in (document, opened):
        assert "Because I said so." in read and WITHHELD in read and PROMISE not in read
