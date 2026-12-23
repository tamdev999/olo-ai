"""olo/health.py — persisted pipeline health and operator-visible backlog.

The audit found that the worker reported silent success while the
authoritative pipeline was degraded: budget stops, an unreachable or
unprepared Hindsight, unavailable usage statistics and signals awaiting an
operator never reached stdout or olo.db.

``record_run`` stores each stage's outcome per source (``pipeline_health``:
ingest, identity, commitment, projection, operator) on every run, so the
state survives restarts and ``hermes olo status`` can show it.  ``backlog``
counts what is waiting at each stage, straight from the tables that own it.
``assess`` turns both into the conditions an operator must see.

Degradation of a run is anything that stopped this run's processing short
(a failed fetch, a stage error, a budget or statistics stop, failed or lost
Hindsight work).  Items needing an operator — identity questions (ambiguous
identities, conflicted identifiers) and documents out of retries — are
counted separately; a run that adds new ones is reported as not successful
even if its own work completed.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

__all__ = ["Condition", "RunHealth", "assess", "backlog", "last_work", "record_run",
           "record_work"]

STAGES = ("ingest", "identity", "commitment", "projection", "operator")

#: Projection counters that mean the stage did not complete its work.
PROJECTION_DEGRADED = (
    "bank_unprepared", "stats_unavailable", "budget_exceeded", "unregistered_strategy",
    "failed", "lost", "cancelled", "cancelled_persisted", "consolidation_failed",
    "consolidation_lost", "consolidation_cancelled", "consolidation_retries_exhausted",
    "consolidation_capped", "consolidation_unknown", "consolidation_failed_memories",
    # Batch 4: the bank was lost and is being re-projected; a reconciliation failed.
    "bank_recreated", "reconcile_failed",
    # X1: the bank's documents were refused (the business bank's gate, an unreadable
    # enforced configuration) or a retired document could not be deleted.
    "refused", "retire_failed",
    # X1 remediation (F6, D2): mental-model work that did not complete or could not be served,
    # an owed refresh held back by its cap, a budget-stop sweep that could not cancel.
    "mental_model_failed", "mental_model_lost", "mental_model_cancelled",
    "mental_models_unavailable", "mental_models_refresh_capped", "sweep_failed",
    "sweep_unresolved",
    # X2 replacement: a changed rendering whose deletion could not be confirmed (the earlier
    # rendering stays, unrecalled, and nothing is retained over it until it is).
    "replace_deferred",
    # X2 unsettled operations (§5): a changed rendering, or a retirement, waiting on an
    # operation that may still write the document (released by a Hindsight restart).
    "replace_waiting", "replace_waiting_documents", "retire_waiting",
    # X2 derived memory (§5 Derived invalidation): learned memory that could not be cleared yet
    # (waiting on a consolidation, or a failed clear); a consolidation or model request overdue
    # (reported, never cancelled: Hindsight ends stalled work itself).
    "invalidation_waiting", "invalidation_failed", "operations_overdue",
    # Documents neither projected now nor retirable (content unreadable, commitment unsettled):
    # kept on the server, so their scope's learned memory stays withheld (§5).
    "learned_withheld_documents",
)
#: The business bank's counters that also mean it is not healthy: documents olo.db does not
#: want found in it, and deletions still owed (F7).
BUSINESS_DEGRADED = ("reconcile_unexpected", "retire_pending")
#: Ingest errors no retry will fix.
_OPERATOR_ERRORS = (
    ("auth revoked or expired", "oauth: reconnect the Google account"),
    ("scope missing", "oauth: reconnect with the required scopes"),
    ("CursorStalled", "sync stalled: inspect the source cursor"),
    ("sync appears blocked", "sync stalled: run `hermes olo checkpoint reset`"),
)


@dataclass(frozen=True)
class Condition:
    severity: str          # 'degraded' | 'attention' | 'stalled'
    stage: str
    message: str


@dataclass(frozen=True)
class RunHealth:
    degraded: tuple[str, ...] = ()
    attention_total: int = 0
    attention_new: int = 0


def _upsert(conn: sqlite3.Connection, source: str, stage: str, now: str, status: str,
            detail: dict, needs_operator: Optional[str]) -> None:
    prev = conn.execute(
        "SELECT consecutive_failures FROM pipeline_health WHERE source=? AND stage=?",
        (source, stage)).fetchone()
    failures = 0 if status in ("ok", "disabled") else (int(prev[0]) if prev else 0) + 1
    conn.execute(
        "INSERT INTO pipeline_health (source, stage, last_attempt_at, last_success_at, status,"
        " detail, consecutive_failures, needs_operator) VALUES (?,?,?,?,?,?,?,?)"
        " ON CONFLICT(source, stage) DO UPDATE SET last_attempt_at=excluded.last_attempt_at,"
        "  last_success_at=COALESCE(excluded.last_success_at, pipeline_health.last_success_at),"
        "  status=excluded.status, detail=excluded.detail,"
        "  consecutive_failures=excluded.consecutive_failures,"
        "  needs_operator=excluded.needs_operator",
        (source, stage, now, now if status == "ok" else None, status,
         json.dumps(detail, sort_keys=True, default=str)[:4000], failures, needs_operator))


def _nonzero(counts: dict, keys) -> dict:
    """Degraded counters, including the business bank's (``business_bank``, X1)."""
    out = {k: counts[k] for k in keys if counts.get(k)}
    inner = counts.get("business_bank")
    if isinstance(inner, dict):
        out.update({f"business_bank.{k}": inner[k] for k in (*keys, *BUSINESS_DEGRADED)
                    if inner.get(k)})
        out.update({f"business_bank.{k}": v for k, v in inner.items()
                    if k.endswith("_reason") and v})
    return out


#: Steps of a run, before its stages, whose failure is recorded (olo.runner: ``ds["errors"]``).
_STEPS = ("participants", "resettlement", "canonical")


def record_run(conn: sqlite3.Connection, source: str, now: str, *, run_status: str,
               error: Optional[str], fetched: int, inserted: int,
               identity: tuple[int, int, int], commitment_enabled: bool,
               commitment: dict, projection_enabled: bool, projection: dict,
               stage_errors: Optional[dict] = None, coverage: Optional[dict] = None,
               ) -> RunHealth:
    """Persist this run's stage outcomes; return what made it not successful.

    ``coverage`` is the last batch's ``FetchBatch.coverage``: when the source
    still has streams to visit (a Calendar cycle cut short by its budget) the
    ingest stage is ``degraded`` with the coverage in its detail, not ``ok``.
    """
    stage_errors = stage_errors or {}
    degraded: list[str] = []
    conn.execute("BEGIN IMMEDIATE")
    try:
        ok = run_status in ("succeeded", "partial")
        incomplete = ok and bool(coverage) and not coverage.get("complete", True)
        operator = next((msg for marker, msg in _OPERATOR_ERRORS if error and marker in error), None)
        _upsert(conn, source, "ingest", now,
                "degraded" if incomplete else ("ok" if ok else "failed"),
                {"run_status": run_status, "fetched": fetched, "inserted": inserted,
                 "error": (error or "")[:300],
                 **({"coverage": coverage} if coverage else {})}, operator)
        if not ok:
            degraded.append(f"ingest {run_status}: {(error or '')[:160]}")
        elif incomplete:
            degraded.append(f"ingest incomplete: {coverage.get('pending')} of "
                            f"{coverage.get('calendars', '?')} streams still pending")

        resolved, unresolved, failed = identity
        id_err = stage_errors.get("identity")
        _upsert(conn, source, "identity", now,
                "failed" if id_err else ("degraded" if failed else "ok"),
                {"resolved": resolved, "unresolved": unresolved, "failed": failed,
                 **({"error": id_err[:300]} if id_err else {})}, None)
        if id_err:
            degraded.append(f"identity failed (its signals stay pending): {id_err[:160]}")
        elif failed:
            degraded.append(f"identity: {failed} signals failed resolution")

        # The steps run before the stages (re-settlement, the participant-rule migration, the
        # representation switch): each recorded, and a failure degrades the run.
        for step in _STEPS:
            err = stage_errors.get(step)
            status = ("degraded" if err and err.endswith("left for the next run")
                      else "failed" if err else "ok")
            _upsert(conn, source, step, now, status, {"error": err[:300]} if err else {}, None)
            if err:
                degraded.append(f"{step} {status}: {err[:160]}")

        for stage, enabled, counts, keys in (
                ("commitment", commitment_enabled, commitment, ()),
                ("projection", projection_enabled, projection, PROJECTION_DEGRADED)):
            if not enabled:
                _upsert(conn, source, stage, now, "disabled", {}, None)
                continue
            bad = _nonzero(counts, keys)
            bad.update({k: v for k, v in counts.items() if k.endswith("_reason") and v})
            err = stage_errors.get(stage)
            status = "failed" if err else ("degraded" if bad else "ok")
            _upsert(conn, source, stage, now, status,
                    {"counts": counts, **({"error": err[:300]} if err else {})}, None)
            if err:
                degraded.append(f"{stage} failed: {err[:160]}")
            elif bad:
                degraded.append(f"{stage}: {bad}")

        attention_total, attention_new = 0, 0
        if commitment_enabled or projection_enabled:
            waiting = _operator_items(conn)
            attention_total = sum(waiting.values())
            prev = conn.execute(
                "SELECT detail FROM pipeline_health WHERE source=? AND stage='operator'",
                (source,)).fetchone()
            before = json.loads(prev[0]).get("total", 0) if prev else 0
            attention_new = max(0, attention_total - before)
            _upsert(conn, source, "operator", now, "degraded" if attention_total else "ok",
                    {"total": attention_total, **waiting},
                    "items awaiting an operator" if attention_total else None)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return RunHealth(tuple(degraded), attention_total, attention_new)


def last_work(conn: sqlite3.Connection, key: str) -> dict:
    """What the last finished pass recorded of itself; empty when there is none."""
    row = conn.execute("SELECT detail FROM pipeline_health WHERE stage='work' AND source=?",
                       (key,)).fetchone()
    return json.loads(row[0] or "{}") if row else {}


def record_work(conn: sqlite3.Connection, key: str, now: str, failed: bool, detail: dict) -> None:
    """Persist how the business's last scheduled work pass ended (olo.work).  What it left owed
    without a fault is in *detail*, and is no failure (A56)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        _upsert(conn, key, "work", now, "failed" if failed else "ok", detail, None)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _scalar(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    try:
        return int(conn.execute(sql, params).fetchone()[0] or 0)
    except sqlite3.OperationalError:
        return 0                      # table not created yet on this database


def _operator_items(conn: sqlite3.Connection) -> dict[str, int]:
    """Items no automatic retry will settle."""
    return {
        # Once per message, whichever of its records are ambiguous (olo.canonical, R15).
        "identity_ambiguous": _scalar(
            conn, "SELECT COUNT(*) FROM (SELECT DISTINCT sr.source, CASE WHEN"
                  " s.kind='email.content' AND sr.signal_id LIKE 'c:%' THEN substr(sr.signal_id, 3)"
                  " ELSE sr.signal_id END FROM signal_resolution sr JOIN signals s"
                  " ON s.source=sr.source AND s.external_id=sr.signal_id"
                  " WHERE sr.identity_status='ambiguous')"),
        "identifier_conflicts": _scalar(
            conn, "SELECT COUNT(DISTINCT identifier_type || ':' || identifier_value)"
                  " FROM identifier_conflicts WHERE resolved_contact_id IS NULL"),
        "projection_retries_exhausted": _scalar(
            conn, "SELECT COUNT(*) FROM (SELECT d.document_id FROM hindsight_operation_docs d"
                  " JOIN hindsight_operations o ON o.operation_id=d.operation_id"
                  " JOIN hindsight_projection p ON p.signal_id=d.document_id AND p.bank_id=o.bank_id"
                  " WHERE o.status IN ('failed','lost','cancelled') AND p.status='failed'"
                  "   AND COALESCE(o.settled_at, o.submitted_at) > COALESCE((SELECT MAX(r.requeued_at)"
                  "       FROM hindsight_requeues r WHERE r.document_id=d.document_id"
                  "       AND r.bank_id=o.bank_id), '')"
                  " GROUP BY o.bank_id, d.document_id HAVING COUNT(*) >= 3)"),
        # A business-bank document the gate holds (B3): only the owner's correction, scoping
        # or retraction releases it, so it counts as attention, like the items above.
        "business_bank_held": _scalar(conn, "SELECT COUNT(*) FROM business_bank_holds"),
        # A stored signal reference that named no single signal when signals became
        # source-qualified (F8): it authorises nothing until an operator resolves it.
        "signal_references_unresolved": _unresolved_references(conn),
        # A wait that ended without what a message since activation lacks (olo.waits, A8): no
        # retry is scheduled, and no work item is made of it.
        "information_gaps": _information_gaps(conn),
    }


def _information_gaps(conn: sqlite3.Connection) -> int:
    from olo.waits.health import escalated
    return len(escalated(conn))


def _unresolved_references(conn: sqlite3.Connection) -> int:
    from olo.memory.signal_migration import unresolved_references
    return sum(unresolved_references(conn).values())


def _ledger_unprojected(conn: sqlite3.Connection) -> int:
    """Ledger documents Olo projects (olo.projection: one per confirmed version, per
    counterparty) that Hindsight has not confirmed."""
    from olo.projection import ledger_document_ids
    try:
        confirmed = {r[0] for r in conn.execute(
            "SELECT signal_id FROM hindsight_projection WHERE status='confirmed'")}
    except sqlite3.OperationalError:
        confirmed = set()
    return len(ledger_document_ids(conn) - confirmed)


def backlog(conn: sqlite3.Connection) -> dict[str, Any]:
    """What is waiting at each stage, from the tables that own it."""
    def by(column: str) -> dict[str, int]:
        try:
            return {r[0]: int(r[1]) for r in conn.execute(
                f"SELECT {column}, COUNT(*) FROM signal_resolution GROUP BY {column}")}
        except sqlite3.OperationalError:
            return {}

    return {
        "identity": by("identity_status"),
        "commitment": by("commitment_status"),
        "projection_outbox": {r[0]: int(r[1]) for r in _rows(
            conn, "SELECT status, COUNT(*) FROM hindsight_projection GROUP BY status")},
        "operations_in_flight": _scalar(
            conn, "SELECT COUNT(*) FROM hindsight_operations WHERE status='submitted'"),
        "ledger_versions": _scalar(conn, "SELECT COUNT(*) FROM provider_record_versions"),
        "ledger_unprojected": _ledger_unprojected(conn),
        "operator": _operator_items(conn),
        # Received mail whose recipients include none of the business's known identifiers (an
        # alias, a list, a blind copy): its unknown recipients get no contact, so a missing alias
        # shows here (decision A, Fable, X2).
        "received_without_business_recipient": _scalar(
            conn, "SELECT COUNT(*) FROM signals s JOIN signal_resolution sr"
                  " ON sr.signal_id=s.external_id AND sr.source=s.source"
                  " WHERE sr.participants_rule=1 AND COALESCE(sr.commitment_outcome, '')"
                  "  != 'superseded'"
                  # Each message once, as its representation (olo.canonical, R15).
                  " AND NOT (s.kind IN ('email.sent','email.received') AND EXISTS (SELECT 1"
                  "  FROM canonical_representation r WHERE r.source=s.source"
                  "  AND r.canonical_id=s.external_id))"
                  " AND NOT (s.kind='email.content' AND NOT EXISTS (SELECT 1 FROM"
                  "  canonical_representation r WHERE r.source=s.source"
                  "  AND r.canonical_id=substr(s.external_id, 3)) AND EXISTS (SELECT 1 FROM"
                  "  signals m WHERE m.source=s.source AND m.external_id=substr(s.external_id, 3)"
                  "  AND m.kind IN ('email.sent','email.received')))"
                  " AND (s.kind='email.received'"
                  "  OR (s.kind='email.content'"
                  "      AND COALESCE(json_extract(s.payload,'$.direction'),'received')!='sent'))"
                  " AND NOT EXISTS (SELECT 1 FROM signal_addresses a WHERE a.source=s.source"
                  "  AND a.signal_id=s.external_id AND a.role IN ('to','cc','bcc')"
                  "  AND a.disposition='own')"),
        # One entry per canonical signal (olo.canonical, R15).
        "canonical": _canonical_summary(conn),
        # The commitment writer's outcomes, replays and unrecorded promisees (olo.promises).
        "commitments": _promises_summary(conn),
        # What messages still lack, and what never came (olo.waits).
        "missing_information": _missing_summary(conn),
        # Copies of purged content an earlier build had stored again, since removed (A25).
        "purged_copies_removed": _purged_copies(conn),
        # What was written from purged content, withheld, and statements owed again (A29, A31).
        "purged": _purged_summary(conn),
        "mailbox_states": {r[0]: int(r[1]) for r in _rows(
            conn, "SELECT state, COUNT(*) FROM gmail_message_state GROUP BY state")},
        # The verifiers live in the owner-only store (olo.operator.attach_secrets): with it not
        # attached to *conn*, how many operators there are is unknown, not zero.
        "operators": _count_or_none(
            conn, "SELECT COUNT(*) FROM opsec.operator_credentials WHERE revoked_at IS NULL"),
        "processing": processing(conn),
        # What is owed a decision, work items, due signals and Jev's standing (olo.work.report).
        "work": _work_summary(conn),
    }


def _work_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    from olo.work.report import summary
    return summary(conn)


def _canonical_summary(conn: sqlite3.Connection) -> dict[str, int]:
    from olo.canonical import summary
    return summary(conn)


def _promises_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    from olo.promises.health import summary
    return summary(conn)


def _purged_copies(conn: sqlite3.Connection) -> int:
    from olo.purges import copies_removed
    return copies_removed(conn)


def _purged_summary(conn: sqlite3.Connection) -> dict[str, int]:
    from olo.purges import summary
    return summary(conn)


def _missing_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    from olo.waits.health import summary
    return summary(conn)


def processing(conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
    """Every unfinished item, by what it waits for.

    ``incomplete`` settles on later runs by itself (pending, retrying, in
    flight); ``permanent`` never does until re-queued (``hermes olo retry``);
    ``awaiting_operator`` needs a decision (``hermes olo review`` / ``resolve``).
    """
    op = _operator_items(conn)
    return {
        "incomplete": {
            "identity_pending": _scalar(
                conn, "SELECT COUNT(*) FROM signal_resolution WHERE identity_status='pending'"),
            "commitment_pending": _scalar(
                conn, "SELECT COUNT(*) FROM signal_resolution WHERE commitment_status='pending'"),
            "projection_unconfirmed": _scalar(
                conn, "SELECT COUNT(*) FROM hindsight_projection WHERE status != 'confirmed'")
            - op["projection_retries_exhausted"],
            "operations_in_flight": _scalar(
                conn, "SELECT COUNT(*) FROM hindsight_operations WHERE status='submitted'"),
        },
        "permanent": {
            "projection_retries_exhausted": op["projection_retries_exhausted"],
            # A provider revision the ledger refused (olo.calendar_commitments).
            "ledger_invalid": _scalar(
                conn, "SELECT COUNT(*) FROM signal_resolution"
                      " WHERE commitment_outcome='ledger_invalid' AND commitment_status='skipped'"),
        },
        # What waits on a person, by category (I13): identity questions, information that never
        # arrived for a message since activation (A8), handoffs, approvals and configuration.  An
        # uncertain execution is in the executor's own ledger (``olo-operator``), not here.
        "awaiting_operator": {**{k: op[k] for k in ("identity_ambiguous", "identifier_conflicts",
                                                    "information_gaps")}, **_work_waiting(conn)},
    }


def _work_waiting(conn: sqlite3.Connection) -> dict[str, int]:
    from olo.work.report import waiting_on_person
    return waiting_on_person(conn)


def _count_or_none(conn: sqlite3.Connection, sql: str) -> Optional[int]:
    """A count, or None when its table cannot be read on *conn*."""
    try:
        return int(conn.execute(sql).fetchone()[0] or 0)
    except sqlite3.OperationalError:
        return None


def _rows(conn: sqlite3.Connection, sql: str) -> list:
    try:
        return conn.execute(sql).fetchall()
    except sqlite3.OperationalError:
        return []


def _business_bank_conditions(conn: sqlite3.Connection) -> list[Condition]:
    """X1: documents the business bank's gate holds back (the owner must correct, scope or
    retract them), mental-model refreshes still owed after a deletion, and deletions waiting."""
    out = []
    for doc, version, reason, since in _rows(
            conn, "SELECT document_id, version, reason, held_at FROM business_bank_holds"
                  " ORDER BY document_id"):
        out.append(Condition("attention", "business_bank",
                             f"held {doc} (version {version}) since {since}: {reason}; correct,"
                             " scope or retract it"))
    for bank, since, requests, error in _rows(
            conn, "SELECT bank_id, since, requests, last_error FROM hindsight_refresh_due"):
        out.append(Condition(
            "degraded" if error else "attention", "business_bank",
            f"bank {bank}: mental models owe a refresh since {since} ({requests} request(s)"
            + (f"; last error {error[:120]}" if error else "") + ")"))
    for bank, n in _rows(conn, "SELECT bank_id, COUNT(*) FROM hindsight_pending_retirements"
                               " GROUP BY bank_id"):
        out.append(Condition("degraded", "business_bank",
                             f"bank {bank}: {n} unwanted document(s) waiting to be deleted"))
    for bank, status, at in _rows(
            conn, "SELECT r.bank_id, r.status, r.at FROM hindsight_reconciliations r"
                  " JOIN olo_bindings b ON b.value = r.bank_id"
                  "  AND b.name = 'hindsight_business_bank_id'"
                  " WHERE r.id = (SELECT MAX(id) FROM hindsight_reconciliations"
                  "               WHERE bank_id = r.bank_id)"):
        if status == "contaminated":
            out.append(Condition("degraded", "business_bank",
                                 f"bank {bank}: its last reconciliation ({at}) found documents"
                                 " olo.db does not want"))
    return out


def assess(conn: sqlite3.Connection, now: datetime, *,
           stale_after: timedelta = timedelta(hours=2)) -> list[Condition]:
    """Every condition an operator must see, worst first."""
    out: list[Condition] = []
    for r in _rows(conn, "SELECT source, stage, last_attempt_at, last_success_at, status,"
                         " detail, consecutive_failures, needs_operator FROM pipeline_health"
                         " ORDER BY source, stage"):
        source, stage, attempt, success, status, detail, fails, operator = tuple(r)
        if status in ("failed", "degraded") and stage != "operator":
            d = json.loads(detail or "{}")
            incomplete = not (d.get("coverage") or {}).get("complete", True)
            what = (d.get("error") or ({"incomplete coverage": d["coverage"]} if incomplete else None)
                    or _nonzero(d.get("counts") or {}, PROJECTION_DEGRADED)
                    or d)
            out.append(Condition("degraded", f"{source}/{stage}",
                                 f"{status} ({fails} consecutive): {str(what)[:200]}"))
        if operator:
            out.append(Condition("attention", f"{source}/{stage}", operator))
        if stage == "ingest":
            last_ok = datetime.fromisoformat(success) if success else None
            if last_ok is None or now - last_ok > stale_after:
                out.append(Condition(
                    "stalled", f"{source}/ingest",
                    f"no successful ingestion since {success or 'ever'} (last attempt {attempt})"))
    waiting = backlog(conn)
    for name, n in waiting["operator"].items():
        if n:
            out.append(Condition("attention", "operator", f"{n} {name.replace('_', ' ')}"))
    out.extend(_business_bank_conditions(conn))
    from olo.hindsight_unsettled import conditions as unsettled_conditions
    out.extend(Condition("degraded", "hindsight", m) for m in unsettled_conditions(conn))
    from olo.hindsight_derived import conditions as derived_conditions
    out.extend(Condition("attention", "hindsight", m) for m in derived_conditions(conn))
    from olo.canonical import conditions as canonical_conditions
    out.extend(Condition("attention", "signals", m) for m in canonical_conditions(conn))
    from olo.promises.health import conditions as promise_conditions
    out.extend(Condition(severity, "commitments", m) for severity, m in promise_conditions(conn))
    from olo.work.report import conditions as work_conditions
    out.extend(Condition(severity, "work", m)
               for severity, m in work_conditions(conn, waiting["work"], now, stale_after))
    from olo.waits.health import conditions as wait_conditions
    out.extend(Condition(severity, "information", m) for severity, m in wait_conditions(conn))
    from olo.hindsight_service import supervisor_conditions
    for severity, message in supervisor_conditions(conn, now):
        out.append(Condition(severity, "hindsight", message))
    order = {"degraded": 0, "stalled": 1, "attention": 2}
    return sorted(out, key=lambda c: order[c.severity])
