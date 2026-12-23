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
    from olo.activation import Activation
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
        stored = [_StoredSignal(external_id="", kind=k,
                                payload=json.loads(pl) if isinstance(pl, str) else pl)
                  for k, pl in untracked]
        _apply_mailbox_state(conn, source, stored, format_utc(clock()))
        from olo.canonical import apply_evidence
        apply_evidence(conn, source, stored, format_utc(clock()))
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
    """The rolodex index the single-customer lookup resolves against, kept honest against other
    writers (A1): read when the stage starts, and read again — inside the write transaction
    that records an attribution — whenever another connection has committed since
    (``PRAGMA data_version``), so an identifier disputed, revoked or reassigned after the index
    was read never attributes a signal.  The caller's map is updated in place.  (An email or a
    calendar event is settled from the rolodex tables inside its own write transaction:
    olo.participants.settle.)"""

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
        exactly these *participants*."""
        if not participants or self._version() == self.version:
            return True
        self.refresh()
        return _from_identifiers(sig, self.map, own_identifiers) == participants


@dataclass(frozen=True)
class _Outcome:
    """One signal's identity (decision A): its participants (contact id → role, olo.participants),
    or why it has none — ``ambiguous`` with its reason, or a failure's reason alone."""
    participants: dict = field(default_factory=dict)
    ambiguous: bool = False
    reason: Optional[str] = None


def _from_identifiers(sig, identifier_map: dict, own_identifiers) -> dict:
    """The customer the index alone attributes a call or an invoice to."""
    from olo.adapters.contacts import IDENTITY_RESOLVED, resolve_signal_identity
    now = resolve_signal_identity(sig.kind, sig.payload, identifier_map,
                                  own_identifiers=own_identifiers)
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
    from olo.adapters.contacts import (
        IDENTITY_NEW,
        IDENTITY_RESOLVED,
        IdentityResolutionError,
        resolve_signal_identity,
    )
    try:
        identity = resolve_signal_identity(sig.kind, sig.payload, identifier_map,
                                           own_identifiers=own_identifiers)
        if identity.status == IDENTITY_RESOLVED:
            return _Outcome({identity.contact_id: "counterparty"})
        if identity.status != IDENTITY_NEW or identity.counterparty is None:
            return _Outcome()
        id_type, id_value, name = identity.counterparty
        cid = _observe(conn, name, id_type, id_value, source, clock, identifier_map)
        return _Outcome({cid: "counterparty"} if cid else {})
    except IdentityResolutionError as exc:
        # A disputed identifier, or one claimed by several contacts: ambiguous.  Manual
        # resolution remains DenyAll; never auto-merged.
        return _Outcome(ambiguous=True, reason=str(exc)[:500])
    except Exception as exc:  # health: allow BLE001 -- recorded as the signal's failure
        return _Outcome(reason=str(exc) or type(exc).__name__)


def _participant_outcome(conn, sig, source: str, now: str, own_identifiers, status: str,
                         legacy_contact: str = "", create: bool = True
                         ) -> tuple[_Outcome, dict, bool]:
    """Inside the caller's write transaction: an email's or a calendar event's identity, settled
    from its addresses (olo.participants.settle), the contacts created for it, and whether its
    recorded dispositions changed.  A contested
    address makes the whole signal ambiguous.  *legacy_contact*: the contact the
    one-counterparty rule settled it on, kept among its participants."""
    from olo.calendar_commitments import CALENDAR_EVENT_KINDS, inherited_contact, is_deletion_stub
    from olo.participants import attributed_by_history, settle
    if sig.kind in CALENDAR_EVENT_KINDS and is_deletion_stub(sig.payload):
        # A deleted event's stub names nobody because Google omits its attendees; it
        # belongs to the event's record (olo.calendar_commitments: the provider-record rule).
        cid, why = inherited_contact(conn, source, sig.payload)
        if why:
            return _Outcome(ambiguous=True, reason=why), {}, True
        return _Outcome({cid: "counterparty"} if cid else {}), {}, True
    (occurred,) = conn.execute("SELECT occurred_at FROM signals WHERE source=? AND external_id=?",
                               (source, sig.external_id)).fetchone()
    settled = settle(conn, source=source, signal_id=sig.external_id, kind=sig.kind,
                     payload=sig.payload, occurred_at=occurred, own_identifiers=own_identifiers,
                     now=now, status=status,
                     attributed=attributed_by_history(conn, legacy_contact, sig.kind,
                                                      sig.payload, occurred), create=create)
    if settled.contested:
        return _Outcome(ambiguous=True, reason=(
            f"{len(settled.contested)} contested address(es), claimed by more than one contact "
            f"or in recorded dispute: {', '.join(settled.contested)}")[:500]), {}, \
            settled.changed
    found = dict(settled.participants)
    if legacy_contact and legacy_contact not in found:
        found[legacy_contact] = "counterparty"
    return _Outcome(found), settled.created, settled.changed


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


def _restate(conn, signal_id: str, source: str, kind: str, outcome: _Outcome, now_str: str,
             *, legacy: bool) -> int:
    """A settled row restated in place — one settled under the one-counterparty rule
    (*legacy*), or one settled again (olo.participants: re-settlement); its reason is kept when
    its status is, and an ambiguous one always states its contested addresses."""
    status = _status_of(outcome)
    reason = {"ambiguous": (outcome.reason or "")[:500],
              "unresolved": f"no CRM match or counterparty for {kind}"}.get(status)
    rule = "IS NULL" if legacy else "= 1"
    return conn.execute(
        "UPDATE signal_resolution SET identity_reason = CASE WHEN identity_status=? AND ?"
        " <> 'ambiguous' THEN identity_reason ELSE ? END, identity_status=?, updated_at=?"
        f" WHERE signal_id=? AND source=? AND participants_rule {rule}"
        " AND identity_status IN ('resolved','unresolved','ambiguous')",
        (status, status, reason, status, now_str, signal_id, source)).rowcount


def _record_outcome(conn, signal_id: str, source: str, kind: str, outcome: _Outcome,
                    now_str: str, *, restate: Optional[str] = None) -> bool:
    """Write a settled identity and its participant set (inside the caller's transaction): a
    pending row is settled; with *restate* ('legacy' or 'again') a settled row is restated.
    False when the row was not in that state."""
    from olo.participants import record_participants
    if restate is None:
        changed = _settle_pending(conn, signal_id, source, kind, outcome, now_str)
    else:
        changed = _restate(conn, signal_id, source, kind, outcome, now_str,
                           legacy=restate == "legacy")
    if changed:
        record_participants(conn, source, signal_id, outcome.participants)
    return bool(changed)


def _rollback(conn) -> None:
    if conn.in_transaction:
        conn.execute("ROLLBACK")


def _message_outcomes(conn, source: str, records: list, now: str,
                      own_identifiers) -> tuple[dict, dict, bool]:
    """Inside the caller's write transaction: each record of one canonical message settled
    together (olo.participants.settle_message) — signal id → its _Outcome — the contacts
    created, and whether any record's recorded dispositions changed."""
    from olo.participants import settle_message
    settled = settle_message(conn, source=source, records=records,
                             own_identifiers=own_identifiers, now=now)
    changed = any(settled.changed.values())
    if settled.ambiguous:
        why = (f"{len(settled.contested)} contested address(es), claimed by more than one "
               f"contact or in recorded dispute: {', '.join(settled.contested)}")[:500]
        return {sid: _Outcome(ambiguous=True, reason=why) for sid, *_ in records}, {}, changed
    return ({sid: _Outcome(settled.participants[sid]) for sid, *_ in records},
            settled.created, changed)


def _unsettled_records(conn, sig, source: str) -> list:
    """The records of *sig*'s message still unsettled (pending or ambiguous), *sig* first,
    when none of them is settled (olo.canonical, R8/R10: they settle together); else *sig*
    alone."""
    from olo.participants import message_records
    records = message_records(conn, source, sig.external_id)
    if any(r[4] in ("resolved", "unresolved") for r in records):
        return [r for r in records if r[0] == sig.external_id]
    return [r for r in records if r[4] in ("pending", "ambiguous")]


def _settle_participant_signal(conn, sig, source: str, identifier_map: dict, now: str,
                               own_identifiers) -> str:
    """Settle one pending email or calendar event in one write transaction — its new contacts,
    dispositions, participant set and status together, or nothing (decision A; F3) — with the
    other record of its message when neither is settled yet (olo.canonical, R8: settled
    together; R10: a contested address on either leaves both ambiguous, nothing created).
    Returns its status; '' when it was not pending, 'pending' when it is left for the next run.
    A failure to settle is recorded as the signal's failure; one to record the outcome raises,
    and the row stays pending (the stage resumes it next run)."""
    from olo.adapters.contacts import IdentityResolutionError
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT identity_status FROM signal_resolution WHERE signal_id=?"
                           " AND source=?", (sig.external_id, source)).fetchone()
        if row is None or row[0] != "pending":
            _rollback(conn)
            return ""
        records = _unsettled_records(conn, sig, source)
        try:
            if len(records) > 1:
                outcomes, created, _ = _message_outcomes(conn, source, records, now,
                                                         own_identifiers)
            else:
                outcome, created, _ = _participant_outcome(conn, sig, source, now,
                                                           own_identifiers, "pending")
                outcomes = {sig.external_id: outcome}
        except IdentityResolutionError:
            raise
        except Exception as exc:  # health: allow BLE001 -- recorded as the signal's failure
            _rollback(conn)
            conn.execute("BEGIN IMMEDIATE")
            record_identity_failed(conn, sig.external_id, source,
                                   str(exc) or type(exc).__name__, now)
            conn.execute("COMMIT")
            return "failed"
        statuses = {r[0]: r[4] for r in records} or {sig.external_id: "pending"}
        for sid, outcome in outcomes.items():
            kind = next((r[1] for r in records if r[0] == sid), sig.kind)
            _record_outcome(conn, sid, source, kind, outcome, now,
                            restate=None if statuses.get(sid) == "pending" else "again")
        conn.execute("COMMIT")
    except IdentityResolutionError:
        _rollback(conn)
        return "pending"
    identifier_map.update({("email", e): c for e, c in created.items() if c})
    return _status_of(outcomes[sig.external_id])


def _settle_single_signal(conn, sig, source: str, identifier_map: dict, clock, now: str,
                          own_identifiers, watch: _IndexWatch) -> str:
    """Settle one pending call or invoice by the single-customer lookup."""
    row = conn.execute("SELECT identity_status FROM signal_resolution WHERE signal_id=?"
                       " AND source=?", (sig.external_id, source)).fetchone()
    if row is None or row["identity_status"] != "pending":
        return ""
    outcome = _identify_single(conn, sig, source, identifier_map, clock, own_identifiers)
    conn.execute("BEGIN IMMEDIATE")
    if outcome.reason and not outcome.ambiguous:
        record_identity_failed(conn, sig.external_id, source, outcome.reason, now)
        conn.execute("COMMIT")
        return "failed"
    if not watch.holds(sig, outcome.participants, own_identifiers):
        # Another writer changed the rolodex: left pending, resolved by the next run.
        conn.execute("ROLLBACK")
        return "pending"
    written = _record_outcome(conn, sig.external_id, source, sig.kind, outcome, now)
    conn.execute("COMMIT")
    return _status_of(outcome) if written else ""


def _run_identity_stage(
    conn: sqlite3.Connection,
    signals: list,
    source: str,
    identifier_map: dict,
    clock: Callable[[], datetime],
    own_identifiers: frozenset = frozenset(),
) -> tuple[int, int, int]:
    """Attempt identity resolution for signals with identity_status='pending'.

    Decision A (olo.participants): every address of an email or a calendar event is given a
    recorded disposition — the business's own, a participant (an active identifier of a
    contact, or a contact created on sound evidence), contested, or unknown — and the signal's
    participants are its participant addresses' contacts.  Several participants is not
    ambiguous: only a contested address (claimed by more than one contact, or in recorded
    dispute) is, and then the whole signal is 'ambiguous' and no contact is created.  Each is
    settled in one write transaction.  A call or an invoice keeps its single-customer lookup.

    Errors are caught per signal, recorded, and never re-raised.

    Returns (resolved_count, unresolved_count, failed_count); an ambiguous signal counts as
    failed.
    """
    from olo.participants import PARTICIPANT_KINDS
    from olo.signals import format_utc
    counts = {"resolved": 0, "unresolved": 0, "failed": 0, "ambiguous": 0}
    now_str = format_utc(clock())
    watch = _IndexWatch(conn, identifier_map)
    for sig in signals:
        try:
            if sig.kind in PARTICIPANT_KINDS:
                status = _settle_participant_signal(conn, sig, source, identifier_map, now_str,
                                                    own_identifiers)
            else:
                status = _settle_single_signal(conn, sig, source, identifier_map, clock,
                                               now_str, own_identifiers, watch)
        except Exception:  # health: allow BLE001 -- the row stays pending; next run resumes it
            _rollback(conn)
            status = "failed"
        if status in counts:
            counts[status] += 1
    return counts["resolved"], counts["unresolved"], counts["failed"] + counts["ambiguous"]


def _provider_view(conn, source: str, signal_id: str) -> tuple:
    """What the provider recorder reads of a signal's identity: its participants, and whether
    it names several outside parties (olo.participants.provider_counterparty)."""
    from olo.participants import participants_of, provider_counterparty
    return (frozenset(participants_of(conn, source, signal_id)),
            provider_counterparty(conn, source, signal_id))


def _requeue_provider_record(conn, signal_id: str, source: str, kind: str, now: str) -> None:
    """A calendar signal whose participants re-settlement changed is decided again by the
    provider recorder (Fable, X2; olo.calendar_commitments: the existing re-queue path, the
    commitment stage's pending status), under the existing ordering and ownership rules."""
    from olo.calendar_commitments import CALENDAR_EVENT_KINDS
    if kind in CALENDAR_EVENT_KINDS:
        conn.execute(
            "UPDATE signal_resolution SET commitment_status='pending', updated_at=?,"
            " commitment_reason='re-queued: its participants changed on re-settlement'"
            " WHERE signal_id=? AND source=? AND commitment_status NOT IN ('pending','skipped')",
            (now, signal_id, source))


def _restate_rows(conn, source: str, rows: list, identifier_map: dict, clock,
                  own_identifiers, restate: str) -> tuple[int, int]:
    """Settle each of *rows* (signal id, status, contact, kind, payload) again, each in its own
    write transaction, restating it in place (never through pending).  A failure rolls that row
    back and leaves it as it was, for the next run (D1).  Returns (restated, failed)."""
    from olo.signals import format_utc
    restated = failed = 0
    for signal_id, status, contact, kind, raw in rows:
        sig = _StoredSignal(signal_id, kind, json.loads(raw) if isinstance(raw, str) else raw)
        now = format_utc(clock())
        try:
            conn.execute("BEGIN IMMEDIATE")
            legacy = contact if restate == "legacy" and status == "resolved" else ""
            before = _provider_view(conn, source, signal_id)
            outcome, created, changed = _participant_outcome(
                conn, sig, source, now, own_identifiers, status, legacy_contact=legacy or "")
            if restate == "again" and not changed:
                _rollback(conn)             # nothing moved: nothing written
                continue
            restated += _record_outcome(conn, signal_id, source, kind, outcome, now,
                                        restate=restate)
            if _provider_view(conn, source, signal_id) != before:
                _requeue_provider_record(conn, signal_id, source, kind, now)
            conn.execute("COMMIT")
            identifier_map.update({("email", e): c for e, c in created.items() if c})
        except Exception:  # health: allow BLE001 -- left as it was; the next run retries it
            _rollback(conn)
            failed += 1
    return restated, failed


def _settle_legacy_participants(
    conn: sqlite3.Connection, source: str, identifier_map: dict,
    clock: Callable[[], datetime], own_identifiers: frozenset,
) -> tuple[int, int]:
    """Decision A migration: restate, in place, each identity settled under the earlier
    one-counterparty rule (``participants_rule`` NULL) with its recorded dispositions.

    Settled exactly as a new signal is, with two guards so the migration manufactures no
    association and withdraws none: the contact the earlier rule settled a signal on (an
    operator's decision included) keeps it, with an address on it attributed to that contact
    only as the ownership history establishes (olo.participants.attributed_by_history), else
    as its counterparty with no address; and a settled signal is never made ambiguous.  A
    calendar signal whose participants change is decided again by the provider recorder.  A row is never reset to pending (that would withdraw its projected memory and its
    place in the commitment stage); a failure leaves it as it was, for the next run.
    Idempotent: a restated row is never read again.  Returns (restated, failed)."""
    from olo.participants import PARTICIPANT_KINDS
    marks = ",".join("?" * len(PARTICIPANT_KINDS))
    rows = conn.execute(
        "SELECT sr.signal_id, sr.identity_status, sr.contact_id, s.kind, s.payload"
        " FROM signal_resolution sr"
        " JOIN signals s ON s.external_id = sr.signal_id AND s.source = sr.source"
        " WHERE sr.source=? AND sr.participants_rule IS NULL"
        f"   AND sr.identity_status IN ('resolved','unresolved','ambiguous') AND s.kind IN ({marks})"
        " ORDER BY s.id", (source, *sorted(PARTICIPANT_KINDS))).fetchall()
    return _restate_rows(conn, source, [tuple(r) for r in rows], identifier_map, clock,
                         own_identifiers, "legacy")


def _resettle_signals(
    conn: sqlite3.Connection, source: str, identifier_map: dict,
    clock: Callable[[], datetime], own_identifiers: frozenset,
) -> tuple[int, int]:
    """Re-settlement (specification §6, Participants; Fable, X2): every settled signal carrying
    an unknown or contested address whose settlement may have changed — the business's
    identifiers, a contact's identifiers or a dispute changed — is settled again by the same
    rules.  Only its unknown and contested addresses can change, so its participants only grow;
    an ambiguous one is resolved once no address on it is contested, and a settled one is never
    made ambiguous.  A calendar signal whose participants change is re-queued for the provider
    recorder.  Idempotent; a failure leaves the row as it was, for the next run.  Returns
    (restated, failed)."""
    from olo.participants import affected_addresses
    emails = affected_addresses(conn, source, own_identifiers)
    if not emails:          # still: ambiguity orphaned beside a settled record
        return _restate_messages(conn, source, [], identifier_map, clock, own_identifiers)
    marks = ",".join("?" * len(emails))
    rows = conn.execute(
        "SELECT DISTINCT sr.signal_id, sr.identity_status, sr.contact_id, s.kind, s.payload, s.id"
        " FROM signal_resolution sr"
        " JOIN signals s ON s.external_id = sr.signal_id AND s.source = sr.source"
        " JOIN signal_addresses a ON a.source = sr.source AND a.signal_id = sr.signal_id"
        " WHERE sr.source=? AND sr.participants_rule = 1"
        "   AND sr.identity_status IN ('resolved','unresolved','ambiguous')"
        f"   AND a.disposition IN ('unknown','contested') AND a.email IN ({marks})"
        " ORDER BY s.id", (source, *emails)).fetchall()
    return _restate_messages(conn, source, [tuple(r)[:5] for r in rows], identifier_map,
                             clock, own_identifiers)


def _orphaned_ambiguity(conn: sqlite3.Connection, source: str) -> list:
    """Ambiguous records whose message is settled by its other record (olo.canonical, R10:
    a settled message is never ambiguous) — left so before canonical settlement."""
    from olo.canonical import canonical_id, identity_status
    rows = conn.execute(
        "SELECT sr.signal_id, sr.identity_status, sr.contact_id, s.kind, s.payload, s.id"
        " FROM signal_resolution sr JOIN signals s"
        "   ON s.external_id = sr.signal_id AND s.source = sr.source"
        " WHERE sr.source=? AND sr.identity_status='ambiguous' AND sr.participants_rule = 1"
        "   AND s.kind IN ('email.sent','email.received','email.content') ORDER BY s.id",
        (source,)).fetchall()
    return [tuple(r)[:5] for r in rows if identity_status(
        conn, source, canonical_id(r[3], r[0])) in ("resolved", "unresolved")]


def _restate_messages(conn, source: str, rows: list, identifier_map: dict, clock,
                      own_identifiers) -> tuple[int, int]:
    """Re-settle *rows* by canonical message: a record whose message has another record is
    settled with it in one write transaction (olo.participants.settle_message), whatever that
    record's own addresses — so a message decided or released on one record is settled on
    both, and none is left ambiguous beside a settled one; any other record as before.  A
    failure rolls the message back for the next run.  Returns (restated, failed)."""
    from olo.canonical import canonical_id
    from olo.participants import message_records
    from olo.signals import format_utc
    singles, seen, restated, failed = [], set(), 0, 0
    for row in [*rows, *_orphaned_ambiguity(conn, source)]:
        key = canonical_id(row[3], row[0])
        if key in seen:
            continue
        seen.add(key)
        records = message_records(conn, source, row[0])
        settled = [r for r in records if r[4] in ("resolved", "unresolved", "ambiguous")]
        if len(settled) < 2:
            singles.append(row)
            continue
        now = format_utc(clock())
        try:
            conn.execute("BEGIN IMMEDIATE")
            outcomes, created, changed = _message_outcomes(conn, source, settled, now,
                                                           own_identifiers)
            moved = [sid for sid, o in outcomes.items()
                     if _status_of(o) != next(r[4] for r in settled if r[0] == sid)
                     or o.participants != participants_recorded(conn, source, sid)]
            # A disposition alone may move (unknown → own, unknown → contested on a message
            # still ambiguous): committed with the message; nothing moved, nothing written.
            if not (moved or changed):
                _rollback(conn)
                continue
            for sid, outcome in outcomes.items():
                kind = next(r[1] for r in settled if r[0] == sid)
                restated += _record_outcome(conn, sid, source, kind, outcome, now,
                                            restate="again")
            conn.execute("COMMIT")
            identifier_map.update({("email", e): c for e, c in created.items() if c})
        except Exception:  # health: allow BLE001 -- left as it was; the next run retries it
            _rollback(conn)
            failed += 1
    r, f = _restate_rows(conn, source, singles, identifier_map, clock, own_identifiers, "again")
    return restated + r, failed + f


def participants_recorded(conn, source: str, signal_id: str) -> dict:
    """One record's own recorded participant set (contact → role)."""
    return {cid: role for cid, role in conn.execute(
        "SELECT contact_id, role FROM signal_participants WHERE source=? AND signal_id=?",
        (source, signal_id))}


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

def _retry_failed(conn, source: str, identifier_map: dict, clock, own_identifiers,
                  errors: dict) -> tuple[int, int, int]:
    """Try again every settlement that failed, or its signal would never be decided and never
    count as owed: ``(resolved, unresolved, failed)``.  One that fails again degrades the run."""
    try:
        done = retry_identity_resolution(
            conn, source, statuses=("failed",), identifier_map=identifier_map, clock=clock,
            own_identifiers=own_identifiers)
    except Exception as exc:  # health: allow BLE001 -- recorded, run degraded; retried next run
        errors["identity"] = f"{type(exc).__name__}: {exc}"
        return 0, 0, 0
    return done["resolved"], done["unresolved"], done["failed"]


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
        # A message whose content became readable is represented by it from now on, durably
        # (olo.canonical, R13), before the stages that read its representation.
        try:
            from olo.canonical import record_switches
            from olo.signals import format_utc as _fmt
            record_switches(conn, source, _fmt(clock()))
        except Exception as exc:  # health: allow BLE001 -- recorded, run degraded; retried next run
            ds["errors"]["canonical"] = f"{type(exc).__name__}: {exc}"
        # Settled signals whose unknown or contested addresses may now settle (decision A:
        # re-settlement), before the stages that read their participants.
        try:
            _, unsettled = _resettle_signals(conn, source, identifier_map, clock,
                                             own_identifiers)
            if unsettled:
                ds["errors"]["resettlement"] = f"{unsettled} signal(s) left for the next run"
        except Exception as exc:  # health: allow BLE001 -- recorded, run degraded; retried next run
            ds["errors"]["resettlement"] = f"{type(exc).__name__}: {exc}"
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

        retried = _retry_failed(conn, source, identifier_map, clock, own_identifiers, ds["errors"])

        # 2b. Recovery (S5): recreate tracking rows lost to an interrupted
        # ingest and resume every signal still pending from earlier runs.
        backfilled, (r, u, f) = _recover_pending(
            conn, source, identifier_map, clock, own_identifiers, _fault,
        )
        resumed = r + u + f
        id_resolved, id_unresolved, id_failed = (n + again for n, again in zip(
            (r, u, f), retried, strict=True))
        # Identities settled under the one-counterparty rule, restated as participant sets
        # (decision A; idempotent: nothing is read twice).
        _, unsettled = _settle_legacy_participants(conn, source, identifier_map, clock,
                                                   own_identifiers)
        if unsettled:
            ds["errors"]["participants"] = f"{unsettled} signal(s) left for the next run"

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
                    from olo.canonical import apply_evidence
                    apply_evidence(conn, source, batch.signals, now_str)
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

    # The work pass runs whatever became of the collection: what is already stored is owed still.
    collected = _collect(adapter, args, stages)
    worked = _work(adapter)
    return max(collected, worked)


def _collect(adapter: MonitorAdapter, args: argparse.Namespace, stages: Optional[Activation]) -> int:
    """This source's run, reported: the exit code it calls for."""
    try:
        result = run_source(
            adapter, limit=args.limit, max_batches=args.max_batches,
            commitment=stages.commitment if stages else None,
            projection=stages.projection if stages else None,
            own_identifiers=stages.own_identifiers if stages else frozenset(), clock=utc_now,
        )
    except Exception as exc:  # health: allow BLE001 -- run_source recorded it; said, exit 1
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


def _work(adapter: MonitorAdapter) -> int:
    """The scheduled work pass (olo.work), after the source's own lease is released: the exit code
    it calls for."""
    from olo.adapters.contacts import migrate_contacts
    from olo.memory.schema import migrate as migrate_memory
    from olo.work import configured, run_pass
    conn = connect(None)
    try:
        migrate(conn)
        migrate_contacts(conn)
        migrate_memory(conn)
        own = adapter.retriever()
        done = run_pass(conn, _default_owner(), configured(conn),
                        {adapter.source: own} if own else {}, clock=utc_now)
    except Exception as exc:  # health: allow BLE001 -- the scheduler must see it
        print(f"olo: work pass failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    if done.status == "busy":
        print("olo: work pass skipped (another is running)", file=sys.stderr)
        return 0
    for once in done.told:                  # stdout: the scheduler delivers it, and nothing failed
        print(f"olo: {once}")
    said = (*done.failures, *done.left)
    if said:
        print(f"olo: work pass {done.status}: " + "; ".join(said) + " (see `hermes olo status`)",
              file=sys.stderr)
    return 1 if done.failures else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
