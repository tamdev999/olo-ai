"""olo/commitments.py — the worker's commitment stage: records the provider says are true.

For every signal whose identity is verified, a Calendar event (calendar.event.changed /
.cancelled) takes the deterministic path in olo.calendar_commitments — no model call — keyed by
the event itself.  So does a Calendar revision that names no counterparty (identity
'unresolved'): it is recorded with none (the provider-record rule).
Nothing is inferred from prose into the ledger.

A message (email, call transcript) is settled without a model: ``skipped``, with no outcome,
so projection stops waiting for it.  The one structural case is a Gmail message ingested
twice, as metadata (email.sent / email.received) and as full content (email.content) — one
canonical signal (olo.canonical): once its own mailbox's content record of it is readable, the
metadata copy is ``superseded`` (projection retires it), or ``content_unavailable`` when the
message was deleted, or its content not found, before it was fetched; while that mailbox
provides content it waits (``awaiting_content``) until then.  Content judged per mailbox, never
business-wide; unreadable content is no upgrade (the metadata stays the basis).

The outcome is persisted in ``signal_resolution`` in the same transaction as the ledger write,
so a crash can never leave a ledger version without its status (and a replay is UNCHANGED by
the ledger's idempotency).

Outcomes (``commitment_outcome``) and their ``commitment_status``:

  applied             resolved    ledger CREATED / UPDATED / UNCHANGED
  superseded          skipped     metadata copy of a Gmail message whose full
                                  content (email.content) is authoritative
  content_unavailable skipped     metadata copy of a message deleted, or its
                                  content not found, before it was fetched
  (awaiting_content)  pending     metadata copy while its mailbox provides
                                  content and its content has not arrived yet
  (none)              skipped     a message: nothing is read from prose
  no_change           resolved    calendar revision leaves the meeting date as is
  ledger_invalid      skipped     the ledger refused the revision (permanent; see
                                  olo.health)
  stale_revision      skipped     an occurrence revision not newer than the start
                                  of the business's uninterrupted acceptance of
                                  its series, across holders (a late
                                  revision of a record is recorded as history:
                                  applied / no_change)
  (recurring_series)  skipped     before A2: a calendar series master; such
                                  rows are re-queued once (now a commitment)

Only signals with ``identity_status='resolved'`` are processed, and Calendar revisions with
``'unresolved'`` (no counterparty): the counterparty is the canonical Rolodex contact or none,
never a guess.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from olo.calendar_commitments import (
    CALENDAR_EVENT_KINDS,
    process_calendar_signal,
    requeue_misjudged_occurrences,
)
from olo.ledger import migrate as migrate_ledger
from olo.signal_content import PROSE_KINDS
from olo.signals import format_utc

__all__ = [
    "CommitmentStageConfig",
    "run_commitment_stage",
]

OUTCOME_SUPERSEDED        = "superseded"
OUTCOME_AWAITING_CONTENT  = "awaiting_content"   # counted only; row stays pending
OUTCOME_CONTENT_UNAVAILABLE = "content_unavailable"  # deleted before content arrived

_METADATA_EMAIL_KINDS: frozenset[str] = frozenset({"email.sent", "email.received"})

#: The outcome a Calendar revision was left with, before X0.5, when its verified customer
#: differed from its event's recorded one (stored data; nothing writes it now).
_HELD_FOR_OPERATOR = "ledger_unresolved"
#: The outcome a new Calendar event naming no counterparty was skipped with, at X0.5's
#: first commit (stored data; nothing writes it now).
_NOT_RECORDED = "no_counterparty"


@dataclass(frozen=True)
class CommitmentStageConfig:
    """Enables the commitment stage in run_source."""


def reopen_calendar_signals(conn: sqlite3.Connection, source: str, now: str) -> int:
    """Queue calendar events ingested before they had a commitment path.

    Until post-audit batch 3 calendar signals were tracked as 'skipped' and
    never processed; those rows (no outcome recorded) become pending once.
    Until A2 a recurring series master was skipped as 'recurring_series';
    it is a commitment now, so those rows become pending once too.  Until
    X0.5 a revision whose verified customer differed from its event's
    recorded one was held for an operator (_HELD_FOR_OPERATOR); the
    provider-record rule applies it now, so those rows become pending once.
    A new event naming no counterparty, once skipped (_NOT_RECORDED), is
    recorded now, so those rows become pending once too.
    """
    marks = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    conn.execute("BEGIN IMMEDIATE")
    n = conn.execute(
        "UPDATE signal_resolution SET commitment_status='pending', updated_at=?"
        " WHERE source=? AND ((commitment_status='skipped'"
        "   AND (commitment_outcome IS NULL OR commitment_outcome IN ('recurring_series', ?)))"
        "   OR (commitment_status='unresolved' AND commitment_outcome=?))"
        f"   AND signal_id IN (SELECT external_id FROM signals WHERE source=? AND kind IN ({marks}))",
        (now, source, _NOT_RECORDED, _HELD_FOR_OPERATOR, source,
         *sorted(CALENDAR_EVENT_KINDS))).rowcount
    conn.execute("COMMIT")
    return n


def _candidates(conn: sqlite3.Connection, source: str) -> list[sqlite3.Row]:
    kinds = sorted(PROSE_KINDS | CALENDAR_EVENT_KINDS)
    marks = ",".join("?" * len(kinds))
    cal = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    return conn.execute(
        "SELECT sr.signal_id, sr.contact_id, sr.commitment_attempts,"
        "       s.kind, s.payload"
        " FROM signal_resolution sr"
        " JOIN signals s ON s.external_id = sr.signal_id AND s.source = sr.source"
        " WHERE sr.source = ?"
        f"   AND s.kind IN ({marks})"
        f"   AND (sr.identity_status = 'resolved' OR (sr.identity_status = 'unresolved'"
        f"        AND s.kind IN ({cal})))"
        "   AND sr.commitment_status IN ('pending', 'failed')"
        " ORDER BY s.occurred_at, s.id",
        (source, *kinds, *sorted(CALENDAR_EVENT_KINDS)),
    ).fetchall()


def _record(
    conn: sqlite3.Connection,
    source: str,
    signal_id: str,
    status: str,
    outcome: Optional[str],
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
) -> dict[str, int]:
    """Process every eligible signal of *source*; return counts by outcome.

    Idempotent and resumable: a signal is only processed while pending (or failed, an
    outcome of the extraction this stage no longer runs); the ledger write and its status
    commit together.  ``renew`` keeps the
    source lease alive between signals.
    """
    migrate_ledger(conn)
    counts: dict[str, int] = {}
    reopen_calendar_signals(conn, source, format_utc(clock()))
    requeue_misjudged_occurrences(conn, source, format_utc(clock()))

    for row in _candidates(conn, source):
        if renew is not None:
            renew()
        sid, kind = row["signal_id"], row["kind"]
        raw = row["payload"]
        payload = json.loads(raw) if isinstance(raw, str) else (raw or {})
        now = format_utc(clock())

        if kind in CALENDAR_EVENT_KINDS:
            label = process_calendar_signal(conn, source, sid, row["contact_id"] or "", kind,
                                            payload, now, _record)
            counts[label] = counts.get(label, 0) + 1
            continue

        label = _settle_message(conn, source, sid, kind, now)
        if label is not None:
            counts[label] = counts.get(label, 0) + 1

    return counts


def _settle_message(conn: sqlite3.Connection, source: str, sid: str, kind: str,
                    now: str) -> Optional[str]:
    """Settle a message (module docstring); the outcome counted, or None.  A Gmail message is
    one canonical signal (olo.canonical): its metadata record is superseded once its own
    mailbox's content record of it is readable — never another mailbox's, and never unreadable
    content — and waits for it only while that mailbox provides content and nothing records
    that it can no longer arrive."""
    from olo.canonical import (CONTENT, CONTENT_KIND, METADATA_KINDS, provides_content, readable,
                               records, representation, unavailable)

    def settle(outcome: Optional[str], reason: str) -> None:
        conn.execute("BEGIN IMMEDIATE")
        _record(conn, source, sid, "skipped", outcome, reason, now)
        conn.execute("COMMIT")
    if kind not in METADATA_KINDS:
        settle(None, "no commitment is read from a message")
        return None
    if (representation(conn, source, sid) or ("",))[0] == CONTENT:
        settle(OUTCOME_SUPERSEDED, "full content (email.content) is the authoritative"
               " representation")
        return OUTCOME_SUPERSEDED
    found = records(conn, source, sid)
    if CONTENT in found:
        if readable(conn, source, found[CONTENT]):
            return OUTCOME_AWAITING_CONTENT    # readable: superseded once its switch is recorded
        # Content stored but unreadable: not an upgrade; the metadata stays the basis (health
        # names it).
        settle(None, f"full content ({CONTENT_KIND}) stored but unreadable")
        return None
    if not provides_content(conn, source):
        settle(None, "no commitment is read from a message")
        return None
    if unavailable(conn, source, sid):
        settle(OUTCOME_CONTENT_UNAVAILABLE, "the message's full content can no longer arrive:"
               f" {unavailable(conn, source, sid)}")
        return OUTCOME_CONTENT_UNAVAILABLE
    return OUTCOME_AWAITING_CONTENT
