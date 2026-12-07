"""olo/commitments.py — the worker's commitment stage (S5 part 2).

For every signal whose identity is verified:

    load_prepared_signal → extract_prepared → apply_event

and the outcome is persisted in ``signal_resolution`` in the same transaction
as the ledger write, so a crash can never leave a ledger version without its
status (and a replay is UNCHANGED by the ledger's idempotency).

Outcomes (``commitment_outcome``) and their ``commitment_status``:

  applied             resolved    ledger CREATED / UPDATED / UNCHANGED
  no_commitment       resolved    the model found nothing relevant
  no_input            skipped     the signal carries no text
  superseded          skipped     metadata copy of a Gmail message whose full
                                  content (email.content) is authoritative
  content_unavailable skipped     metadata copy of a message deleted before
                                  its full content was fetched
  (awaiting_content)  pending     metadata copy while full content is enabled
                                  but the content copy has not arrived yet
  no_change           resolved    calendar revision leaves the meeting date as is
  calendar_authoritative resolved a customer's meeting request in an invitation
                                  email whose UID names that customer's calendar
                                  event commitment: the event's own revisions
                                  record it (one move is one pending request)
  stale_revision      skipped     calendar revision older than the one applied, or
                                  an occurrence revision not newer than the
                                  business's acceptance of its series
  (recurring_series)  skipped     before A2: a calendar series master; such
                                  rows are re-queued once (now a commitment)
  rejected            unresolved  evidence failed verification (never written)
  ledger_unresolved   unresolved  no unique, evidenced commitment to update
  ledger_invalid      unresolved  event failed ledger validation
  model_error         failed      retried on later runs, up to max_attempts
  content_error       failed      stored content missing/corrupt; retried
  budget_exhausted    pending     no call made; the run stops extracting (calendar
                                  events, which need no model, are still applied)
  (extraction_disabled) pending   counted only: a no-model activation
                                  (--extract-max-calls 0) never extracts prose, so
                                  it waits for a model; not a degradation

Only signals with ``identity_status='resolved'`` are processed: the ledger
key is the canonical Rolodex contact, never a guess.  Ambiguous or unresolved
identities keep the commitment pending until the identity is resolved.

Calendar events (calendar.event.changed / .cancelled) take the deterministic
path in olo.calendar_commitments — no model call, no budget — keyed by the
event itself.  An invitation, update or cancellation email for that event
(its iCalendar UID names a commitment a calendar event identifies) is
evidence of the same change Google records on the event: a customer's
request extracted from it is not applied again, so one customer move is one
pending request, whichever of the two arrives first.  A business-authored
invitation still applies (linked by its UID).
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from olo.calendar_commitments import CALENDAR_EVENT_KINDS, process_calendar_signal
from olo.extractor import (
    Budget,
    ExtractionStatus,
    extract_prepared,
    migrate_extraction_cache,
)
from olo.ledger import (
    ApplyResult,
    LedgerEvent,
    OutcomeKind,
    add_alias,
    alias_target,
    apply_event,
    apply_to_commitment,
    calendar_identified,
    record_unresolved,
    settle_unresolved,
)
from olo.ledger import migrate as migrate_ledger
from olo.signal_content import EMAIL_KINDS, PROSE_KINDS, load_prepared_signal
from olo.signals import format_utc

__all__ = [
    "CommitmentStageConfig",
    "message_doc_id",
    "run_commitment_stage",
]

OUTCOME_APPLIED           = "applied"
OUTCOME_NO_COMMITMENT     = "no_commitment"
OUTCOME_NO_INPUT          = "no_input"
OUTCOME_SUPERSEDED        = "superseded"
OUTCOME_AWAITING_CONTENT  = "awaiting_content"   # counted only; row stays pending
OUTCOME_CONTENT_UNAVAILABLE = "content_unavailable"  # deleted before content arrived
OUTCOME_REJECTED          = "rejected"
OUTCOME_LEDGER_UNRESOLVED = "ledger_unresolved"
OUTCOME_LEDGER_INVALID    = "ledger_invalid"
OUTCOME_MODEL_ERROR       = "model_error"
OUTCOME_CONTENT_ERROR     = "content_error"
OUTCOME_EXTRACTION_DISABLED = "extraction_disabled"  # counted only; row stays pending
OUTCOME_CALENDAR_AUTHORITATIVE = "calendar_authoritative"

_METADATA_EMAIL_KINDS: frozenset[str] = frozenset({"email.sent", "email.received"})

#: ExtractionStatus → (commitment_status, outcome) for non-extracted results.
_STATUS_MAP: dict[ExtractionStatus, tuple[str, str]] = {
    ExtractionStatus.NO_COMMITMENT: ("resolved", OUTCOME_NO_COMMITMENT),
    ExtractionStatus.NO_INPUT:      ("skipped", OUTCOME_NO_INPUT),
    ExtractionStatus.REJECTED:      ("unresolved", OUTCOME_REJECTED),
    ExtractionStatus.MODEL_ERROR:   ("failed", OUTCOME_MODEL_ERROR),
    ExtractionStatus.CONTENT_ERROR: ("failed", OUTCOME_CONTENT_ERROR),
}

_LEDGER_MAP: dict[OutcomeKind, tuple[str, str]] = {
    OutcomeKind.CREATED:    ("resolved", OUTCOME_APPLIED),
    OutcomeKind.UPDATED:    ("resolved", OUTCOME_APPLIED),
    OutcomeKind.UNCHANGED:  ("resolved", OUTCOME_APPLIED),
    OutcomeKind.UNRESOLVED: ("unresolved", OUTCOME_LEDGER_UNRESOLVED),
    OutcomeKind.INVALID:    ("unresolved", OUTCOME_LEDGER_INVALID),
    OutcomeKind.CALENDAR_AUTHORITATIVE: ("resolved", OUTCOME_CALENDAR_AUTHORITATIVE),
}


@dataclass(frozen=True)
class CommitmentStageConfig:
    """Enables the commitment stage in run_source.

    ``model_fn`` is the extraction backend (e.g. make_deepseek_model_fn()).
    ``budget`` caps the run's model calls/tokens; ``max_attempts`` caps
    retries of failed extractions per signal.  ``extraction_enabled=False``
    is a no-model activation (Mode A): prose is never extracted and stays
    pending as ``extraction_disabled``, which unlike an exhausted positive
    budget is not a degradation; calendar events are applied as usual.
    """
    model_fn: Callable[[str], tuple]
    model_id: Optional[str] = None
    budget: Optional[Budget] = None
    max_attempts: int = 5
    extraction_enabled: bool = True


def message_doc_id(kind: str, payload: dict, source: str, signal_id: str) -> str:
    """Ledger source_doc_id: one id per real-world message.

    Both representations of a Gmail message (metadata and email.content)
    map to ``gmail:<message_id>``, so even a race between them cannot add a
    second ledger version for the same message (the ledger is idempotent per
    source document).
    """
    mid = payload.get("message_id")
    if kind in EMAIL_KINDS and isinstance(mid, str) and mid.strip():
        return f"gmail:{mid.strip()}"
    return f"{source}:{signal_id}"


def apply_invitation_aware(conn: sqlite3.Connection, event: LedgerEvent,
                           ical_uids: tuple[str, ...], now: str) -> ApplyResult:
    """Apply an email's ledger event, honouring calendar invitation UIDs.

    A calendar invitation (or its update or cancellation) carries the
    event's iCalendar UID — the authoritative link to that calendar event.
    When the UID already names one of this customer's commitments (the
    calendar event's, or an earlier invitation's), the event belongs to it
    and bypasses date matching.  UIDs naming several commitments stay
    unresolved.  Without a known UID the normal matcher decides, and a
    commitment the email creates or updates takes the UID as an alias so the
    calendar event arriving later finds it.  Similar dates alone never link.
    """
    targets = sorted({t for t in (alias_target(conn, f"ical:{u}") for u in ical_uids) if t})
    if len(targets) > 1:
        reason = (f"invitation UIDs {', '.join(ical_uids)} name {len(targets)} commitments; "
                  "an operator decides")
        record_unresolved(conn, event, targets, now, reason)
        return ApplyResult(OutcomeKind.UNRESOLVED, None, None, reason)
    if targets:
        applied = apply_to_commitment(conn, event, targets[0], recorded_at=now)
        if applied.outcome == OutcomeKind.INVALID:
            record_unresolved(conn, event, targets, now, f"invitation link refused: {applied.message}")
            return ApplyResult(OutcomeKind.UNRESOLVED, None, None, applied.message)
        return ApplyResult(applied.outcome, applied.commitment_id, applied.version,
                           f"linked by calendar invitation UID; {applied.message}")
    applied = apply_event(conn, event, recorded_at=now)
    # UNCHANGED too: an email applied before its UID was readable (replayed
    # invitation parts) takes the UID it always carried.
    if applied.commitment_id and applied.outcome in (OutcomeKind.CREATED, OutcomeKind.UPDATED,
                                                     OutcomeKind.UNCHANGED):
        for uid in ical_uids:
            link_uid(conn, uid, applied.commitment_id, event.source_doc_id, now)
    return applied


def link_uid(conn: sqlite3.Connection, uid: str, commitment_id: str, source_doc_id: str,
             now: str) -> bool:
    """Record ``ical:<uid>`` for *commitment_id*; True when the alias is new.

    A new alias re-queues the calendar revisions that were left unresolved
    for want of it (the same UID, commitment 'unresolved'): the calendar
    stage now finds the commitment through it.  Does not commit.
    """
    if alias_target(conn, f"ical:{uid}") is not None:
        return False
    if not add_alias(conn, f"ical:{uid}", commitment_id, "ical_uid", source_doc_id, now):
        return False
    marks = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    conn.execute(
        "UPDATE signal_resolution SET commitment_status='pending', updated_at=?,"
        " commitment_reason='re-queued: invitation UID ' || ? || ' now names a commitment'"
        " WHERE commitment_status='unresolved' AND signal_id IN ("
        f"   SELECT external_id FROM signals WHERE kind IN ({marks})"
        "    AND json_extract(payload, '$.ical_uid')=?)",
        (now, uid, *sorted(CALENDAR_EVENT_KINDS), uid))
    return True


#: Customer actions that are only requests: an invitation email repeating one
#: would be a second pending change beside the calendar event's own.
_CUSTOMER_REQUESTS: frozenset[str] = frozenset({"request_change", "cancel"})


def calendar_owner(conn: sqlite3.Connection, event: LedgerEvent,
                   ical_uids: tuple[str, ...]) -> Optional[str]:
    """The customer's meeting commitment, identified by a calendar event,
    that these invitation UIDs name — when *event* is that customer's
    request (the calendar event's revisions record it) — else None."""
    if (event.event_type, event.actor_role) != ("meeting", "customer")             or event.action not in _CUSTOMER_REQUESTS:
        return None
    targets = {t for t in (alias_target(conn, f"ical:{u}") for u in ical_uids) if t}
    if len(targets) != 1:
        return None
    (target,) = targets
    owner = conn.execute("SELECT contact_id FROM commitments WHERE id=?", (target,)).fetchone()
    if owner is None or owner[0] != event.contact_id or not calendar_identified(conn, target):
        return None
    return target


def _full_content_enabled(conn: sqlite3.Connection) -> bool:
    """True once the business ingests full Gmail content (email.content)."""
    return conn.execute(
        "SELECT 1 FROM signals WHERE kind='email.content' LIMIT 1"
    ).fetchone() is not None


def _has_content_copy(conn: sqlite3.Connection, message_id: object) -> bool:
    """True when this business stored the email.content form of the message."""
    if not isinstance(message_id, str) or not message_id.strip():
        return False
    return conn.execute(
        "SELECT 1 FROM signals WHERE kind='email.content'"
        " AND json_extract(payload, '$.message_id') = ? LIMIT 1",
        (message_id.strip(),),
    ).fetchone() is not None


def reopen_calendar_signals(conn: sqlite3.Connection, source: str, now: str) -> int:
    """Queue calendar events ingested before they had a commitment path.

    Until post-audit batch 3 calendar signals were tracked as 'skipped' and
    never processed; those rows (no outcome recorded) become pending once.
    Until A2 a recurring series master was skipped as 'recurring_series';
    it is a commitment now, so those rows become pending once too.
    """
    marks = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    conn.execute("BEGIN IMMEDIATE")
    n = conn.execute(
        "UPDATE signal_resolution SET commitment_status='pending', updated_at=?"
        " WHERE source=? AND commitment_status='skipped'"
        "   AND (commitment_outcome IS NULL OR commitment_outcome='recurring_series')"
        f"   AND signal_id IN (SELECT external_id FROM signals WHERE source=? AND kind IN ({marks}))",
        (now, source, source, *sorted(CALENDAR_EVENT_KINDS))).rowcount
    conn.execute("COMMIT")
    return n


def _candidates(conn: sqlite3.Connection, source: str, max_attempts: int) -> list[sqlite3.Row]:
    kinds = sorted(PROSE_KINDS | CALENDAR_EVENT_KINDS)
    marks = ",".join("?" * len(kinds))
    return conn.execute(
        "SELECT sr.signal_id, sr.contact_id, sr.commitment_attempts,"
        "       s.kind, s.payload"
        " FROM signal_resolution sr"
        " JOIN signals s ON s.external_id = sr.signal_id AND s.source = sr.source"
        " WHERE sr.source = ? AND sr.identity_status = 'resolved'"
        f"   AND s.kind IN ({marks})"
        "   AND (sr.commitment_status = 'pending'"
        "        OR (sr.commitment_status = 'failed' AND sr.commitment_attempts < ?))"
        " ORDER BY s.occurred_at, s.id",
        (source, *kinds, max_attempts),
    ).fetchall()


def _record(
    conn: sqlite3.Connection,
    source: str,
    signal_id: str,
    status: str,
    outcome: str,
    reason: str,
    now: str,
    *,
    commitment_id: Optional[str] = None,
    version: Optional[int] = None,
    attempted: bool = False,
) -> None:
    conn.execute(
        "UPDATE signal_resolution"
        " SET commitment_status=?, commitment_outcome=?, commitment_reason=?,"
        "     commitment_id=?, commitment_version=?,"
        "     commitment_attempts = commitment_attempts + ?,"
        "     processed_at=?, updated_at=?"
        " WHERE signal_id=? AND source=?",
        (status, outcome, (reason or "")[:500], commitment_id, version,
         1 if attempted else 0, now, now, signal_id, source),
    )


def run_commitment_stage(
    conn: sqlite3.Connection,
    source: str,
    cfg: CommitmentStageConfig,
    clock: Callable[[], datetime],
    *,
    renew: Optional[Callable[[], None]] = None,
    _fault: Optional[Callable[[str], None]] = None,
) -> dict[str, int]:
    """Process every eligible signal of *source*; return counts by outcome.

    Idempotent and resumable: a signal is only re-processed while pending or
    failed (below max_attempts); the extraction cache in olo.db makes a
    re-run after a crash free; the ledger write and its status commit
    together.  ``renew`` keeps the source lease alive between signals.
    """
    migrate_ledger(conn)
    migrate_extraction_cache(conn)
    content_enabled = _full_content_enabled(conn)
    counts: dict[str, int] = {}
    reopen_calendar_signals(conn, source, format_utc(clock()))
    extraction_stopped = False

    for row in _candidates(conn, source, cfg.max_attempts):
        if renew is not None:
            renew()
        sid, kind = row["signal_id"], row["kind"]
        raw = row["payload"]
        payload = json.loads(raw) if isinstance(raw, str) else (raw or {})
        now = format_utc(clock())

        if kind in CALENDAR_EVENT_KINDS:
            label = process_calendar_signal(conn, source, sid, row["contact_id"], kind,
                                            payload, now, _record)
            counts[label] = counts.get(label, 0) + 1
            continue

        if kind in _METADATA_EMAIL_KINDS and content_enabled:
            # Full content is the authoritative representation of a Gmail
            # message.  Its metadata copy is superseded once the content copy
            # exists; until then it waits (never extracted twice, never lost).
            if not _has_content_copy(conn, payload.get("message_id")):
                from olo.message_state import DELETED, state_of
                if state_of(conn, source, payload.get("message_id") or "") == DELETED:
                    # Deleted before its full content was fetched: it can no
                    # longer arrive, so stop waiting (the metadata stays).
                    conn.execute("BEGIN IMMEDIATE")
                    _record(conn, source, sid, "skipped", OUTCOME_CONTENT_UNAVAILABLE,
                            "message deleted from the mailbox before its full content "
                            "was fetched", now)
                    conn.execute("COMMIT")
                    counts[OUTCOME_CONTENT_UNAVAILABLE] = counts.get(OUTCOME_CONTENT_UNAVAILABLE, 0) + 1
                    continue
                counts[OUTCOME_AWAITING_CONTENT] = counts.get(OUTCOME_AWAITING_CONTENT, 0) + 1
                continue
            conn.execute("BEGIN IMMEDIATE")
            _record(conn, source, sid, "skipped", OUTCOME_SUPERSEDED,
                    "full content (email.content) is the authoritative representation", now)
            conn.execute("COMMIT")
            counts[OUTCOME_SUPERSEDED] = counts.get(OUTCOME_SUPERSEDED, 0) + 1
            continue

        if not cfg.extraction_enabled:
            counts[OUTCOME_EXTRACTION_DISABLED] = counts.get(OUTCOME_EXTRACTION_DISABLED, 0) + 1
            continue                   # no model configured: prose waits for one
        if extraction_stopped:
            continue                   # prose waits for the next run's budget
        prepared = load_prepared_signal(conn, source, sid)
        outcome = extract_prepared(
            prepared, source, budget=cfg.budget, cache_conn=conn,
            model_fn=cfg.model_fn, model_id=cfg.model_id,
        )
        if outcome.status == ExtractionStatus.BUDGET_EXHAUSTED:
            counts["budget_exhausted"] = counts.get("budget_exhausted", 0) + 1
            # Left pending, no attempt charged.  Only extraction stops:
            # calendar events need no model and are still applied.
            extraction_stopped = True
            continue
        if _fault:
            _fault("after_extraction")

        conn.execute("BEGIN IMMEDIATE")
        try:
            if outcome.status == ExtractionStatus.EXTRACTED and outcome.result is not None:
                res = outcome.result
                event = LedgerEvent(
                    event_type=res.event_type,
                    contact_id=row["contact_id"],
                    business_key=res.business_key or "",
                    source_doc_id=message_doc_id(kind, payload, source, sid),
                    source_kind=kind,
                    occurred_at=prepared.occurred_at or "",
                    actor_role=res.actor_role,
                    action=res.action,
                    proposed_date=res.proposed_date,
                    confirmed_date=res.confirmed_date,
                    prior_confirmed_date=res.prior_confirmed_date,
                    thread_id=res.thread_id or "",
                    notes=f"sig:{sid}",
                )
                owner = calendar_owner(conn, event, prepared.ical_uids)
                if owner is not None:
                    label = OUTCOME_CALENDAR_AUTHORITATIVE
                    settle_unresolved(conn, event.source_doc_id, owner, now, label)
                    _record(conn, source, sid, "resolved", label,
                            f"{event.actor_role} {event.action} in an invitation email for a "
                            "calendar event: the event's own revisions record it", now,
                            commitment_id=owner, attempted=True)
                else:
                    applied = apply_invitation_aware(conn, event, prepared.ical_uids, now)
                    status, label = _LEDGER_MAP[applied.outcome]
                    if (label in (OUTCOME_APPLIED, OUTCOME_CALENDAR_AUTHORITATIVE)
                            and applied.commitment_id):
                        settle_unresolved(conn, event.source_doc_id, applied.commitment_id, now,
                                          label)
                    # The years the send date gave, beside what the ledger did with them.
                    years = "".join(f"; {note}" for note in res.resolved_years)
                    _record(conn, source, sid, status, label,
                            f"{applied.outcome.value}: {applied.message}{years}", now,
                            commitment_id=applied.commitment_id, version=applied.version,
                            attempted=True)
            else:
                status, label = _STATUS_MAP[outcome.status]
                _record(conn, source, sid, status, label, outcome.reason, now,
                        attempted=True)
            if _fault:
                _fault("before_commitment_commit")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        counts[label] = counts.get(label, 0) + 1

    return counts
