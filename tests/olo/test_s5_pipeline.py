"""tests/olo/test_s5_pipeline.py — S5 part 2: worker → ledger → Hindsight, offline.

Signals are produced by the real Gmail adapters (``gmail_full`` content and
``gmail`` metadata) from Gmail API message shapes and ingested by the real
worker (run_source).  No commitment is read from a message: the ledger
events these tests need are applied directly (``seed``), shaped as the
retired email extraction recorded them.  The Hindsight client is a mock;
nothing touches the network.
"""
from __future__ import annotations

import base64
from datetime import UTC, datetime
from pathlib import Path

import pytest

from olo.adapters import FetchBatch
from olo.adapters.gmail import GmailAdapter
from olo.adapters.gmail_full import build_email_content_signal
from olo.commitments import CommitmentStageConfig
from olo.ledger import ProviderRevision, get_current_state, migrate, record
from olo.projection import ProjectionConfig, ProjectionLimits
from olo.runner import run_source
from olo.store import connect

pytestmark = pytest.mark.not_integration

OWNER = "owner@biz.example"
SOURCE = "gmail_biz"
ALICE = "Alice <alice@x.com>"


# ── Gmail-shaped signals ──────────────────────────────────────────────────────

def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _raw(msg_id: str, *, sent: bool, body: str, day: int, frm: str = OWNER,
         to: str = ALICE, subject: str = "Order", thread: str = "t1") -> dict:
    if not sent and frm == OWNER:
        frm, to = to, OWNER
    return {
        "id": msg_id, "threadId": thread, "historyId": "1",
        "labelIds": ["SENT"] if sent else ["INBOX"],
        "internalDate": str(int(datetime(2024, 3, day, 9, tzinfo=UTC).timestamp() * 1000)),
        "sizeEstimate": 100,
        "payload": {
            "mimeType": "multipart/alternative", "filename": "", "body": {"size": 0},
            "headers": [{"name": "From", "value": frm}, {"name": "To", "value": to},
                        {"name": "Subject", "value": subject},
                        {"name": "Message-ID", "value": f"<{msg_id}@m>"}],
            "parts": [{"partId": "0", "mimeType": "text/plain", "filename": "",
                       "body": {"size": len(body), "data": _b64(body)}}],
        },
    }


def content(msg_id: str, **kw):
    return build_email_content_signal(SOURCE, _raw(msg_id, **kw), "1")


def metadata(msg_id: str, **kw):
    return GmailAdapter({"account": "biz"})._message_to_signal(_raw(msg_id, **kw), "1")


class Adapter:
    """Serves the queued signals once per run."""

    def __init__(self) -> None:
        self.source = SOURCE
        self.queue: list = []
        self.n = 0

    def fetch(self, cursor, *, limit):
        batch, self.queue = self.queue, []
        self.n += 1
        return FetchBatch(signals=batch, has_more=False, next_cursor=f"c{self.n}")


# ── Mock Hindsight ────────────────────────────────────────────────────────────

class Hindsight:
    """Records retains per bank; operations complete unless told otherwise.

    Bank config follows Hindsight 1.2.1: GET /config on an unknown bank is a
    404, PUT creates it, and PATCH replaces each top-level key it is given.
    A completed prose retain leaves its memories pending consolidation until
    a consolidation completes (auto-consolidation off).  As Hindsight 1.2.1:
    a retain naming an unregistered strategy is accepted (recorded in
    ``unknown_strategy_retains``), and cancellation is cooperative — documents
    already written stay (``get_document`` still finds them).
    """

    def __init__(self, *, raise_on_retain: bool = False) -> None:
        self.retained: dict[str, list[dict]] = {}
        self.ops: dict[str, str] = {}
        self.raise_on_retain = raise_on_retain
        self.next_status = "completed"      # status new operations report
        self.cancelled: list[str] = []
        self.submits: list[tuple[str, int]] = []
        self.banks: dict[str, dict] = {}    # bank → bank-level config overrides
        self.global_strategies: dict = {}   # server-level retain_strategies
        self.patches: list[tuple[str, dict]] = []
        self.config_error: Exception | None = None
        self.unprepared_retains: list[str] = []
        self.pending: dict[str, int] = {}   # bank → memories pending consolidation
        self.consolidations: list[tuple[str, str]] = []   # (bank, operation id)
        self.scopes: list = []              # observation_scopes of each trigger
        self.server_consolidations: list[tuple[str, str]] = []   # unrecorded, server-side
        self.consolidation_status = "completed"
        self.consolidation_drains = True    # False: completes without consolidating
        self.stats_error = False
        self.trigger_error = False
        self.drop_strategies: set[str] = set()   # PATCHed strategies the server ignores
        self.unknown_strategy_retains: list[tuple[str, str]] = []   # (bank, strategy)
        self.written: dict[str, dict[str, str]] = {}   # bank → document → updated_at
        self.deleted: list[tuple[str, str]] = []       # (bank, document) deletions
        #: bank → observations ``{"id", "text", "tags", "sources"}``; the clears requested.
        self.observations: dict[str, list[dict]] = {}
        self.clears: list[tuple[str, str]] = []        # (bank, "*" or a memory id)

    # Bank configuration
    def get_bank_config(self, bank_id=None):
        from olo.hindsight.client import HindsightAPIError
        if self.config_error is not None:
            raise self.config_error
        if bank_id not in self.banks:
            raise HindsightAPIError("bank not found", status_code=404)
        overrides = self.banks[bank_id]
        resolved = {"retain_extraction_mode": "concise", "enable_auto_consolidation": True,
                    "retain_strategies": self.global_strategies, **overrides}
        return {"bank_id": bank_id, "config": resolved, "overrides": dict(overrides)}

    def ensure_bank(self, bank_id):
        self.banks.setdefault(bank_id, {})
        return {"bank_id": bank_id}

    def patch_bank_config(self, updates, bank_id=None):
        import copy
        self.patches.append((bank_id, copy.deepcopy(updates)))
        updates = copy.deepcopy(updates)
        for name in self.drop_strategies:
            (updates.get("retain_strategies") or {}).pop(name, None)
        self.banks[bank_id].update(updates)
        return self.get_bank_config(bank_id=bank_id)

    def _prepared(self, bank_id) -> bool:
        if bank_id not in self.banks:
            return False
        strategies = self.get_bank_config(bank_id=bank_id)["config"]["retain_strategies"]
        return (strategies.get("structured-no-llm") or {}).get("enable_observations") is False

    def retain(self, items, *, operation_id, async_, bank_id):
        from olo.hindsight.client import HindsightAPIError
        if self.raise_on_retain:
            raise ConnectionError("hindsight down")
        if len({i.get("strategy") for i in items}) > 1:     # as Hindsight 1.2.1
            raise HindsightAPIError(
                "operation_id requires all retain items to resolve to a single strategy",
                status_code=400)
        if not self._prepared(bank_id):
            self.unprepared_retains.append(bank_id)
        strategies = self.get_bank_config(bank_id=bank_id)["config"]["retain_strategies"]
        for strategy in {i.get("strategy") for i in items}:
            if strategy and strategy not in strategies:
                self.unknown_strategy_retains.append((bank_id, strategy))
        self.retained.setdefault(bank_id, []).extend(items)
        written = datetime.now(UTC).isoformat()
        for item in items:
            self.written.setdefault(bank_id, {})[item["document_id"]] = written
        self.ops[operation_id] = self.next_status
        self.submits.append((bank_id, len(items)))
        if self.next_status == "completed":
            prose = sum(1 for i in items if "olo:prose" in i.get("tags", []))
            self.pending[bank_id] = self.pending.get(bank_id, 0) + prose
        return {"operation_id": operation_id}

    # Consolidation
    def count_memories(self, *, consolidation_state, tags, bank_id=None):
        if self.stats_error:
            raise ConnectionError("stats down")
        assert tags == ["olo:prose"]
        return self.pending.get(bank_id, 0) if consolidation_state == "pending" else 0

    def list_operations(self, limit=10, status=None, bank_id=None, offset=0, task_type=None):
        # As Hindsight 1.2.1: filtered by status and type, paged by limit and offset.
        ops = [{"id": op, "task_type": "consolidation", "status": self.ops[op]}
               for bank, op in self.server_consolidations if bank == bank_id]
        ops = [o for o in ops if o["status"] == status
               and task_type in (None, o["task_type"])]
        return {"operations": ops[offset:offset + limit], "total": len(ops)}

    def trigger_consolidation(self, observation_scopes=None, bank_id=None):
        if self.trigger_error:
            raise ConnectionError("hindsight down")
        op = f"consolidation-{len(self.consolidations) + 1}"
        self.consolidations.append((bank_id, op))
        self.scopes.append(observation_scopes)
        self.ops[op] = self.consolidation_status
        if self.consolidation_status == "completed" and self.consolidation_drains:
            self.pending[bank_id] = 0
        return {"operation_id": op, "deduplicated": False}

    def get_operation_status(self, operation_id, bank_id=None):
        return {"status": self.ops.get(operation_id, "not_found")}

    def cancel_operation(self, operation_id, bank_id=None):
        self.ops[operation_id] = "cancelled"
        self.cancelled.append(operation_id)
        return {"status": "cancelled"}

    # Observations (Hindsight 1.2.1): the bank-wide clear deletes every one and requeues every
    # source memory of the bank; the per-memory clear deletes those citing the memory and
    # requeues it.
    def list_memories(self, *, type=None, consolidation_state=None, tags=None, limit=100,
                      offset=0, bank_id=None):
        # A source memory is consolidated ('done') once an observation cites it.
        if type == "observation":
            found = [{"id": o["id"], "text": o["text"], "tags": o.get("tags") or [],
                      "source_memory_ids": list(o["sources"])}
                     for o in self.observations.get(bank_id, [])]
        else:
            assert consolidation_state == "done"
            cited = {s for o in self.observations.get(bank_id, []) for s in o["sources"]}
            found = [{"id": f["id"], "tags": f["tags"]} for (b, _), fs in
                     getattr(self, "facts", {}).items() if b == bank_id for f in fs
                     if f["id"] in cited]
        found = [m for m in found if not tags or set(tags) & set(m["tags"])]
        return {"items": found[offset:offset + limit], "total": len(found)}

    def clear_observations(self, bank_id=None):
        gone = self.observations.pop(bank_id, [])
        self.clears.append((bank_id, "*"))
        facts = [f for (b, _), fs in getattr(self, "facts", {}).items() if b == bank_id
                 for f in fs]
        self.pending[bank_id] = len(facts) or len({s for o in gone for s in o["sources"]})
        return {"deleted_count": len(gone)}

    def clear_memory_observations(self, memory_id, bank_id=None):
        before = self.observations.get(bank_id, [])
        self.observations[bank_id] = [o for o in before if memory_id not in o["sources"]]
        self.clears.append((bank_id, memory_id))
        self.pending[bank_id] = self.pending.get(bank_id, 0) + 1
        return {"deleted_count": len(before) - len(self.observations[bank_id])}

    def get_document(self, document_id, bank_id=None):
        from olo.hindsight.client import HindsightAPIError
        if document_id not in self.docs(bank_id):
            raise HindsightAPIError("document not found", status_code=404)
        return {"id": document_id, "memory_unit_count": 1}

    def delete_document(self, document_id, bank_id=None):
        """As Hindsight 1.2.1: the document and its memories are removed; unknown is a 404."""
        from olo.hindsight.client import HindsightAPIError
        if document_id not in self.docs(bank_id):
            raise HindsightAPIError("document not found", status_code=404)
        self.retained[bank_id] = [i for i in self.retained[bank_id]
                                  if i["document_id"] != document_id]
        self.deleted.append((bank_id, document_id))
        return {"deleted": True}

    def docs(self, bank: str) -> dict[str, dict]:
        latest: dict[str, dict] = {}
        for item in self.retained.get(bank, []):
            latest[item["document_id"]] = item
        return latest

    # Document listing (Hindsight 1.2.1 DocumentListItem: id, tags, ...)
    def list_documents(self, limit=100, offset=0, bank_id=None):
        from olo.hindsight.client import HindsightAPIError
        if bank_id not in self.banks:
            raise HindsightAPIError("bank not found", status_code=404)
        docs = [d for _, d in sorted(self.docs(bank_id).items())]
        written = self.written.get(bank_id, {})
        return {"items": [{"id": d["document_id"], "bank_id": bank_id, "tags": d.get("tags", []),
                           "updated_at": written.get(d["document_id"], ""),
                           "memory_unit_count": 1} for d in docs[offset:offset + limit]],
                "total": len(docs), "limit": limit, "offset": offset}

    def recall(self, query, *, bank_id=None, tags=None, tags_match="all_strict", **_kw):
        """Documents holding every requested tag, plus ``recall_extra``."""
        wanted = set(tags or [])
        results = [{"type": "world", "text": d["content"][:400], "document_id": d["document_id"],
                    "tags": d.get("tags", []), "source_fact_ids": []}
                   for d in self.docs(bank_id).values() if wanted <= set(d.get("tags", []))]
        return {"results": results + list(getattr(self, "recall_extra", [])), "source_facts": {}}

    # Disposable failure scenarios
    def drop_bank(self, bank: str) -> None:
        """The bank and everything in it is gone (e.g. its database was lost)."""
        self.banks.pop(bank, None)
        self.retained.pop(bank, None)
        self.pending.pop(bank, None)

    def lose(self, bank: str, document_id: str) -> None:
        """One document never persisted (a partial retain)."""
        self.retained[bank] = [i for i in self.retained.get(bank, [])
                               if i["document_id"] != document_id]

    def forget_operations(self) -> None:
        """A restarted server knows no earlier operation."""
        self.ops.clear()


class Guard:
    """UsageGuard stand-in: server-reported spend is driven by the test.

    ``hours`` is what the server's trace still holds per hour bucket — a test
    deletes entries to model Hindsight's one-day retention sweep.
    """

    budget_usd = 8.0

    def __init__(self) -> None:
        self.exceeded = False
        self.unavailable = False
        self.snapshots = 0
        self.hours: dict[str, tuple[int, int]] = {}

    def hourly_usage(self):
        from olo.hindsight.budget import StatsUnavailableError, TokenSnapshot
        if self.unavailable:
            raise StatsUnavailableError("stats endpoint down")
        self.snapshots += 1
        hours = dict(self.hours)
        if self.exceeded:
            hours["2999-01-01T00:00:00Z"] = (0, 10_000_000)     # $12 at output price
        return [(h, TokenSnapshot(i, o)) for h, (i, o) in hours.items()]

    def snapshot(self):
        from olo.hindsight.budget import StatsUnavailableError, TokenSnapshot
        if self.unavailable:
            raise StatsUnavailableError("stats endpoint down")
        self.snapshots += 1
        return TokenSnapshot(1000, 100)

    def check(self, baseline):
        from olo.hindsight.budget import BudgetExceededError, StatsUnavailableError
        if self.unavailable:
            raise StatsUnavailableError("stats endpoint down")
        if self.exceeded:
            raise BudgetExceededError(9.0, 8.0, 1, 1)
        return baseline


# ── Harness ───────────────────────────────────────────────────────────────────

COMMIT_BODY = "Your order ORD-1 is confirmed for delivery on 2024-04-10."
REQUEST_BODY = "Could we move order ORD-1 from 2024-04-10 to 2024-04-15?"
CONFIRM_BODY = "Confirmed: order ORD-1 moved from 2024-04-10 to 2024-04-15."
CANCEL_BODY = "Please cancel order ORD-1 scheduled for 2024-04-10."

#: The provider revision of the order's Calendar event that each message accompanied (the
#: Calendar stage records provider records; X1 reads nothing from the message itself).
EVENTS = {
    COMMIT_BODY: dict(change="scheduled", slot_date="2024-04-10"),
    REQUEST_BODY: dict(change="response_awaited", slot_date="2024-04-15"),
    CONFIRM_BODY: dict(change="rescheduled", slot_date="2024-04-15"),
    CANCEL_BODY: dict(change="cancelled", slot_date="2024-04-10"),
}


def record_key(key: str) -> str:
    """The provider key of the rig's Calendar event for order *key*."""
    return f"gcal:{OWNER}:{key.lower()}"


def event(contact: str, msg_id: str, body: str, *, day: int, key: str = "ORD-1",
          thread: str = "t1") -> ProviderRevision:
    """The provider revision that accompanied *body* (message *msg_id*, sent on March *day*)."""
    at = datetime(2024, 3, day, 9, tzinfo=UTC).isoformat()
    return ProviderRevision(
        provider_key=record_key(key), contact_id=contact,
        source_doc_id=f"{record_key(key)}@{at}", source_kind="calendar.event.changed",
        occurred_at=at, notes=f"sig:gmail_biz:c:{msg_id}", organizer="business", **EVENTS[body])


class Pipeline:
    def __init__(self, tmp_path: Path, name: str = "biz") -> None:
        self.db = tmp_path / f"{name}.db"
        self.adapter = Adapter()
        self.hindsight = Hindsight()
        self.guard = Guard()
        self.limits = ProjectionLimits()
        self.bank = f"olo-{name}"

    def run(self, *signals, commitment=True, projection=True, **kw):
        self.adapter.queue.extend(signals)
        return run_source(
            self.adapter, db_path=self.db,
            commitment=CommitmentStageConfig() if commitment else None,
            projection=(ProjectionConfig(client=self.hindsight, bank_id=self.bank,
                                         usage_guard=self.guard, limits=self.limits,
                                         await_commitment=commitment)
                        if projection else None),
            **kw,
        )

    def seed(self, *events: ProviderRevision) -> None:
        """Record *events* on this business's provider records."""
        conn = connect(self.db)
        try:
            migrate(conn)
            for e in events:
                record(conn, e)
            conn.commit()
        finally:
            conn.close()

    def contact(self, signal_id: str) -> str:
        return self.resolution()[signal_id]["contact_id"]

    def resolution(self) -> dict[str, dict]:
        conn = connect(self.db)
        rows = conn.execute("SELECT * FROM signal_resolution").fetchall()
        conn.close()
        return {r["signal_id"]: dict(r) for r in rows}

    def commitments(self) -> list[str]:
        conn = connect(self.db)
        ids = [r[0] for r in conn.execute("SELECT id FROM provider_records ORDER BY created_at")]
        conn.close()
        return ids

    def state(self, cid: str) -> dict:
        conn = connect(self.db)
        st = get_current_state(conn, cid)
        conn.close()
        return st


# ── One authoritative representation per Gmail message ────────────────────────

class TestDuplicateRepresentations:
    def test_metadata_copy_is_superseded_by_content(self, tmp_path) -> None:
        p = Pipeline(tmp_path)
        r = p.run(metadata("m1", sent=True, body=COMMIT_BODY, day=1,
                           subject="Order ORD-1 confirmed for 2024-04-10"),
                  content("m1", sent=True, body=COMMIT_BODY, day=1))
        assert r.commitment == {"superseded": 1}
        assert p.resolution()["m1"]["commitment_status"] == "skipped"
        assert "sig:m1" not in p.hindsight.docs(p.bank)     # not projected twice
        assert "sig:gmail_biz:c:m1" in p.hindsight.docs(p.bank)

    def test_metadata_waits_until_its_content_arrives(self, tmp_path) -> None:
        p = Pipeline(tmp_path)
        p.run(content("m0", sent=True, body=COMMIT_BODY, day=1))     # content enabled
        r = p.run(metadata("m5", sent=True, body="x", day=2, subject="Reminder"))
        assert r.commitment == {"awaiting_content": 1}
        assert p.resolution()["m5"]["commitment_status"] == "pending"
        r2 = p.run(content("m5", sent=True, body="Just a reminder about our call.", day=2))
        assert r2.commitment == {"superseded": 1}


# ── Failures, retries, crash and restart ──────────────────────────────────────

class TestRecovery:
    def test_crash_after_projection_enqueue_resubmits(self, tmp_path) -> None:
        p = Pipeline(tmp_path)

        def crash(name):
            if name == "after_projection_enqueue":
                raise RuntimeError("power cut")
        with pytest.raises(RuntimeError):
            p.run(content("m1", sent=True, body=COMMIT_BODY, day=1), _fault=crash)
        assert p.hindsight.retained == {}
        p.seed(event(p.contact("c:m1"), "m1", COMMIT_BODY, day=1))
        r = p.run()
        assert r.projection["submitted"] >= 2 and "sig:gmail_biz:c:m1" in p.hindsight.docs(p.bank)
        conn = connect(p.db)
        statuses = {r[0] for r in conn.execute("SELECT status FROM hindsight_projection")}
        conn.close()
        assert statuses == {"confirmed"}

    def test_hindsight_outage_is_retried(self, tmp_path) -> None:
        p = Pipeline(tmp_path)
        p.run(content("m1", sent=True, body=COMMIT_BODY, day=1), projection=False)
        p.seed(event(p.contact("c:m1"), "m1", COMMIT_BODY, day=1))
        p.hindsight.raise_on_retain = True
        r1 = p.run()
        # No answer: the outcome is unknown, so each submission stays tracked and is polled,
        # never recorded failed (§5 Unsettled operations, X2); a later run finds it unknown to
        # the server (lost) and retries it.
        assert r1.status == "succeeded" and r1.projection["failed"] == 0
        conn = connect(p.db)
        assert conn.execute("SELECT COUNT(*) FROM hindsight_operations WHERE status='submitted'"
                            ).fetchone()[0] >= 1
        conn.close()
        p.hindsight.raise_on_retain = False
        r2 = p.run()
        assert r2.projection["lost"] >= 1 and r2.projection["confirmed"] >= 2
        r3 = p.run()
        assert r3.projection["submitted"] == 0               # idempotent once confirmed


# ── Projection content ────────────────────────────────────────────────────────

class TestProjection:
    def test_signal_and_ledger_state_documents(self, tmp_path) -> None:
        p = Pipeline(tmp_path)
        p.run(content("m1", sent=True, body=COMMIT_BODY, day=1),
              content("m2", sent=False, body=REQUEST_BODY, day=2),
              content("m3", sent=True, body=CONFIRM_BODY, day=3))
        contact = p.contact("c:m1")
        p.seed(event(contact, "m1", COMMIT_BODY, day=1), event(contact, "m2", REQUEST_BODY, day=2),
               event(contact, "m3", CONFIRM_BODY, day=3))
        p.run()
        [cid] = p.commitments()
        docs = p.hindsight.docs(p.bank)

        sig = docs["sig:gmail_biz:c:m1"]
        assert sig["entities"] == [{"text": contact, "type": "person"}]
        assert sig["observation_scopes"] == [[f"ent:{contact}", "ym:*"], [f"ent:{contact}"]]
        assert sig["content"].startswith("Subject: Order\n\nYour order ORD-1")
        assert sig["strategy"] == "prose"

        # Every provider state is a document: v2, the event awaiting the business's response,
        # is provider state too (X1), not a request.
        assert set(d for d in docs if d.startswith("ledger:")) == {
            f"ledger:{cid}:v1", f"ledger:{cid}:v2", f"ledger:{cid}:v3"}
        v3 = docs[f"ledger:{cid}:v3"]
        assert (v3["metadata"]["change"], v3["metadata"]["in_force"]) == ("rescheduled", "true")
        assert v3["metadata"]["slot_date"] == "2024-04-15"
        assert v3["metadata"]["previous_version"] == "2"
        assert docs[f"ledger:{cid}:v2"]["metadata"]["in_force"] == "false"
        assert "sig:gmail_biz:c:m3" in v3["metadata"]["supporting_documents"]
        assert v3["entities"] == [{"text": contact, "type": "person"}]

    def test_unverified_identity_is_projected_without_link(self, tmp_path) -> None:
        # An automated recipient is no counterparty (several recipients, since X2, are
        # several verified participants: tests/olo/test_x2_participants.py).
        p = Pipeline(tmp_path)
        p.run(content("m1", sent=True, body=COMMIT_BODY, day=1, to="noreply@x.com"))
        doc = p.hindsight.docs(p.bank)["sig:gmail_biz:c:m1"]
        assert doc["entities"] == [] and "observation_scopes" not in doc

    def test_nothing_written_without_stage_configs(self, tmp_path) -> None:
        p = Pipeline(tmp_path)
        r = p.run(content("m1", sent=True, body=COMMIT_BODY, day=1),
                  commitment=False, projection=False)
        assert r.commitment == {} and r.projection == {}
        assert p.hindsight.retained == {}
        assert p.resolution()["c:m1"]["commitment_status"] == "pending"


# ── Business isolation ────────────────────────────────────────────────────────

class TestIsolation:
    def test_two_businesses_share_nothing(self, tmp_path) -> None:
        a = Pipeline(tmp_path, "biz-a")
        b = Pipeline(tmp_path, "biz-b")
        b.hindsight = a.hindsight                            # same Hindsight server
        a.run(content("m1", sent=True, body=COMMIT_BODY, day=1))
        b.run(content("m1", sent=False, body=REQUEST_BODY, day=2))
        a.seed(event(a.contact("c:m1"), "m1", COMMIT_BODY, day=1))
        b.seed(event(b.contact("c:m1"), "m1", REQUEST_BODY, day=2))
        a.run()
        b.run()
        assert len(a.commitments()) == 1
        assert b.commitments() == []                          # no record to change in B
        docs_a, docs_b = a.hindsight.docs(a.bank), a.hindsight.docs(b.bank)
        assert any(d.startswith("ledger:") for d in docs_a)
        assert not any(d.startswith("ledger:") for d in docs_b)
        assert docs_a["sig:gmail_biz:c:m1"]["content"] != docs_b["sig:gmail_biz:c:m1"]["content"]


# ── Who sent an email ─────────────────────────────────────────────────────────

class ListingWithMetadata(Hindsight):
    """The double, with each listed document's metadata (Hindsight's ``document_metadata``)."""

    def list_documents(self, limit=100, offset=0, bank_id=None):
        page = super().list_documents(limit=limit, offset=offset, bank_id=bank_id)
        docs = self.docs(bank_id)
        for listed in page["items"]:
            listed["document_metadata"] = docs[listed["id"]]["metadata"]
        return page


class TestEmailRoles:
    """Neon's re-audit: an email's context names its sender and recipient from the signal's
    direction, so the business's own first-person words are not read as the counterparty's;
    documents rendered before are replaced under the same identity and reconciliation finds
    them."""

    def _who(self, p: Pipeline, signal_id: str) -> str:
        from olo.adapters.contacts import load_contact_index
        conn = connect(p.db)
        try:
            name, company = load_contact_index(conn)[1][p.contact(signal_id)]
        finally:
            conn.close()
        return f"{name} ({company})" if name and company else name or company

    def test_the_context_names_sender_and_recipient(self, tmp_path) -> None:
        p = Pipeline(tmp_path)
        p.run(content("m1", sent=True, body=COMMIT_BODY, day=1),
              content("m2", sent=False, body=REQUEST_BODY, day=2),
              content("m3", sent=True, body=COMMIT_BODY, day=3, to="noreply@x.com"),
              commitment=False)
        docs = p.hindsight.docs(p.bank)
        who = self._who(p, "c:m1")
        assert who
        assert docs["sig:gmail_biz:c:m1"]["context"] == (
            f"Email sent · sender: the business · recipient: {who} · Order")
        assert docs["sig:gmail_biz:c:m2"]["context"] == (
            f"Email received · sender: {who} · recipient: the business · Order")
        # No verified counterparty: none is named, and none is guessed.
        assert docs["sig:gmail_biz:c:m3"]["context"] == (
            "Email sent · sender: the business · recipient: not identified · Order")
        # Authored content, identity and scope are what they were.
        assert docs["sig:gmail_biz:c:m1"]["content"].startswith("Subject: Order\n\nYour order ORD-1")
        assert f"ent:{p.contact('c:m1')}" in docs["sig:gmail_biz:c:m1"]["tags"]
        assert all(docs[d]["metadata"]["render_version"] == "2" for d in docs)

    def test_an_email_rendered_before_is_replaced_and_reconciled(self, tmp_path) -> None:
        from olo.hindsight_reconcile import reconcile_bank
        p = Pipeline(tmp_path)
        p.hindsight = ListingWithMetadata()
        p.run(content("m1", sent=True, body=COMMIT_BODY, day=1),
              content("m2", sent=False, body=REQUEST_BODY, day=2), commitment=False)
        who = self._who(p, "c:m1")
        # As the bank held it before: no roles, render version 1, and the outbox's fingerprint
        # of that rendering.
        for item in p.hindsight.retained[p.bank]:
            item["context"] = f"Email sent · {who} · Order"
            item["metadata"] = {**item["metadata"], "render_version": "1"}
        conn = connect(p.db)
        conn.execute("UPDATE hindsight_projection SET content_sha256='rendered-before'")
        conn.commit()
        found = reconcile_bank(conn, p.hindsight, p.bank, "2024-03-05T00:00:00Z",
                               await_commitment=False)
        conn.close()
        assert sorted(found.drifted) == ["sig:gmail_biz:c:m1", "sig:gmail_biz:c:m2"]

        before = set(p.hindsight.docs(p.bank))
        p.run(commitment=False)
        docs = p.hindsight.docs(p.bank)
        assert set(docs) == before                               # the same documents
        assert docs["sig:gmail_biz:c:m1"]["context"].startswith("Email sent · sender: the business")
        assert docs["sig:gmail_biz:c:m2"]["context"].startswith(f"Email received · sender: {who}")
        conn = connect(p.db)
        again = reconcile_bank(conn, p.hindsight, p.bank, "2024-03-06T00:00:00Z",
                               await_commitment=False)
        conn.close()
        assert again.status == "ok" and not (again.drifted or again.missing or again.unexpected)
