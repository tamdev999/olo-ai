"""olo/hindsight_reconcile.py — make Hindsight hold what olo.db says it should.

olo.db is the authority; a Hindsight bank is a projection of it that can
silently fall behind:

* **bank loss** — the bank (or the whole server state) is gone; the
  projection stage's bank preparation recreates it empty;
* **restart** — operations in flight are forgotten (the stage already
  records them 'lost' and resubmits);
* **partial retain** — an operation completes but some documents never
  appear;
* **cancellation** — Hindsight cancels cooperatively, so a cancelled retain
  may have written some documents after all;
* **drift** — a document the server holds no longer carries what Olo sent
  for it (metadata or tags), e.g. an older write landing last.

``reconcile_bank`` lists what the bank holds and compares it with the
projection outbox (``hindsight_projection``) and the documents olo.db wants
(``desired_documents`` over every source).  It never writes to Hindsight and
never deletes anything: it only corrects the outbox, so the normal
projection stage — with its batching, caps and usage guard — resubmits what
is missing or drifted under the same document id, deleting and confirming absent
first whatever the server may still hold (olo.hindsight_replace: a corrected row's server
basis is unknown).  Historical documents (ledger versions, signals) keep their ids, so
recovery never duplicates them.

  ===========================  ==============  ================================
  server                       outbox          becomes
  ===========================  ==============  ================================
  absent                       confirmed       failed (reported as missing)
  present, differs             confirmed       failed (reported as drifted)
  present, differs, or held    failed          basis forgotten (reported as drifted)
  where it was recorded absent
  present, matches             failed          reported only (present_unconfirmed)
  present, not desired         any / none      reported only (unexpected)
  ===========================  ==============  ================================

'failed' only means "not confirmed": the stage resubmits it.  Retry
budgets count failed *operations*, so a reconciliation never uses one up.
A document a cancelled or failed retain left on the server is resubmitted,
not confirmed: Hindsight writes the document row before its extraction
finishes, so its presence does not prove it was processed.  Resubmission is
a retry of that same rendering, or a deletion before another.

One exception to "never deletes", for the business bank (X1): every document the business bank
holds that olo.db does not want and the outbox does not track is unauthorized, whatever its
prefix (an orphan outcome document, a counterparty's ``sig:`` document that reached it) — it is
queued in ``hindsight_pending_retirements``, the projection stage deletes it
(``olo.projection._retire``) and then owes a mental-model refresh, and until then the bank is
reported ``contaminated``, never ``ok`` (F7).  Reconciliation itself still writes nothing to
Hindsight.

The desired set is the whole business's (``olo.projection.desired_all``): every source's
signals and the business-wide documents once, so a bank whose database holds no signal yet still
recovers its owner facts and other documents.  The business bank's desired set depends on the
executor configuration it renders: reconciliation uses the one the scheduled projection records
(``projection_settings``), and refuses (``ReconcileRefused``) rather than classify
``config:enforced`` as obsolete when it is not known.

Bank isolation holds: only the business's bound bank is read.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field
from typing import Any

from olo.hindsight.lifecycle import position

__all__ = ["ReconcileRefused", "ReconcileReport", "authoritative_enforced_config",
           "mark_bank_lost", "reconcile_bank", "server_documents"]


class ReconcileRefused(Exception):
    """The bank's desired set cannot be established (its configuration is unknown or
    unreadable); nothing was changed."""

_DDL = """\
CREATE TABLE IF NOT EXISTS hindsight_reconciliations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    bank_id     TEXT NOT NULL,
    at          TEXT NOT NULL,
    trigger     TEXT NOT NULL,           -- scheduled | bank_recreated | restart | operator
    status      TEXT NOT NULL,           -- ok | recovered | bank_missing | failed
    report      TEXT NOT NULL,           -- JSON ReconcileReport
    lifecycle_position INTEGER           -- olo.hindsight.lifecycle, before the bank was read
);
"""


@dataclass
class ReconcileReport:
    bank_missing: bool = False
    server_documents: int = 0
    confirmed: int = 0
    missing: list[str] = field(default_factory=list)
    drifted: list[str] = field(default_factory=list)
    present_unconfirmed: list[str] = field(default_factory=list)  # held, resubmitted anyway
    retired: list[str] = field(default_factory=list)     # confirmed, no longer desired, absent
    #: Confirmed, no longer desired, still on the server: its retirement has not taken effect.
    obsolete: list[str] = field(default_factory=list)
    unexpected: list[str] = field(default_factory=list)   # on the server, not desired
    orphaned: list[str] = field(default_factory=list)     # business bank: queued for deletion
    pending_retirements: int = 0                          # still to be deleted from the bank

    @property
    def status(self) -> str:
        """bank_missing, contaminated (the bank holds documents olo.db does not want, or
        deletions are still owed), recovered (documents resubmitted) or ok."""
        if self.bank_missing:
            return "bank_missing"
        if self.unexpected or self.obsolete or self.pending_retirements:
            return "contaminated"
        return "recovered" if (self.missing or self.drifted) else "ok"

    def summary(self) -> dict[str, Any]:
        return {"status": self.status, "server_documents": self.server_documents,
                "confirmed": self.confirmed, "missing": len(self.missing),
                "drifted": len(self.drifted), "present_unconfirmed": len(self.present_unconfirmed),
                "unexpected": len(self.unexpected), "retired": len(self.retired),
                "obsolete": len(self.obsolete),
                "orphaned": len(self.orphaned),
                "pending_retirements": self.pending_retirements}


def migrate(conn: sqlite3.Connection) -> None:
    from olo.store import migrate as migrate_store
    migrate_store(conn)              # the outbox's server basis (olo.hindsight_replace)
    conn.executescript(_DDL)
    if "lifecycle_position" not in {r[1] for r in conn.execute(
            "PRAGMA table_info(hindsight_reconciliations)")}:
        conn.execute("ALTER TABLE hindsight_reconciliations ADD COLUMN lifecycle_position INTEGER")
    conn.commit()


def _log(conn: sqlite3.Connection, bank_id: str, now: str, trigger: str, status: str,
         report: dict, position: int) -> None:
    conn.execute("INSERT INTO hindsight_reconciliations (bank_id, at, trigger, status, report,"
                 " lifecycle_position) VALUES (?,?,?,?,?,?)",
                 (bank_id, now, trigger, status, json.dumps(report), position))


def server_documents(client: Any, bank_id: str, page_size: int = 200) -> dict[str, dict] | None:
    """Every document the bank holds (id → listing row); None if no bank."""
    from olo.hindsight.client import HindsightAPIError
    out: dict[str, dict] = {}
    offset = 0
    while True:
        try:
            page = client.list_documents(limit=page_size, offset=offset, bank_id=bank_id) or {}
        except HindsightAPIError as exc:
            if exc.status_code == 404:
                return None
            raise
        items = page.get("items") or []
        for item in items:
            out[str(item.get("id"))] = item
        if len(items) < page_size:
            return out
        offset += page_size


def _matches(server: dict, wanted: dict) -> bool:
    """The server's copy carries what Olo sent.

    Hindsight 1.2.1's document listing always carries the document's tags
    (they include ``ledger:current`` / ``ledger:superseded``, so a ledger
    document left behind by a newer version is caught); its metadata is
    compared when the server reports any.  Content changes are the outbox
    fingerprint's job: a changed document is resubmitted by the stage.
    """
    if set(server.get("tags") or []) != set(wanted.get("tags") or []):
        return False
    got_meta = server.get("document_metadata") or {}
    if not got_meta:
        return True
    want_meta = wanted.get("metadata") or {}
    return {k: str(v) for k, v in got_meta.items()} == {k: str(v) for k, v in want_meta.items()}


def _role(conn: sqlite3.Connection, bank_id: str) -> str:
    """The role this database bound *bank_id* to (olo.projection.ROLES)."""
    row = conn.execute("SELECT 1 FROM olo_bindings WHERE name='hindsight_business_bank_id'"
                       " AND value=?", (bank_id,)).fetchone()
    return "business" if row else "counterparty"


def authoritative_enforced_config(conn: sqlite3.Connection, given=None):
    """The executor configuration the business bank renders, as the scheduled projection
    recorded it (``projection_settings``): a Path, or None for none.  *given* (an operator's
    explicit path) must be that same file.  Raises ReconcileRefused when it is not recorded, or
    *given* names another file."""
    from pathlib import Path
    from olo.memory.schema import migrate as migrate_memory
    migrate_memory(conn)
    row = conn.execute("SELECT value FROM projection_settings WHERE name='enforced_config'"
                       ).fetchone()
    if row is None:
        raise ReconcileRefused(
            "the executor configuration the business bank renders is not recorded yet (the "
            "scheduled projection records it); the business bank is not reconciled")
    recorded = Path(row[0]) if row[0] else None
    if given is not None and (recorded is None
                              or Path(given).resolve() != recorded.resolve()):
        raise ReconcileRefused(
            f"--enforced-config {given} is not the configuration the scheduled projection "
            f"renders ({row[0] or 'none'}); the business bank is not reconciled")
    return recorded


def _desired(conn: sqlite3.Connection, bank_id: str, await_commitment: bool,
             enforced_config=None) -> dict[str, tuple[dict, str]]:
    """Every document the bank should hold, for the whole business (F7)."""
    from olo.memory.documents import BusinessBankRefused
    from olo.projection import _fingerprint, desired_all
    role = _role(conn, bank_id)
    if role == "business":
        _check_configuration(conn, bank_id, enforced_config)
    try:
        items = desired_all(conn, role, await_commitment=await_commitment,
                            enforced_config=enforced_config)
    except BusinessBankRefused as exc:
        raise ReconcileRefused(f"the business bank's documents cannot be established: {exc}"
                               ) from exc
    return {item["document_id"]: (item, _fingerprint(item)) for item in items}


def _check_configuration(conn: sqlite3.Connection, bank_id: str, enforced_config) -> None:
    """Refuse to reconcile the business bank without the configuration it renders: with none
    named, ``config:enforced`` would be classified obsolete (F7)."""
    if enforced_config is not None:
        return
    row = conn.execute("SELECT value FROM projection_settings WHERE name='enforced_config'"
                       ).fetchone()
    tracked = conn.execute("SELECT 1 FROM hindsight_projection WHERE bank_id=?"
                           " AND signal_id='config:enforced'", (bank_id,)).fetchone()
    if (row is not None and row[0]) or (row is None and tracked):
        raise ReconcileRefused(
            "the business bank renders an executor configuration that was not named; it is "
            "not reconciled (config:enforced would be taken for obsolete)")


def mark_bank_lost(conn: sqlite3.Connection, bank_id: str, now: str, trigger: str, *,
                   await_commitment: bool = True, enforced_config=None, lease=None) -> int:
    """The bank was lost (recreated empty): every confirmed document olo.db
    still wants is missing.  Returns how many; the stage resubmits them.  *lease*: the
    projection lease the caller holds, held in the write (olo.hindsight.lease)."""
    from olo.hindsight.lease import begin_held
    migrate(conn)
    from olo.memory.schema import migrate as migrate_memory
    migrate_memory(conn)
    wanted = _desired(conn, bank_id, await_commitment, enforced_config)
    begin_held(conn, lease)
    try:
        docs = [r[0] for r in conn.execute(
            "SELECT signal_id FROM hindsight_projection WHERE bank_id=? AND status='confirmed'",
            (bank_id,)) if r[0] in wanted]
        for doc in docs:
            _unconfirm(conn, bank_id, doc)
        from olo.hindsight_derived import WHOLE_BANK, owe_invalidation
        if conn.execute("SELECT 1 FROM hindsight_projection WHERE bank_id=? AND"
                        " COALESCE(retained_scope, '*') != ''", (bank_id,)).fetchone():
            owe_invalidation(conn, bank_id, WHOLE_BANK, now, f"bank lost ({trigger})")
        n = len(docs)
        report = ReconcileReport(bank_missing=True)
        _log(conn, bank_id, now, trigger, "bank_missing",
             {**report.summary(), "marked_missing": n}, position(conn))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return n


def reconcile_bank(conn: sqlite3.Connection, client: Any, bank_id: str, now: str, *,
                   trigger: str = "scheduled", await_commitment: bool = True,
                   enforced_config=None, lease=None) -> ReconcileReport:
    """Compare the bank with olo.db and correct the outbox (see module doc).  *lease*: the
    projection lease the caller holds (olo.hindsight.lease): each write holds it, and a lost
    lease ends the reconciliation with nothing recorded (LeaseLost)."""
    from olo.hindsight.lease import begin_held
    from olo.memory.schema import migrate as migrate_memory
    from olo.store import LeaseLost
    migrate(conn)
    migrate_memory(conn)
    report = ReconcileReport()
    desired = _desired(conn, bank_id, await_commitment, enforced_config)
    before = position(conn)                  # a restart while the bank is read counts as later
    try:
        held = server_documents(client, bank_id)
    except LeaseLost:
        raise
    except Exception as exc:
        begin_held(conn, lease)
        _log(conn, bank_id, now, trigger, "failed",
             {"error": f"{type(exc).__name__}: {exc}"[:300]}, before)
        conn.execute("COMMIT")
        raise
    if held is None:
        report.bank_missing = True
        held = {}
    report.server_documents = len(held)
    outbox = {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT signal_id, content_sha256, status FROM hindsight_projection WHERE bank_id=?",
        (bank_id,))}
    from olo.hindsight_replace import ABSENT, bases
    basis = bases(conn, bank_id, outbox)
    submitted = {r[0]: r[1] for r in conn.execute(
        "SELECT p.signal_id, o.submitted_at FROM hindsight_projection p"
        " JOIN hindsight_operations o ON o.operation_id = p.operation_id"
        " WHERE p.bank_id=?", (bank_id,))}
    in_flight = {r[0] for r in conn.execute(
        "SELECT d.document_id FROM hindsight_operation_docs d JOIN hindsight_operations o"
        " ON o.operation_id = d.operation_id WHERE o.bank_id=? AND o.status='submitted'",
        (bank_id,))}
    begin_held(conn, lease)
    try:
        for doc, (fp, status) in sorted(outbox.items()):
            if doc in in_flight:
                continue                      # its operation decides
            server = held.get(doc)
            wanted = desired.get(doc)
            if status == "confirmed":
                if server is None and wanted is None:
                    report.retired.append(doc)    # no longer projected: nothing to redo
                elif server is None:
                    report.missing.append(doc)
                    # Unexpectedly absent: what was learned from it is invalidated (§5).
                    from olo.hindsight_derived import owe_invalidation, row_scope
                    owe_invalidation(conn, bank_id, "*" if _role(conn, bank_id) == "business"
                                     else row_scope(conn, bank_id, doc), now, f"missing {doc}")
                    _unconfirm(conn, bank_id, doc)
                elif wanted is None:
                    report.obsolete.append(doc)   # its retirement failed: still on the server
                elif not _matches(server, wanted[0]):
                    report.drifted.append(doc)
                    _unconfirm(conn, bank_id, doc)
                else:
                    report.confirmed += 1
            elif server is not None and wanted is not None and (
                    basis[doc] == ABSENT or not _matches(server, wanted[0])):
                # Not confirmed, and the server's copy contradicts the evidence for it: it is
                # not the absence recorded, or not the rendering wanted.  The evidence is
                # forgotten, so no retry is sent over that copy before it is cleared (§5).
                report.drifted.append(doc)
                _unconfirm(conn, bank_id, doc)
            elif server is not None and _written_since(server, submitted.get(doc)):
                report.present_unconfirmed.append(doc)
        report.unexpected = sorted(d for d in held if d not in desired and d not in outbox)
        if _role(conn, bank_id) == "business":
            # Every unexpected document of the business bank is unauthorized, whatever its
            # prefix: queued for deletion (F7).
            report.orphaned = list(report.unexpected)
            for doc in report.orphaned:
                conn.execute(
                    "INSERT OR IGNORE INTO hindsight_pending_retirements (bank_id, document_id,"
                    " reason, noted_at) VALUES (?,?,?,?)",
                    (bank_id, doc, "unwanted by olo.db, untracked (reconciliation)", now))
        report.pending_retirements = conn.execute(
            "SELECT COUNT(*) FROM hindsight_pending_retirements WHERE bank_id=?",
            (bank_id,)).fetchone()[0]
        _log(conn, bank_id, now, trigger, report.status,
             {**report.summary(), "missing_ids": report.missing[:50],
              "drifted_ids": report.drifted[:50], "unexpected_ids": report.unexpected[:50],
              "obsolete_ids": report.obsolete[:50], "orphaned_ids": report.orphaned[:50]}, before)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return report


def _written_since(server: dict, submitted_at: str | None) -> bool:
    """The server wrote this document at or after its latest submission, so
    the copy it holds is that submission's, not an older version."""
    from olo.ledger import utc_instant
    written = utc_instant(str(server.get("updated_at") or "").replace("Z", "+00:00"))
    sent = utc_instant(str(submitted_at or "").replace("Z", "+00:00"))
    return written is not None and sent is not None and written >= sent


def _unconfirm(conn: sqlite3.Connection, bank_id: str, doc: str) -> None:
    """Not confirmed, and what the server holds is unknown: before anything is retained again
    the document is deleted and confirmed absent (olo.hindsight_replace)."""
    conn.execute("UPDATE hindsight_projection SET status='failed', confirmed_at=NULL,"
                 " server_basis=NULL WHERE signal_id=? AND bank_id=?", (doc, bank_id))


def last_reconciliation(conn: sqlite3.Connection, bank_id: str) -> dict | None:
    migrate(conn)
    row = conn.execute(
        "SELECT at, trigger, status, report, lifecycle_position FROM hindsight_reconciliations WHERE bank_id=?"
        " ORDER BY id DESC LIMIT 1", (bank_id,)).fetchone()
    return None if row is None else {"at": row[0], "trigger": row[1], "status": row[2],
                                     "lifecycle_position": row[4], **json.loads(row[3])}


def report_dict(report: ReconcileReport) -> dict:
    return asdict(report)
