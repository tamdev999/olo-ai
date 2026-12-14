"""Olo AI — run_source(): the full ingest loop.

§5.8: runner algorithm, RunResult, main(argv).

Rules:
- No retry loop; partial/failed runs resume at next scheduled tick (Hermes cron).
- Empty stdout = Hermes no_agent silent success (F1).
- Non-zero exit = Hermes records a failed execution (F1/F9).
- Never print payloads or secrets.
- _fault is for test injection only; never wired to config or env.

No side effects at import time.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from olo.adapters import (
    AdapterConfigError,
    FetchBatch,
    MonitorAdapter,
    SourceError,
    get_adapter,
)
from olo.store import (
    DEFAULT_LEASE_TTL,
    AdapterContractError,
    CheckpointMoved,
    CursorStalled,
    LeaseLost,
    SourceBusy,
    acquire_run,
    backfill_signal_resolution,
    connect,
    ensure_signal_resolution,
    finish_run,
    get_checkpoint,
    get_pending_identity_signals,
    get_resolution_summary,
    ingest_batch,
    migrate,
    record_identity_failed,
    record_identity_resolved,
    record_identity_unresolved,
    utc_now,
)

if TYPE_CHECKING:
    from olo.commitments import CommitmentStageConfig
    from olo.projection import ProjectionConfig

__all__ = [
    "RunResult",
    "run_source",
    "retry_identity_resolution",
]


# ── RunResult ──────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class RunResult:
    """Frozen result of one run_source() invocation."""

    run_id: Optional[str]
    status: str          # succeeded | partial | failed | skipped_busy
    batches: int
    fetched: int
    inserted: int
    duplicates: int
    conflicts: int
    final_cursor: Optional[str]
    error: Optional[str]
    # S2: identity resolution counts (0 when identity stage was not run)
    identity_resolved:   int = 0
    identity_unresolved: int = 0
    identity_failed:     int = 0
    # S5: recovery at run start
    resolution_backfilled: int = 0   # tracking rows recreated after an interrupted ingest
    identity_resumed:      int = 0   # pending signals from earlier runs reprocessed
    # S5 part 2: downstream stages (empty when not enabled)
    commitment: dict = field(default_factory=dict)   # counts by commitment outcome
    projection: dict = field(default_factory=dict)   # Hindsight outbox counts
    # Post-audit batch 1: persisted stage health of this run (olo.health)
    degraded: tuple = ()             # what stopped this run's processing short
    attention_total: int = 0         # items awaiting an operator (S5 stages on)
    attention_new: int = 0           # of which added by this run


@dataclass(frozen=True)
class _StoredSignal:
    """A stored signal, shaped for _run_identity_stage (duck-typed)."""
    external_id: str
    kind: str
    payload: dict


def _load_stored_signals(
    conn: sqlite3.Connection, source: str, signal_ids: list[str],
) -> list[_StoredSignal]:
    """Load *signal_ids* of *source* from the signals table, in id order."""
    import json
    out: list[_StoredSignal] = []
    for sid in sorted(signal_ids):
        row = conn.execute(
            "SELECT kind, payload FROM signals WHERE source=? AND external_id=?",
            (source, sid),
        ).fetchone()
        if row is None:
            continue
        raw = row["payload"]
        payload = json.loads(raw) if isinstance(raw, str) else (raw or {})
        out.append(_StoredSignal(sid, row["kind"], payload))
    return out


def _recover_pending(
    conn: sqlite3.Connection,
    source: str,
    identifier_map: dict,
    clock: Callable[[], datetime],
    own_identifiers: frozenset,
    _fault: Optional[Callable[[str], None]],
) -> tuple[int, tuple[int, int, int]]:
    """Backfill missing tracking rows, then resume every pending signal.

    Runs under the source lease before new fetching, so work interrupted by a
    crash (between ingest and tracking, or mid identity stage) is picked up by
    the next run instead of being silently skipped.  Idempotent.
    Returns (rows_backfilled, (resolved, unresolved, failed)).
    """
    from olo.signals import format_utc

    from olo.message_state import apply_signals as _apply_mailbox_state

    conn.execute("BEGIN IMMEDIATE")
    try:
        # The signals a crash left untracked also never had their mailbox
        # state recorded: apply it in the same transaction (idempotent).
        untracked = conn.execute(
            "SELECT s.kind, s.payload FROM signals s LEFT JOIN signal_resolution sr"
            " ON sr.signal_id = s.external_id AND sr.source = s.source"
            " WHERE s.source = ? AND sr.signal_id IS NULL ORDER BY s.id", (source,)).fetchall()
        _apply_mailbox_state(conn, source, [
            _StoredSignal(external_id="", kind=k, payload=json.loads(pl) if isinstance(pl, str) else pl)
            for k, pl in untracked], format_utc(clock()))
        backfilled = backfill_signal_resolution(conn, source, format_utc(clock()))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    if _fault:
        _fault("after_backfill")

    pending_ids = [r["signal_id"] for r in get_pending_identity_signals(conn, source)]
    if not pending_ids:
        return backfilled, (0, 0, 0)
    signals = _load_stored_signals(conn, source, pending_ids)
    return backfilled, _run_identity_stage(
        conn, signals, source, identifier_map, clock, own_identifiers,
    )


def _final_status(coverage: Optional[dict]) -> str:
    """The status of a run whose last batch said ``has_more=False``.

    An adapter that stopped with streams still to visit (a Calendar cycle the
    batch budget cut short) leaves them in its committed cursor for the next
    run; this run did not cover everything, so it is ``partial``.
    """
    return "partial" if coverage and not coverage.get("complete", True) else "succeeded"


# ── Default owner ─────────────────────────────────────────────────────────────

def _default_owner() -> str:
    from olo.store import _make_owner
    return _make_owner()


# ── Identity resolution stage (S2) ───────────────────────────────────────────

class _IndexWatch:
    """The rolodex index the identity stage resolves against, kept honest against other
    writers (A1): read when the stage starts, and read again — inside the write transaction
    that records an attribution — whenever another connection has committed since
    (``PRAGMA data_version``), so an identifier disputed, revoked or reassigned after the index
    was read never attributes a signal.  The caller's map is updated in place."""

    def __init__(self, conn: sqlite3.Connection, identifier_map: dict) -> None:
        self.conn, self.map = conn, identifier_map
        self.refresh()

    def _version(self) -> int:
        return self.conn.execute("PRAGMA data_version").fetchone()[0]

    def refresh(self) -> None:
        from olo.adapters.contacts import load_contact_index
        self.version = self._version()        # before the read: a later commit is seen
        fresh, _ = load_contact_index(self.conn)
        self.map.clear()
        self.map.update(fresh)

    def holds(self, sig, participants: dict, own_identifiers) -> bool:
        """Inside the write transaction: the rolodex as it stands still attributes *sig* to
        exactly these *participants* (only participants read from identifiers are checked)."""
        if not participants or self._version() == self.version:
            return True
        self.refresh()
        now = _from_identifiers(sig, self.map, own_identifiers)
        return now is None or now == participants


@dataclass(frozen=True)
class _Outcome:
    """One signal's identity (decision A): its participants (contact id → role, olo.participants),
    or why it has none — ``ambiguous`` with its reason, or a failure's reason alone."""
    participants: dict = field(default_factory=dict)
    ambiguous: bool = False
    reason: Optional[str] = None


def _from_identifiers(sig, identifier_map: dict, own_identifiers) -> Optional[dict]:
    """The participants the index alone attributes *sig* to; None when its identity is not read
    from identifiers (a calendar deletion stub inherits its event's)."""
    from olo.adapters.contacts import IDENTITY_NONE, IDENTITY_RESOLVED, resolve_signal_identity
    from olo.participants import PARTICIPANT_KINDS
    now = resolve_signal_identity(sig.kind, sig.payload, identifier_map,
                                  own_identifiers=own_identifiers)
    if sig.kind in PARTICIPANT_KINDS:
        return None if now.status == IDENTITY_NONE else dict(now.participants)
    return {now.contact_id: "counterparty"} if now.status == IDENTITY_RESOLVED else {}


def _observe(conn, name: str, id_type: str, id_value: str, source: str, clock,
             identifier_map: dict) -> str:
    """The contact an identifier belongs to, created when none exists (olo.adapters.contacts
    .observed_contact; a contested identifier raises IdentityResolutionError)."""
    from olo.adapters.contacts import observed_contact
    contact_id = observed_contact(name, id_type, id_value, conn, source, clock)
    if contact_id:
        identifier_map[(id_type, id_value)] = contact_id   # current for the next signals
    return contact_id


def _identify_single(conn, sig, source, identifier_map, clock, own_identifiers) -> _Outcome:
    """A call or an invoice: its one customer, by the single-customer lookup."""
    from olo.adapters.contacts import IDENTITY_NEW, IDENTITY_RESOLVED, resolve_signal_identity
    identity = resolve_signal_identity(sig.kind, sig.payload, identifier_map,
                                       own_identifiers=own_identifiers)
    if identity.status == IDENTITY_RESOLVED:
        return _Outcome({identity.contact_id: "counterparty"})
    if identity.status != IDENTITY_NEW or identity.counterparty is None:
        return _Outcome()
    id_type, id_value, name = identity.counterparty
    cid = _observe(conn, name, id_type, id_value, source, clock, identifier_map)
    return _Outcome({cid: "counterparty"} if cid else {})


def _identify_participants(conn, sig, source, identifier_map, clock,
                           own_identifiers) -> _Outcome:
    """An email or a calendar event: every outside address resolved on its own (decision A).
    Several is not ambiguous; a contested address is, and then the whole signal is presented
    without counterparty-scoped context and no contact is created around it."""
    from olo.adapters.contacts import IDENTITY_NONE, resolve_signal_identity
    from olo.calendar_commitments import CALENDAR_EVENT_KINDS, inherited_contact, is_deletion_stub
    from olo.participants import contested, strongest
    identity = resolve_signal_identity(sig.kind, sig.payload, identifier_map,
                                       own_identifiers=own_identifiers)
    if (identity.status == IDENTITY_NONE and sig.kind in CALENDAR_EVENT_KINDS
            and is_deletion_stub(sig.payload)):
        # A deleted event's stub names nobody because Google omits its attendees; it
        # belongs to the event's record (olo.calendar_commitments: the provider-record rule).
        cid, why = inherited_contact(conn, source, sig.payload)
        if why:
            return _Outcome(ambiguous=True, reason=why)
        return _Outcome({cid: "counterparty"} if cid else {})
    disputed = contested(conn, [a.email for a in identity.unknown])
    if disputed:
        return _Outcome(ambiguous=True, reason=(
            f"{len(disputed)} contested address(es), claimed by more than one contact or in "
            f"recorded dispute: {', '.join(disputed)}")[:500])
    roles = dict(identity.participants)
    for a in identity.unknown:
        cid = _observe(conn, a.name, "email", a.email, source, clock, identifier_map)
        if cid:
            strongest(roles, cid, a.role)
    return _Outcome(roles)


def _identify(conn, sig, source, identifier_map, clock, own_identifiers) -> _Outcome:
    from olo.adapters.contacts import IdentityResolutionError
    from olo.participants import PARTICIPANT_KINDS
    how = _identify_participants if sig.kind in PARTICIPANT_KINDS else _identify_single
    try:
        return how(conn, sig, source, identifier_map, clock, own_identifiers)
    except IdentityResolutionError as exc:
        # A disputed identifier, or one claimed by several contacts: ambiguous.  Manual
        # resolution remains DenyAll; never auto-merged.
        return _Outcome(ambiguous=True, reason=str(exc)[:500])
    except Exception as exc:  # health: allow BLE001 -- recorded as the signal's failure
        return _Outcome(reason=str(exc) or type(exc).__name__)


def _status_of(outcome: _Outcome) -> str:
    if outcome.ambiguous:
        return "ambiguous"
    return "resolved" if outcome.participants else "unresolved"


def _settle_pending(conn, signal_id: str, source: str, kind: str, outcome: _Outcome,
                    now_str: str) -> int:
    status = _status_of(outcome)
    if status == "resolved":
        sole = next(iter(outcome.participants)) if len(outcome.participants) == 1 else None
        return record_identity_resolved(conn, signal_id, source, sole, now_str)
    if status == "unresolved":
        return record_identity_unresolved(
            conn, signal_id, source, reason=f"no CRM match or counterparty for {kind}",
            now_str=now_str)
    return conn.execute(
        "UPDATE signal_resolution SET identity_status='ambiguous', identity_reason=?,"
        " processed_at=?, updated_at=? WHERE signal_id=? AND source=?"
        " AND identity_status='pending'",
        ((outcome.reason or "")[:500], now_str, now_str, signal_id, source)).rowcount


def _restate_legacy(conn, signal_id: str, source: str, kind: str, outcome: _Outcome,
                    now_str: str) -> int:
    """A row settled under the one-counterparty rule, restated in place: its reason is kept
    when its status is."""
    status = _status_of(outcome)
    reason = {"ambiguous": (outcome.reason or "")[:500],
              "unresolved": f"no CRM match or counterparty for {kind}"}.get(status)
    return conn.execute(
        "UPDATE signal_resolution SET identity_reason = CASE WHEN identity_status=?"
        " THEN identity_reason ELSE ? END, identity_status=?, updated_at=?"
        " WHERE signal_id=? AND source=? AND participants_rule IS NULL"
        " AND identity_status IN ('resolved','unresolved','ambiguous')",
        (status, reason, status, now_str, signal_id, source)).rowcount


def _record_outcome(conn, signal_id: str, source: str, kind: str, outcome: _Outcome,
                    now_str: str, *, legacy: bool = False) -> bool:
    """Write a settled identity and its participant set (inside the caller's transaction): a
    pending row is settled; with *legacy*, a row settled before decision A is restated.  False
    when the row was not in that state."""
    from olo.participants import record_participants
    write = _restate_legacy if legacy else _settle_pending
    changed = write(conn, signal_id, source, kind, outcome, now_str)
    if changed:
        record_participants(conn, source, signal_id, outcome.participants)
    return bool(changed)


def _run_identity_stage(
    conn: sqlite3.Connection,
    signals: list,
    source: str,
    identifier_map: dict,
    clock: Callable[[], datetime],
    own_identifiers: frozenset = frozenset(),
) -> tuple[int, int, int]:
    """Attempt identity resolution for signals with identity_status='pending'.

    Decision A (olo.participants): every outside address of an email or a calendar event —
    never the business's own identifiers (``own_identifiers`` plus the From address of sent
    mail) nor an automated sender — is resolved on its own to a rolodex contact, created when
    none exists (S3); the signal's participants are all of them.  Several participants is not
    ambiguous: only an address claimed by more than one contact, or in recorded dispute, is
    (the whole signal is then 'ambiguous'; manual resolution remains DenyAll).  A call or an
    invoice keeps its single-customer lookup.

    Each signal's outcome is recorded in signal_resolution and signal_participants in its own
    transaction; errors are caught per signal, recorded, and never re-raised.

    Returns (resolved_count, unresolved_count, failed_count); an ambiguous signal counts as
    failed.
    """
    from olo.signals import format_utc
    resolved = unresolved = failed = 0
    now_str = format_utc(clock())
    watch = _IndexWatch(conn, identifier_map)

    # Process per-signal (no outer transaction) so observed_contact can
    # open its own BEGIN IMMEDIATE without nesting conflicts.
    for sig in signals:
        row = conn.execute(
            "SELECT identity_status FROM signal_resolution"
            " WHERE signal_id=? AND source=?",
            (sig.external_id, source),
        ).fetchone()
        if row is None or row["identity_status"] != "pending":
            continue
        outcome = _identify(conn, sig, source, identifier_map, clock, own_identifiers)
        try:
            conn.execute("BEGIN IMMEDIATE")
            if outcome.reason and not outcome.ambiguous:
                record_identity_failed(conn, sig.external_id, source, outcome.reason, now_str)
                failed += 1
            elif not watch.holds(sig, outcome.participants, own_identifiers):
                # Another writer changed the rolodex: left pending, resolved by the next run.
                conn.execute("ROLLBACK")
                continue
            elif _record_outcome(conn, sig.external_id, source, sig.kind, outcome, now_str):
                if outcome.ambiguous:
                    failed += 1
                elif outcome.participants:
                    resolved += 1
                else:
                    unresolved += 1
            conn.execute("COMMIT")
        except Exception:  # health: allow BLE001 -- the row stays pending; next run resumes it
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            failed += 1

    return resolved, unresolved, failed


def _operator_decided(conn: sqlite3.Connection, source: str, signal_id: str) -> str:
    """The contact an operator's applied identity decision settled this signal on, or ''."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table'"
                        " AND name='operator_decisions'").fetchone():
        return ""
    row = conn.execute(
        "SELECT target FROM operator_decisions WHERE subject_kind='signal_identity'"
        " AND subject=? AND decision='assign' AND result LIKE 'applied%'"
        " ORDER BY id DESC LIMIT 1", (f"{source}/{signal_id}",)).fetchone()
    return row[0] if row else ""


def _settle_legacy_participants(
    conn: sqlite3.Connection, source: str, identifier_map: dict,
    clock: Callable[[], datetime], own_identifiers: frozenset,
) -> int:
    """Decision A migration: restate, in place, each identity settled under the earlier
    one-counterparty rule (``participants_rule`` NULL) as its participant set.

    The identity is resolved again exactly as the stage resolves a new signal; a signal an
    operator settled keeps the decided contact among its participants.  A row is never reset
    to pending (that would withdraw its projected memory and its place in the commitment
    stage); a failure leaves it as it was, for the next run.  Idempotent: a restated row is
    never read again.  Returns how many rows were restated."""
    from olo.participants import participants_with_decision
    from olo.signals import format_utc
    rows = conn.execute(
        "SELECT sr.signal_id, sr.identity_status, s.kind, s.payload FROM signal_resolution sr"
        " JOIN signals s ON s.external_id = sr.signal_id AND s.source = sr.source"
        " WHERE sr.source=? AND sr.participants_rule IS NULL"
        "   AND sr.identity_status IN ('resolved','unresolved','ambiguous') ORDER BY s.id",
        (source,)).fetchall()
    if not rows:
        return 0
    watch = _IndexWatch(conn, identifier_map)
    restated = 0
    for signal_id, status, kind, raw in rows:
        sig = _StoredSignal(signal_id, kind, json.loads(raw) if isinstance(raw, str) else raw)
        decided = _operator_decided(conn, source, signal_id) if status == "resolved" else ""
        outcome = None if decided else _identify(conn, sig, source, identifier_map, clock,
                                                 own_identifiers)
        if outcome is not None and outcome.reason and not outcome.ambiguous:
            continue
        now = format_utc(clock())
        conn.execute("BEGIN IMMEDIATE")
        try:
            if decided:
                watch.refresh()
                outcome = _Outcome(participants_with_decision(
                    conn, kind, sig.payload, identifier_map, own_identifiers, decided,
                    source=source, now=now))
            elif not watch.holds(sig, outcome.participants, own_identifiers):
                conn.execute("ROLLBACK")
                continue
            restated += _record_outcome(conn, signal_id, source, kind, outcome, now,
                                        legacy=True)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    return restated


# ── Recoverable identity (S3) ─────────────────────────────────────────────────

def retry_identity_resolution(
    conn: sqlite3.Connection,
    source: str,
    *,
    statuses: tuple[str, ...] = ("pending", "unresolved", "failed"),
    identifier_map: Optional[dict] = None,
    clock: Callable[[], datetime] = utc_now,
    own_identifiers: Optional[frozenset] = None,
) -> dict:
    """Reprocess signals in retryable identity states for *source*.

    Safe to call after new contacts have been added to the Rolodex (e.g. after
    a CRM sync) so previously-unresolved signals can be re-linked.

    Idempotent: calling twice with no Rolodex changes gives the same outcome.
    Never bypasses identity conflicts or authorization checks.
    Already-resolved signals (identity_status='resolved') are never reset.

    Args:
        conn:            Open SQLite connection with ledger tables present.
        source:          Signal source name (matches signals.source).
        statuses:        Identity statuses eligible for retry.
        identifier_map:  Pre-loaded contact index; reloaded from DB when None.
        clock:           Clock callable for timestamps.

    Returns:
        ``{"retried": N, "resolved": N, "unresolved": N, "failed": N}``
    """
    import json
    from olo.signals import format_utc

    # Load fresh contact index (picks up any contacts added since last run)
    # A failed read raises (audit V10): never an empty index or own-address set.
    if identifier_map is None:
        from olo.adapters.contacts import load_contact_index
        identifier_map, _ = load_contact_index(conn)
    if own_identifiers is None:
        from olo.adapters.contacts import load_own_identifiers
        own_identifiers = load_own_identifiers(conn)

    # Auxiliary records are never customer-identity work (olo.store).
    from olo.store import settle_auxiliary_identities
    conn.execute("BEGIN IMMEDIATE")
    settle_auxiliary_identities(conn, source, format_utc(clock()))
    conn.execute("COMMIT")

    # Find signals in retryable states
    placeholders = ",".join("?" * len(statuses))
    rows = conn.execute(
        f"SELECT sr.signal_id, s.kind, s.payload"
        f" FROM signal_resolution sr"
        f" JOIN signals s"
        f"   ON s.external_id = sr.signal_id AND s.source = sr.source"
        f" WHERE sr.source = ? AND sr.identity_status IN ({placeholders})"
        f" ORDER BY sr.signal_id",
        (source, *statuses),
    ).fetchall()

    if not rows:
        return {"retried": 0, "resolved": 0, "unresolved": 0, "failed": 0}

    # Reset eligible rows to 'pending' so the identity stage processes them
    now_str = format_utc(clock())
    conn.execute("BEGIN IMMEDIATE")
    for row in rows:
        conn.execute(
            "UPDATE signal_resolution"
            " SET identity_status='pending', identity_reason=NULL, updated_at=?"
            " WHERE signal_id=? AND source=? AND identity_status != 'resolved'",
            (now_str, row["signal_id"], source),
        )
    conn.execute("COMMIT")

    proxies = [
        _StoredSignal(
            r["signal_id"], r["kind"],
            json.loads(r["payload"]) if isinstance(r["payload"], str) else (r["payload"] or {}),
        )
        for r in rows
    ]

    r, u, f = _run_identity_stage(
        conn, proxies, source, identifier_map, clock, own_identifiers,
    )
    return {"retried": len(rows), "resolved": r, "unresolved": u, "failed": f}


# ── run_source ────────────────────────────────────────────────────────────────

def run_source(
    adapter: MonitorAdapter,
    *,
    limit: int = 100,
    max_batches: int = 50,
    lease_ttl: int = DEFAULT_LEASE_TTL,
    clock: Callable[[], datetime] = utc_now,
    owner: Optional[str] = None,
    db_path: Optional[Path] = None,
    _fault: Optional[Callable[[str], None]] = None,
    commitment: Optional[CommitmentStageConfig] = None,
    projection: Optional[ProjectionConfig] = None,
    own_identifiers: frozenset = frozenset(),
) -> RunResult:
    """Ingest signals from *adapter* into the Olo store.

    Before fetching, recovery (S5) backfills tracking rows lost to an
    interrupted ingest and resumes every signal still pending identity.

    Then runs in stages per batch:
      1. Ingest (ingest_batch) — append-only evidence layer.
      2. Ensure resolution rows (ensure_signal_resolution) — idempotent tracking.
      3. Identity stage (_run_identity_stage) — fail-closed Rolodex lookup and
         contact creation for a single genuine counterparty.

    After ingestion (S5 part 2), both opt-in and under the same lease:
      5. Commitment stage (``commitment``) — Calendar provider records into the
         ledger, with the outcome persisted in signal_resolution (olo.commitments).
      6. Projection stage (``projection``) — verified signals and ledger
         state to Hindsight through the hindsight_projection outbox
         (olo.projection), both banks under the business's projection lease as
         well (olo.hindsight.lease): when another source's run is projecting,
         this one reports ``busy`` and projects nothing.
    With neither config, behaviour is unchanged and nothing is written to
    the ledger or Hindsight.

    Returns a RunResult.  A failure after the lease is taken (a fetch, a write, the
    identity index that cannot be read) is recorded as a failed run, with its stage
    health, and then re-raised, so a scheduled job fails visibly; only a busy lease
    returns quietly (``skipped_busy``).  An error escaping the identity stage, or the
    commitment or projection stage, is recorded as that stage's failure and the run
    reports itself degraded; the signals involved stay pending for the next run.
    """
    source = adapter.source
    effective_owner = owner or _default_owner()

    # 1. Migrate (idempotent)
    conn = connect(db_path)
    migrate(conn)
    # S3: also create the contact identity tables (idempotent, same session).
    # run_source is the entry point for real signal processing; contacts tables
    # must exist before the identity stage creates counterparty contacts.
    from olo.adapters.contacts import (
        load_contact_index,
        load_own_identifiers,
        migrate_contacts,
        own_identifiers_of,
    )
    migrate_contacts(conn)
    from olo.memory.schema import migrate as migrate_memory
    migrate_memory(conn)
    identifier_map: dict = {}

    # 2. Acquire lease
    try:
        run_id = acquire_run(source, effective_owner, conn, clock=clock, ttl=lease_ttl)
    except SourceBusy as exc:
        conn.close()
        return RunResult(
            run_id=None,
            status="skipped_busy",
            batches=0, fetched=0, inserted=0, duplicates=0, conflicts=0,
            final_cursor=None,
            error=str(exc),
        )

    batches = fetched = inserted = duplicates = conflicts = 0
    id_resolved = id_unresolved = id_failed = 0
    backfilled = resumed = 0

    ds: dict = {"stage": None, "commitment": {}, "projection": {}, "errors": {}}
    coverage: Optional[dict] = None      # last batch's FetchBatch.coverage

    def _downstream() -> tuple[dict, dict]:
        from olo.store import renew_lease
        if commitment is not None:
            from olo.commitments import run_commitment_stage
            ds["stage"] = "commitment"
            ds["commitment"] = run_commitment_stage(
                conn, source, commitment, clock,
                renew=lambda: renew_lease(source, run_id, conn, clock=clock, ttl=lease_ttl),
            )
        if projection is not None:
            # Both banks under the business's one projection lease (Fable F1): a run that
            # finds another source projecting reports busy and projects nothing.
            from olo.projection import run_business_projection
            ds["stage"] = "projection"
            renew_lease(source, run_id, conn, clock=clock, ttl=lease_ttl)
            ds["projection"] = run_business_projection(
                conn, source, projection, clock, owner=f"{effective_owner}:{source}",
                _fault=_fault)
        ds["stage"] = None
        return ds["commitment"], ds["projection"]

    def _health(run_status: str, error: Optional[str]):
        """Persist stage health (olo.health); never changes the run's outcome."""
        from olo.health import RunHealth, record_run
        from olo.signals import format_utc as _format_utc
        try:
            return record_run(
                conn, source, _format_utc(clock()), run_status=run_status, error=error,
                fetched=fetched, inserted=inserted,
                identity=(id_resolved, id_unresolved, id_failed),
                commitment_enabled=commitment is not None, commitment=ds["commitment"],
                projection_enabled=projection is not None, projection=ds["projection"],
                stage_errors=ds["errors"], coverage=coverage)
        except Exception as exc:
            print(f"olo: could not record pipeline health: {type(exc).__name__}: {exc}",
                  file=sys.stderr)
            return RunHealth(degraded=(f"health not recorded: {type(exc).__name__}",))

    try:
        # 2a. The Rolodex as it stands, and the business's own addresses (never
        # counterparties; extended per batch from newly ingested sent mail).  A read
        # that fails fails the run (audit V10): an empty index would turn every known
        # customer into a new contact and hide every identifier conflict.
        identifier_map, _contact_info = load_contact_index(conn)
        own_identifiers = own_identifiers | load_own_identifiers(conn)

        # 2b. Recovery (S5): recreate tracking rows lost to an interrupted
        # ingest and resume every signal still pending from earlier runs.
        backfilled, (r, u, f) = _recover_pending(
            conn, source, identifier_map, clock, own_identifiers, _fault,
        )
        resumed = r + u + f
        id_resolved, id_unresolved, id_failed = r, u, f
        # Identities settled under the one-counterparty rule, restated as participant sets
        # (decision A; idempotent: nothing is read twice).
        _settle_legacy_participants(conn, source, identifier_map, clock, own_identifiers)

        # 3. Main loop
        for _ in range(max_batches):
            # 3.1 Renew lease before each fetch
            from olo.store import renew_lease
            renew_lease(source, run_id, conn, clock=clock, ttl=lease_ttl)

            # 3.2 Get committed cursor
            cursor = get_checkpoint(source, conn)

            # 3.3 Fetch.  A failed fetch (outage, rate limit, revoked
            # credentials) must not block signals already ingested: the
            # downstream stages run before the run is recorded as failed.
            try:
                batch: FetchBatch = adapter.fetch(cursor, limit=limit)
            except Exception:
                try:
                    _downstream()
                except Exception as stage_exc:
                    ds["errors"][ds["stage"] or "downstream"] = f"{type(stage_exc).__name__}: {stage_exc}"
                raise
            if _fault:
                _fault("after_fetch")

            # 3.4 Contract checks (before any write)
            if batch.has_more and batch.next_cursor == cursor:
                raise CursorStalled(
                    f"adapter returned has_more=True but cursor did not advance "
                    f"(cursor={cursor!r})"
                )
            if not batch.signals and batch.has_more:
                raise CursorStalled(
                    "adapter returned empty batch with has_more=True"
                )
            if len(batch.signals) > limit:
                raise AdapterContractError(
                    f"adapter returned {len(batch.signals)} signals, limit={limit}"
                )
            for sig in batch.signals:
                if sig.source != source:
                    raise AdapterContractError(
                        f"signal source {sig.source!r} != adapter source {source!r}"
                    )

            # 3.5 Atomic ingest commit
            b_ins, b_dup, b_con = ingest_batch(
                source, run_id, batch.signals, batch.next_cursor, cursor,
                conn, clock, _fault=_fault,
                pending_audit_events=getattr(batch, "pending_audit_events", ()),
            )
            batches += 1
            coverage = batch.coverage
            fetched += len(batch.signals)
            inserted += b_ins
            duplicates += b_dup
            conflicts += b_con
            if _fault:
                _fault("after_ingest")   # ingest committed; tracking rows not yet

            # 3.5c S2/S3: Signal resolution tracking — idempotent, never raises.
            # Stage 1 (ensure rows) and Stage 2 (identity+contact creation) run per batch.
            if batch.signals:
                try:
                    from olo.signals import format_utc
                    now_str = format_utc(clock())
                    conn.execute("BEGIN IMMEDIATE")
                    ensure_signal_resolution(conn, batch.signals, source, now_str)
                    from olo.store import settle_auxiliary_identities
                    settle_auxiliary_identities(conn, source, now_str)
                    from olo.message_state import apply_signals as _apply_mailbox_state
                    _apply_mailbox_state(conn, source, batch.signals, now_str)
                    conn.execute("COMMIT")
                except Exception:
                    try:
                        conn.execute("ROLLBACK")
                    except Exception:
                        pass
                    # Non-fatal here: the next run's recovery backfills the rows.

                if _fault:
                    _fault("before_identity")

                for s in batch.signals:
                    try:
                        own_identifiers = own_identifiers | own_identifiers_of(
                            s.kind, s.payload)
                    except Exception:  # health: allow BLE001 -- one malformed payload
                        pass
                try:
                    r, u, f = _run_identity_stage(
                        conn, batch.signals, source, identifier_map, clock,
                        own_identifiers,
                    )
                    id_resolved   += r
                    id_unresolved += u
                    id_failed     += f
                except Exception as exc:  # health: allow BLE001 -- recorded, run degraded
                    # Per-signal errors are recorded by the stage; one escaping it leaves
                    # the batch's signals pending (the next run's recovery resumes them)
                    # and is reported, never passed over as success.
                    ds["errors"]["identity"] = f"{type(exc).__name__}: {exc}"

                if _fault:
                    _fault("after_resolution")

            # 3.6 Done?
            if not batch.has_more:
                c_counts, p_counts = _downstream()
                final_cursor = get_checkpoint(source, conn)
                done = _final_status(coverage)
                updated = finish_run(source, run_id, done, conn, clock=clock)
                actual_status = done if updated else "failed"
                actual_error = None if updated else "run was abandoned by a successor before finish_run"
                health = _health(actual_status, actual_error)
                conn.close()
                return RunResult(
                    run_id=run_id,
                    status=actual_status,
                    batches=batches,
                    fetched=fetched,
                    inserted=inserted,
                    duplicates=duplicates,
                    conflicts=conflicts,
                    final_cursor=final_cursor,
                    error=actual_error,
                    identity_resolved=id_resolved,
                    identity_unresolved=id_unresolved,
                    identity_failed=id_failed,
                    resolution_backfilled=backfilled,
                    identity_resumed=resumed,
                    commitment=c_counts,
                    projection=p_counts,
                    degraded=health.degraded,
                    attention_total=health.attention_total,
                    attention_new=health.attention_new,
                )

        # 4. Loop exhausted with has_more still True → partial
        c_counts, p_counts = _downstream()
        final_cursor = get_checkpoint(source, conn)
        updated = finish_run(source, run_id, "partial", conn, clock=clock)
        actual_status = "partial" if updated else "failed"
        actual_error = None if updated else "run was abandoned by a successor before finish_run"
        health = _health(actual_status, actual_error)
        conn.close()
        return RunResult(
            run_id=run_id,
            status=actual_status,
            batches=batches,
            fetched=fetched,
            inserted=inserted,
            duplicates=duplicates,
            conflicts=conflicts,
            final_cursor=final_cursor,
            error=actual_error,
            identity_resolved=id_resolved,
            identity_unresolved=id_unresolved,
            identity_failed=id_failed,
            resolution_backfilled=backfilled,
            identity_resumed=resumed,
            commitment=c_counts,
            projection=p_counts,
            degraded=health.degraded,
            attention_total=health.attention_total,
            attention_new=health.attention_new,
        )

    except Exception as exc:
        # 5. Any exception after acquire_run → failed
        error_str = f"{type(exc).__name__}: {exc}"
        if ds["stage"] is not None:
            ds["errors"][ds["stage"]] = error_str
        try:
            finish_run(source, run_id, "failed", conn, clock=clock, error=error_str)
        except Exception:
            pass
        _health("failed", error_str)
        try:
            conn.close()
        except Exception:
            pass
        raise


# ── main ─────────────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    """Entry point for cron shim: ``python -m olo.runner --source synthetic ...``

    Exit codes:
        0  succeeded | partial | skipped_busy
        1  failed / any exception
    """
    parser = argparse.ArgumentParser(prog="olo.runner")
    parser.add_argument("--source", required=True, help="Adapter name")
    parser.add_argument(
        "--option", metavar="key=value", action="append", default=[],
        help="Adapter option (may be repeated)",
    )
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--max-batches", type=int, default=50)
    parser.add_argument("--verbose", action="store_true")
    # S5 stages: disabled unless explicitly enabled for one named business
    # (see olo.activation for every refusal condition).
    s5 = parser.add_argument_group("S5 stages (off by default)")
    s5.add_argument("--enable-commitments", action="store_true")
    s5.add_argument("--enable-projection", action="store_true")
    s5.add_argument("--business-id")
    s5.add_argument("--bank-id")
    s5.add_argument("--projection-max-docs", type=int)
    s5.add_argument("--projection-max-prose-docs", type=int)
    s5.add_argument("--projection-budget-usd", type=float)
    s5.add_argument("--own-email", action="append", default=[])
    s5.add_argument("--hindsight-registry")
    s5.add_argument("--business-bank-id")
    s5.add_argument("--enforced-config")
    args = parser.parse_args(argv)

    # Parse options
    options: dict[str, str] = {}
    for item in args.option:
        if "=" not in item:
            print(f"olo: bad --option {item!r} (expected key=value)", file=sys.stderr)
            return 1
        k, _, v = item.partition("=")
        options[k] = v

    try:
        adapter = get_adapter(args.source, options)
    except AdapterConfigError as exc:
        print(f"olo: adapter config error: {exc}", file=sys.stderr)
        return 1

    from olo.activation import ActivationError, ActivationRequest, activate
    request = ActivationRequest(
        business_id=args.business_id,
        enable_commitments=args.enable_commitments,
        enable_projection=args.enable_projection,
        bank_id=args.bank_id,
        projection_max_docs=args.projection_max_docs,
        projection_max_prose_docs=args.projection_max_prose_docs,
        projection_budget_usd=args.projection_budget_usd,
        own_emails=tuple(args.own_email),
        hindsight_registry=args.hindsight_registry,
        business_bank_id=args.business_bank_id,
        enforced_config=args.enforced_config,
    )
    stages = None
    if request.enabled:
        from olo.signals import format_utc
        conn = connect(None)
        try:
            migrate(conn)
            stages = activate(request, conn, format_utc(utc_now()))
        except ActivationError as exc:
            print(f"olo: S5 activation refused: {exc}", file=sys.stderr)
            return 1
        finally:
            conn.close()

    try:
        result = run_source(
            adapter, limit=args.limit, max_batches=args.max_batches,
            commitment=stages.commitment if stages else None,
            projection=stages.projection if stages else None,
            own_identifiers=stages.own_identifiers if stages else frozenset(),
        )
    except Exception as exc:
        # run_source re-raises after recording; print and exit 1
        run_id_str = "unknown"
        print(
            f"olo: run {run_id_str} failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1

    if args.verbose:
        print(
            f"olo: {result.status} run={result.run_id} "
            f"batches={result.batches} inserted={result.inserted} "
            f"duplicates={result.duplicates} conflicts={result.conflicts} "
            f"cursor={result.final_cursor!r} "
            f"id_resolved={result.identity_resolved} "
            f"id_unresolved={result.identity_unresolved} "
            f"id_failed={result.identity_failed}",
            file=sys.stderr,
        )

    if result.status == "partial":
        print(
            f"olo: partial run {result.run_id}, "
            f"more data pending at cursor {result.final_cursor!r}",
            file=sys.stderr,
        )
    elif result.status == "skipped_busy":
        print(
            f"olo: skipped (source busy): {result.error}",
            file=sys.stderr,
        )
    elif result.status == "failed":
        print(
            f"olo: run {result.run_id} failed: {result.error}",
            file=sys.stderr,
        )
        return 1
    # The scheduler must not see success when the authoritative pipeline is
    # degraded, or when this run left new items no retry will settle.
    if result.degraded:
        print("olo: degraded: " + "; ".join(result.degraded)
              + " (see `hermes olo status`)", file=sys.stderr)
        return 1
    if result.attention_new:
        print(f"olo: {result.attention_new} new item(s) need an operator "
              f"({result.attention_total} in total; see `hermes olo status`)", file=sys.stderr)
        return 1
    if result.attention_total:
        print(f"olo: {result.attention_total} item(s) still need an operator "
              "(see `hermes olo status`)", file=sys.stderr)
    # succeeded → empty stdout and stderr (Hermes silent success)

    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
