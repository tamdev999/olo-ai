"""X2 Stage 1 replacement remediation: Olo never retains a changed rendering over an existing
Hindsight document (§5 Replacement; Fable's replacement decision; olo.hindsight_replace).

The real-model verification of f3fa3b9e8e showed a context-only change confirmed under an
unchanged document id leaving the earlier rendering's facts and observations recallable:
Hindsight 1.2.1's delta retain keeps the facts of unchanged chunk text.  ``Delta`` models exactly
that behaviour, so each test here fails on that candidate for the reason the real server did.

Covered: context, metadata, tag, entity, observation-scope, strategy and content changes; an
identical retry versus a changed rendering; the one-time upgrade of earlier confirmations;
interrupted deletion and retention, a lost reply, an operation still in flight, budget and cap
stops; reconciliation drift;
projection lease loss; the business bank's refresh obligation; observations citing several
documents.  Synthetic data and in-process doubles only."""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from olo.memory.recall import recall_business, recall_counterparty
from olo.projection import (
    PROSE_STRATEGY,
    STRUCTURED_STRATEGY,
    ProjectionConfig,
    ProjectionLimits,
    run_projection_stage,
)
from olo.store import LeaseLost, connect
from tests.olo.memory.test_business_bank_stage import TwoBanks
from tests.olo.memory.world import build, owner_fact
from tests.olo.test_s5_pipeline import Guard, Pipeline
from tests.olo.test_x1_remediation import BIZ, CP, both_cfg, clock, run_business
from tests.olo.test_x2_participants import (
    ALICE,
    CAROL,
    NAMES,
    SOURCE,
    contact,
    crm,
    dispute,
    handle,
    identity,
    mail,
    resolve,
    with_conn,
)

pytestmark = pytest.mark.not_integration

AT = datetime(2024, 2, 1, tzinfo=UTC)
ALICE_ID = "cid_a1ce0000000000000001"


class Delta(TwoBanks):
    """The S5 double with Hindsight 1.2.1's retain semantics for facts: a document retained
    again keeps the facts of its unchanged text — only their labels follow the new rendering —
    while changed text is extracted afresh; deleting a document removes its facts and every
    observation citing them (``keep_partial``: an observation whose other sources remain is
    kept, still citing the deleted fact).  ``calls`` is the order of deletions and retains."""

    def __init__(self) -> None:
        super().__init__()
        self.facts: dict[tuple[str, str], list[dict]] = {}
        self.observations: dict[str, list[dict]] = {}
        self.extractions: list[tuple[str, str]] = []
        self.calls: list[tuple[str, str, str]] = []
        self.keep_partial = False
        self.delete_error: Exception | None = None
        self.raise_after_write = False
        self._n = 0

    def retain(self, items, *, operation_id, async_, bank_id):
        out = super().retain(items, operation_id=operation_id, async_=async_, bank_id=bank_id)
        for item in items:
            key = (bank_id, item["document_id"])
            self.calls.append(("retain", bank_id, item["document_id"]))
            kept = self.facts.get(key)
            if kept and kept[0]["chunk"] == item["content"]:
                for f in kept:                     # delta retain: the facts stay, relabelled
                    f["tags"] = list(item.get("tags", []))
                continue
            self.extractions.append(key)
            self._n += 1
            self.facts[key] = [{"id": f"f{self._n}", "chunk": item["content"],
                                "text": f"{item.get('context', '')} | {item['content']}",
                                "tags": list(item.get("tags", [])),
                                "document_id": item["document_id"]}]
        if self.raise_after_write:
            raise ConnectionError("reply lost")
        return out

    def delete_document(self, document_id, bank_id=None):
        if self.delete_error is not None:
            raise self.delete_error
        out = super().delete_document(document_id, bank_id=bank_id)
        self.calls.append(("delete", bank_id, document_id))
        gone = {f["id"] for f in self.facts.pop((bank_id, document_id), [])}
        self.observations[bank_id] = [
            o for o in self.observations.get(bank_id, [])
            if not set(o["sources"]) & gone or (self.keep_partial and set(o["sources"]) - gone)]
        return out

    def observe(self, bank_id: str, text: str, *docs: str) -> str:
        """An observation consolidated from the facts of *docs*, scoped as the first one."""
        src = [f for d in docs for f in self.facts[(bank_id, d)]]
        oid = f"o{len(self.observations.get(bank_id, [])) + 1}"
        self.observations.setdefault(bank_id, []).append(
            {"id": oid, "text": text, "sources": [f["id"] for f in src], "tags": src[0]["tags"]})
        return oid

    def fact_ids(self, bank_id: str, doc: str) -> set[str]:
        return {f["id"] for f in self.facts.get((bank_id, doc), [])}

    def recall(self, query, *, bank_id=None, tags=None, **_kw):
        wanted = set(tags or [])
        facts = [f for (b, _), fs in self.facts.items() if b == bank_id for f in fs]
        results = [{"id": f["id"], "type": "world", "text": f["text"],
                    "document_id": f["document_id"], "tags": f["tags"]}
                   for f in facts if wanted <= set(f["tags"])]
        results += [{"id": o["id"], "type": "observation", "text": o["text"], "tags": o["tags"],
                     "source_fact_ids": o["sources"]}
                    for o in self.observations.get(bank_id, []) if wanted <= set(o["tags"])]
        return {"results": results,
                "source_facts": {f["id"]: {"document_id": f["document_id"]} for f in facts}}


def deleted_before_retained(hs: Delta, bank: str, doc: str) -> bool:
    """The last retain of *doc* came after a deletion of it, with no retain in between."""
    mine = [c for c, b, d in hs.calls if b == bank and d == doc]
    return len(mine) >= 2 and mine[-2:] == ["delete", "retain"]


# ── Any fingerprinted change, generically, at stage level ─────────────────────

def item(**over) -> dict:
    base = {"document_id": "doc:a", "content": "Order ORD-1 ships on 10 April.",
            "context": "Email sent · sender: the business · recipient: Alyce Abel",
            "timestamp": "2024-03-01T09:00:00+00:00", "tags": ["ent:cid_a", "ym:2024-03"],
            "entities": [{"text": "cid_a", "type": "person"}],
            "metadata": {"kind": "email.content", "render_version": "2"},
            "observation_scopes": [["ent:cid_a", "ym:*"], ["ent:cid_a"]],
            "strategy": STRUCTURED_STRATEGY}
    return {**base, **over}


@pytest.fixture
def db(tmp_path):
    from olo.store import migrate
    c = connect(tmp_path / "olo.db")
    migrate(c)
    yield c
    c.close()


def stage(db, hs, monkeypatch, items, guard=None, at=None, **limits) -> dict:
    """The counterparty stage over exactly *items* (olo.db's desired set, as every reader
    computes it)."""
    monkeypatch.setattr("olo.projection.desired_documents", lambda *a, **k: [dict(i) for i in items])
    monkeypatch.setattr("olo.projection.desired_all", lambda *a, **k: [dict(i) for i in items])
    cfg = ProjectionConfig(client=hs, bank_id=CP, usage_guard=guard or Guard(),
                           limits=ProjectionLimits(**limits), await_commitment=False)
    return run_projection_stage(db, SOURCE, cfg, at or clock())


def status(db, doc: str = "doc:a") -> str:
    return db.execute("SELECT status FROM hindsight_projection WHERE bank_id=? AND signal_id=?",
                      (CP, doc)).fetchone()[0]


def outbox(db, doc: str = "doc:a") -> tuple:
    """``(status, server basis)`` (olo.hindsight_replace)."""
    return tuple(db.execute("SELECT status, server_basis FROM hindsight_projection WHERE"
                            " bank_id=? AND signal_id=?", (CP, doc)).fetchone())


CHANGES = {
    "context": {"context": "Email sent · sender: the business · recipient: Alice Able"},
    "metadata": {"metadata": {"kind": "email.content", "render_version": "3"}},
    "tags": {"tags": ["ent:cid_a", "ym:2024-03", "ledger:current"]},
    "entities": {"entities": [{"text": "cid_b", "type": "person"}]},
    "observation_scopes": {"observation_scopes": [["ent:cid_a"]]},
    "strategy": {"strategy": PROSE_STRATEGY},
    "content": {"content": "Order ORD-1 ships on 12 April."},
}


class TestAnyFingerprintedChange:
    @pytest.mark.parametrize("attribute", sorted(CHANGES))
    def test_a_changed_rendering_is_deleted_then_retained_and_extracted_anew(
            self, db, monkeypatch, attribute) -> None:
        hs = Delta()
        stage(db, hs, monkeypatch, [item()])
        first = hs.fact_ids(CP, "doc:a")
        assert first and status(db) == "confirmed"
        counts = stage(db, hs, monkeypatch, [item(**CHANGES[attribute])])
        assert deleted_before_retained(hs, CP, "doc:a")
        assert not hs.fact_ids(CP, "doc:a") & first              # every original fact is gone
        assert hs.extractions.count((CP, "doc:a")) == 2           # a full extraction
        assert status(db) == "confirmed" and counts["replaced"] == 1

    def test_an_unchanged_rendering_is_neither_deleted_nor_retained(self, db, monkeypatch) -> None:
        hs = Delta()
        stage(db, hs, monkeypatch, [item()])
        stage(db, hs, monkeypatch, [item()])
        assert [c for c, _, _ in hs.calls] == ["retain"]

    def test_a_new_document_is_read_absent_and_never_deleted(self, db, monkeypatch) -> None:
        hs = Delta()
        stage(db, hs, monkeypatch, [item()])
        status, basis = outbox(db)
        assert hs.deleted == [] and status == "confirmed"
        assert basis not in (None, "absent")                      # its own fingerprint

    def test_a_copy_olo_never_tracked_is_deleted_before_the_first_retain(
            self, db, monkeypatch) -> None:
        """Never infer what the server holds from the id alone: a document left on the server
        (no outbox row) is deleted and confirmed absent before Olo's rendering is retained."""
        hs = Delta()
        hs.ensure_bank(CP)
        hs.retain([item(context="left behind")], operation_id="old", async_=True, bank_id=CP)
        stray = hs.fact_ids(CP, "doc:a")
        stage(db, hs, monkeypatch, [item()])
        assert deleted_before_retained(hs, CP, "doc:a")
        assert not hs.fact_ids(CP, "doc:a") & stray


class TestRetries:
    def test_a_failed_retain_is_retried_in_place_with_the_identical_rendering(
            self, db, monkeypatch) -> None:
        hs = Delta()
        hs.next_status = "failed"
        stage(db, hs, monkeypatch, [item()])
        assert status(db) == "failed"
        hs.next_status = "completed"
        stage(db, hs, monkeypatch, [item()])
        assert [c for c, _, _ in hs.calls] == ["retain", "retain"]   # no deletion
        assert status(db) == "confirmed"

    def test_a_lost_reply_is_polled_to_its_terminal_status_and_never_deleted(
            self, db, monkeypatch) -> None:
        """The server accepted the retain and its reply was lost: its outcome is unknown, so
        it is polled, never recorded failed (§5 Unsettled operations; X2 Technical B2)."""
        hs = Delta()
        hs.raise_after_write = True
        counts = stage(db, hs, monkeypatch, [item()])
        assert counts["failed"] == 0 and status(db) == "confirmed"
        hs.raise_after_write = False
        stage(db, hs, monkeypatch, [item()])
        assert [c for c, _, _ in hs.calls] == ["retain"] and status(db) == "confirmed"

    def test_a_changed_rendering_after_a_failed_retain_is_deleted_first(
            self, db, monkeypatch, tmp_path) -> None:
        """The failed retain may have written part of the earlier rendering.  A worker's
        'failed' does not prove nothing more is written (§5 Unsettled operations), so the
        replacement follows a Hindsight restart (tests/olo/test_x2_async_operations.py)."""
        from tests.olo.test_x2_async_operations import StandIn, at
        sup = StandIn(db, tmp_path / "businesses" / "biz")
        try:
            sup.start(-60)
            hs = Delta()
            hs.next_status = "failed"
            stage(db, hs, monkeypatch, [item()])
            hs.next_status = "completed"
            sup.restart(30)
            stage(db, hs, monkeypatch, [item(**CHANGES["context"])], at=lambda: at(60))
        finally:
            sup.close()
        assert deleted_before_retained(hs, CP, "doc:a")
        assert all("Alyce" not in f["text"] for f in hs.facts[(CP, "doc:a")])

    def test_a_retain_over_another_rendering_is_refused_at_the_write(self, db) -> None:
        from olo.hindsight_replace import ABSENT, ReplacementRefused, admit
        db.execute("INSERT INTO hindsight_projection (signal_id, bank_id, content_sha256,"
                   " operation_id, status, server_basis) VALUES ('doc:a', ?, 'fp1', 'o1',"
                   " 'confirmed', 'fp1'), ('doc:b', ?, 'fp1', 'o1', 'failed', NULL),"
                   " ('doc:c', ?, '', '', 'failed', ?)", (CP, CP, CP, ABSENT))
        for doc, fp in (("doc:a", "fp2"), ("doc:b", "fp1"), ("doc:z", "fp1")):
            with pytest.raises(ReplacementRefused):
                admit(db, CP, doc, fp, "o2")
        admit(db, CP, "doc:a", "fp1", "o2")                   # the identical rendering
        admit(db, CP, "doc:c", "fp3", "o2")                   # confirmed absent
        assert outbox(db, "doc:c") == ("pending", "fp3")


# ── Interruption, lost replies, budget and caps ───────────────────────────────

class TestInterruption:
    def test_a_failed_deletion_retains_nothing_and_the_next_run_completes(
            self, db, monkeypatch) -> None:
        from olo.hindsight.client import HindsightAPIError
        hs = Delta()
        stage(db, hs, monkeypatch, [item()])
        hs.delete_error = HindsightAPIError("unavailable", status_code=503)
        counts = stage(db, hs, monkeypatch, [item(**CHANGES["context"])])
        assert counts["replace_deferred"] == 1 and counts["submitted"] == 0
        from olo.health import PROJECTION_DEGRADED, _nonzero
        assert "replace_deferred" in _nonzero(counts, PROJECTION_DEGRADED)    # health: degraded
        assert [c for c, _, _ in hs.calls] == ["retain"]          # nothing over the old copy
        assert status(db) == "confirmed"                       # the old, now stale, rendering
        hs.delete_error = None
        stage(db, hs, monkeypatch, [item(**CHANGES["context"])])
        assert deleted_before_retained(hs, CP, "doc:a")

    def test_an_interruption_after_the_deletion_resumes_without_a_duplicate(
            self, db, monkeypatch) -> None:
        import olo.hindsight_replace as replace
        hs = Delta()
        stage(db, hs, monkeypatch, [item()])
        real = replace._record_absent
        monkeypatch.setattr(replace, "_record_absent",
                            lambda *a: (_ for _ in ()).throw(RuntimeError("power cut")))
        with pytest.raises(RuntimeError):
            stage(db, hs, monkeypatch, [item(**CHANGES["context"])])
        assert "doc:a" not in hs.docs(CP) and (CP, "doc:a") not in hs.facts   # absent
        monkeypatch.setattr(replace, "_record_absent", real)
        stage(db, hs, monkeypatch, [item(**CHANGES["context"])])
        assert [c for c, _, _ in hs.calls] == ["retain", "delete", "retain"]
        assert status(db) == "confirmed"
        assert all("Alyce" not in f["text"] for f in hs.facts[(CP, "doc:a")])

    def test_a_budget_stop_deletes_nothing(self, db, monkeypatch) -> None:
        hs = Delta()
        stage(db, hs, monkeypatch, [item()])
        guard = Guard()
        guard.exceeded = True
        counts = stage(db, hs, monkeypatch, [item(**CHANGES["context"])], guard=guard)
        assert counts["budget_exceeded"] == 1 and counts["deferred"] == 1
        assert hs.deleted == [] and [c for c, _, _ in hs.calls] == ["retain"]
        assert "doc:a" in hs.docs(CP)                   # the earlier copy, not deleted
        # ... and not current: its confirmed fingerprint is not the rendering olo.db wants.
        from olo.hindsight_replace import confirmed_renderings
        from olo.projection import _fingerprint
        assert confirmed_renderings(db, CP)["doc:a"] != _fingerprint(item(**CHANGES["context"]))

    def test_only_documents_the_caps_admit_are_deleted(self, db, monkeypatch) -> None:
        hs = Delta()
        docs = [item(document_id=f"doc:{n}") for n in "ab"]
        stage(db, hs, monkeypatch, docs)
        changed = [item(document_id=f"doc:{n}", **CHANGES["context"]) for n in "ab"]
        counts = stage(db, hs, monkeypatch, changed, max_docs_per_run=1)
        assert len(hs.deleted) == 1 and counts["submitted"] == 1 and counts["deferred"] == 1

    def test_a_document_in_flight_is_not_deleted_until_its_operation_settles(
            self, db, monkeypatch) -> None:
        """A retain still running may yet write: the changed rendering waits for it."""
        hs = Delta()
        hs.next_status = "processing"
        stage(db, hs, monkeypatch, [item()])
        stage(db, hs, monkeypatch, [item(**CHANGES["context"])])
        assert hs.deleted == [] and [c for c, _, _ in hs.calls] == ["retain"]
        hs.next_status = "completed"
        hs.ops = {op: "completed" for op in hs.ops}
        stage(db, hs, monkeypatch, [item(**CHANGES["context"])])
        assert deleted_before_retained(hs, CP, "doc:a") and status(db) == "confirmed"
        assert all("Alyce" not in f["text"] for f in hs.facts[(CP, "doc:a")])

    def test_reconciliation_drift_is_deleted_before_the_same_rendering_is_retained(
            self, db, monkeypatch) -> None:
        """Drift means the server holds something else under the id: never trusted as the
        identical rendering, even though olo.db's fingerprint has not changed."""
        hs = Delta()
        stage(db, hs, monkeypatch, [item()], reconcile_every_hours=0)
        hs.retained[CP][-1] = {**hs.retained[CP][-1], "tags": ["ent:cid_z"]}   # drifted copy
        stage(db, hs, monkeypatch, [item()], reconcile_every_hours=0)
        assert status(db) == "confirmed" and deleted_before_retained(hs, CP, "doc:a")


# ── The one-time upgrade of earlier confirmations ─────────────────────────────

def _as_before_the_contract(db_path) -> None:
    """The outbox as every earlier version left it: no server basis, confirmations trusted."""
    from olo.store import _DDL_STATEMENTS
    ddl = next(d for d in _DDL_STATEMENTS
               if d.startswith("CREATE TABLE IF NOT EXISTS hindsight_projection ("))
    c = sqlite3.connect(db_path)
    c.executescript(
        "CREATE TABLE hp_before AS SELECT signal_id, bank_id, content_sha256, operation_id,"
        " status, confirmed_at FROM hindsight_projection; DROP TABLE hindsight_projection;"
        f" {ddl}; INSERT INTO hindsight_projection SELECT * FROM hp_before;"
        " DROP TABLE hp_before;")
    c.commit()
    c.close()


def renamed_pipeline(tmp_path) -> tuple[Pipeline, Delta]:
    p = Pipeline(tmp_path, name="shop")
    p.hindsight = hs = Delta()
    crm(p.db, "crm1", AT, (ALICE_ID, "Alyce Abel", (ALICE,)))
    p.run(mail("m1", sent=True, day=1, to=(ALICE,)))
    return p, hs


def alice_recall(p, hs) -> list:
    return with_conn(p, recall_counterparty, hs, p.bank, ALICE_ID, "order?").items


class TestUpgrade:
    def test_earlier_confirmations_are_not_recalled_and_are_each_replaced_once(
            self, tmp_path) -> None:
        p, hs = renamed_pipeline(tmp_path)
        assert [i.document_id for i in alice_recall(p, hs)] == [handle("m1")]
        _as_before_the_contract(p.db)
        assert alice_recall(p, hs) == []                   # before the upgrade has even run
        p.run()                                            # upgrades, then replaces
        assert deleted_before_retained(hs, p.bank, handle("m1"))   # its rendering unchanged
        assert hs.extractions.count((p.bank, handle("m1"))) == 2
        assert [i.document_id for i in alice_recall(p, hs)] == [handle("m1")]
        calls = len(hs.calls)
        p.run()
        assert len(hs.calls) == calls                      # once only

    def test_an_operation_in_flight_at_the_upgrade_confirms_nothing(self, tmp_path) -> None:
        p, hs = renamed_pipeline(tmp_path)
        hs.next_status = "processing"
        crm(p.db, "crm1", AT.replace(day=2), (ALICE_ID, "Alice Able", (ALICE,)))
        p.run()
        _as_before_the_contract(p.db)
        hs.next_status = "completed"
        hs.ops = {op: "completed" for op in hs.ops}        # the earlier retain finishes
        p.run()
        # Its completion confirmed nothing: the document was deleted and retained again.
        deletions = [c for c, b, d in hs.calls if b == p.bank and d == handle("m1")].count("delete")
        assert deletions == 2 and deleted_before_retained(hs, p.bank, handle("m1"))
        got = alice_recall(p, hs)
        assert got and all("Alyce" not in i.text for i in got)


# ── Olo's own renderings: context, entity and tag changes ─────────────────────

class TestRenderings:
    def test_a_corrected_name_leaves_no_fact_of_the_earlier_rendering(self, tmp_path) -> None:
        """The real-model FAIL, deterministically: a display-name correction changes only the
        retain context of Alice's documents."""
        p, hs = renamed_pipeline(tmp_path)
        before = hs.fact_ids(p.bank, handle("m1"))
        assert any("Alyce" in i.text for i in alice_recall(p, hs))
        crm(p.db, "crm1", AT.replace(day=2), (ALICE_ID, "Alice Able", (ALICE,)))
        assert alice_recall(p, hs) == []                   # stale until confirmed
        p.run()
        assert deleted_before_retained(hs, p.bank, handle("m1"))
        assert not hs.fact_ids(p.bank, handle("m1")) & before
        got = alice_recall(p, hs)
        assert got and all("Alyce" not in i.text and NAMES[ALICE] in i.text for i in got)

    def test_an_unlinked_document_linked_under_the_same_id_keeps_nothing_from_before(
            self, tmp_path) -> None:
        """An ambiguous signal is projected unlinked; when its dispute is resolved the same
        document id gains Alice's entity and tags.  Nothing derived before the link — facts or
        an observation over them — is recallable for her."""
        p = Pipeline(tmp_path, name="shop")
        p.hindsight = hs = Delta()
        p.run(mail("m0", sent=True, day=1, to=(ALICE, CAROL)))
        alice = contact(p, ALICE)
        dispute(p, ALICE, contact(p, CAROL))
        p.run(mail("m1", sent=True, day=2, to=(ALICE,)))
        assert identity(p, "m1") == ("ambiguous", None)
        unlinked = hs.fact_ids(p.bank, handle("m1"))
        assert unlinked and all(not t.startswith("ent:") for f in hs.facts[(p.bank, handle("m1"))]
                                for t in f["tags"])
        hs.observe(p.bank, "An unidentified recipient's order", handle("m1"))
        resolve(p.db, ALICE, alice)
        p.run()
        assert identity(p, "m1") == ("resolved", alice)
        assert deleted_before_retained(hs, p.bank, handle("m1"))
        got = with_conn(p, recall_counterparty, hs, p.bank, alice, "order?").items
        assert handle("m1") in {i.document_id for i in got}
        assert not {i.memory_id for i in got} & unlinked
        assert all("not identified" not in i.text for i in got)
        assert hs.observations.get(p.bank, []) == []


# ── Observations citing several documents ─────────────────────────────────────

def _scoped_world(tmp_path) -> tuple[Pipeline, Delta]:
    from olo.memory.vault import bind_owner, state_fact
    from olo.memory.schema import migrate as migrate_memory
    p, hs = renamed_pipeline(tmp_path)
    conn = connect(p.db)
    try:
        migrate_memory(conn)
        bind_owner(conn, "owner@biz.example", verified_via="test", now="2026-12-14T09:00:00+00:00")
        state_fact(conn, "alice-pref", "Alice prefers morning deliveries.",
                   author="owner@biz.example", approver="owner@biz.example", approval="entered",
                   source_handle="owner:entry-1", stated_at="2026-12-14T09:00:00+00:00",
                   recorded_at="2026-12-14T09:00:00+00:00", scope_contact_id=ALICE_ID)
        conn.commit()
    finally:
        conn.close()
    p.run()
    return p, hs


def _restate(p, text: str) -> None:
    from olo.memory.vault import state_fact
    conn = connect(p.db)
    try:
        state_fact(conn, "alice-pref", text, author="owner@biz.example",
                   approver="owner@biz.example", approval="corrected",
                   source_handle="owner:entry-2", stated_at="2026-12-14T10:00:00+00:00",
                   recorded_at="2026-12-14T10:00:00+00:00", scope_contact_id=ALICE_ID)
        conn.commit()
    finally:
        conn.close()


class TestObservationsOfSeveralDocuments:
    @pytest.mark.parametrize("keep_partial", [False, True])
    def test_an_observation_citing_a_replaced_document_is_never_recalled(
            self, tmp_path, keep_partial) -> None:
        """An observation over Alice's email and her scoped fact: when the fact is corrected,
        the observation goes with its deleted source — and should the server keep it, still
        citing the deleted fact, recall drops it.  An observation over the email alone stays."""
        p, hs = _scoped_world(tmp_path)
        hs.keep_partial = keep_partial
        both = hs.observe(p.bank, "Alice orders and prefers mornings", handle("m1"), "fact:alice-pref")
        email_only = hs.observe(p.bank, "Alice orders", handle("m1"))
        got = {i.memory_id for i in alice_recall(p, hs) if i.type == "observation"}
        assert got == {both, email_only}                       # both pass while current
        _restate(p, "Alice prefers afternoon deliveries.")
        p.run()
        assert deleted_before_retained(hs, p.bank, "fact:alice-pref")
        got = {i.memory_id for i in alice_recall(p, hs) if i.type == "observation"}
        assert got == {email_only}
        assert (both in {o["id"] for o in hs.observations[p.bank]}) == keep_partial


# ── The business bank: refresh obligations and the lease ──────────────────────

@pytest.fixture
def world(tmp_path):
    c = build(tmp_path)
    c.execute("INSERT INTO olo_bindings VALUES ('business_id', 'biz', ?)", ("2026-12-11T12:00:00+00:00",))
    c.commit()
    owner_fact(c, "hours", "We open at nine.")
    yield c
    c.close()


def refresh_due(conn) -> list[tuple]:
    return [tuple(r) for r in conn.execute("SELECT bank_id, reason FROM hindsight_refresh_due")]


class TestBusinessBank:
    def test_a_corrected_business_fact_is_replaced_and_owes_a_refresh(self, world, tmp_path) -> None:
        hs = Delta()
        run_business(world, SOURCE, both_cfg(hs, tmp_path), clock(12), owner="biz")
        before = hs.fact_ids(BIZ, "fact:hours")
        refreshes = len(hs.refreshes)
        owner_fact(world, "hours", "We open at ten.", stated_at="2026-12-10T10:00:00+00:00")
        run_business(world, SOURCE, both_cfg(hs, tmp_path), clock(13), owner="biz")
        assert deleted_before_retained(hs, BIZ, "fact:hours")
        assert not hs.fact_ids(BIZ, "fact:hours") & before
        assert all("nine" not in f["text"] for f in hs.facts[(BIZ, "fact:hours")])
        assert refresh_due(world) == [(BIZ, "replaced fact:hours")]   # owed by the deletion
        assert len(hs.refreshes) == refreshes
        run_business(world, SOURCE, both_cfg(hs, tmp_path), clock(14), owner="biz")
        assert sorted(hs.refreshes[refreshes:]) == [(BIZ, "olo-business-operations"),
                                                    (BIZ, "olo-owner-responses")]
        got = recall_business(world, hs, BIZ, "hours?", enforced_config=both_cfg(
            hs, tmp_path).business.enforced_config).items
        assert got and all("nine" not in i.text for i in got)

    def test_a_lease_lost_after_the_deletion_keeps_the_refresh_owed_and_resumes(
            self, world, tmp_path, monkeypatch) -> None:
        import olo.hindsight_replace as replace
        hs = Delta()
        # Written once: the executor configuration file dates config:enforced by its modification
        # time, so rewriting it for each run would replace config:enforced too whenever a rewrite
        # landed in a later second — and, sorted first, it would take the lease loss below.
        cfg = both_cfg(hs, tmp_path)
        run_business(world, SOURCE, cfg, clock(12), owner="biz")
        owner_fact(world, "hours", "We open at ten.", stated_at="2026-12-10T10:00:00+00:00")
        real = replace._deleted

        def deleted_then_lost(client, bank_id, doc):
            real(client, bank_id, doc)
            raise LeaseLost("the projection lease was taken")

        monkeypatch.setattr(replace, "_deleted", deleted_then_lost)
        with pytest.raises(LeaseLost):
            run_business(world, SOURCE, cfg, clock(13), owner="biz")
        assert "fact:hours" not in hs.docs(BIZ)
        assert (BIZ, "replaced fact:hours") in refresh_due(world)          # durable
        assert "fact:hours" not in {i.document_id for i in recall_business(
            world, hs, BIZ, "hours?", enforced_config=cfg.business.enforced_config).items}
        monkeypatch.setattr(replace, "_deleted", real)
        run_business(world, SOURCE, cfg, clock(14), owner="successor")
        assert [c for c, b, d in hs.calls if b == BIZ and d == "fact:hours"] == [
            "retain", "delete", "retain"]
        assert all("nine" not in f["text"] for f in hs.facts[(BIZ, "fact:hours")])
