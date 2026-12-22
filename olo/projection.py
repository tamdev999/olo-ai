# health: allow FILE_LINES -- X1 fencing fix (Neon re-audit R1/R2): every bookkeeping write holds the projection lease in its transaction and LeaseLost is re-raised ahead of each broad handler; minimal fail-closed branches at the existing stage chokepoint, and splitting the module into a package is outside the correction's mandate
"""olo/projection.py — project verified Olo state into Hindsight (S5 part 2).

olo.db is authoritative; Hindsight is a derived, rebuildable projection.
This stage computes the documents Hindsight should hold and drives them
through the existing ``hindsight_projection`` outbox:

* Signal documents (``sig:<source>:<external_id>``, the canonical signal handle: two sources may
  share an external id, Fable F8) — built here (``_signal_item``) from content read through
  ``olo.signal_content.load_content``.  The entity link is the *verified* canonical contact from
  ``signal_resolution`` (never a guess), and its name comes from the canonical contacts; the
  provider-record link (id + version) is added to the metadata.  A signal with several
  participants is projected once per participant, as their own copy, and an event names no
  attendee but the organiser, the business and that participant (olo.participants).  A signal is
  projected once its identity is settled and, with the commitment stage enabled, once its
  commitment outcome is settled.  A Gmail message is one canonical signal: one representation
  is projected (olo.canonical).  Email prose is retained as its author's own text only (quoted replies and
  forwarded history omitted, ``text_scope=authored``); the full original stays immutable in
  olo.db.
* Provider-record documents (``ledger:<record_id>:v<version>``) — one per
  state version of a provider record (olo.ledger), in the provider's terms:
  the event's state and slot as of that version, what the revision changed,
  who organises it, and its supporting documents.  The record's current
  version (``get_current_state``) is marked ``CURRENT`` and tagged
  ``ledger:current``; every other version is marked ``SUPERSEDED`` (naming
  the current state) and tagged ``ledger:superseded``, so a new version
  re-renders the one it supersedes.  A provider record holds no request and
  no confirmation: a withdrawn acceptance is the event at its current slot
  awaiting the business's response.
* Counterparty isolation (provider records, olo.ledger.reassign; Fable F2/F5).
  Every provider-record document belongs to one counterparty: it names, tags
  and carries that counterparty only.  A version belongs to the counterparty
  recorded on it, never to the one whose span it sorts into; a version
  recorded with no counterparty is no one's memory.  A late revision (older
  than one already applied) is its counterparty's history, marked ``LATE``,
  never current.  A counterparty's documents describe its own versions only.
  A change of counterparty is the incoming counterparty's ``ledger:<id>:v<n>``
  and the previous counterparty's ``ledger:<id>:v<n>:ended``: the record, the
  provider time and that the association ended — no successor, no supporting
  document from the incoming side, no later state.

Change detection: the outbox's ``content_sha256`` column holds a fingerprint of the whole item,
so a changed identity or commitment link re-projects the document under the same document_id
(verified live on Hindsight 1.2.1 for structured documents: content, tags and metadata are
replaced and the old fact removed — see docs/olo/m3/S5_PART3_EVIDENCE.md).

Bounded work (S5 part 3): every submission is an operation in ``hindsight_operations`` driven to
completed / failed / cancelled / lost; in-flight documents are never resubmitted; stale
operations are cancelled; a document stops being retried after ``max_attempts_per_doc``.
Submissions stop when the per-run or per-window document caps (persisted in olo.db) or the
``usage_guard`` budget are reached. Spend is the server-reported LLM usage of each hour of the
window, recorded in olo.db at its largest value (``hindsight_usage_hours``): Hindsight ages
trace rows out after a day, so a cumulative total minus a stored baseline lost spend; the
guard's stop cancels this bank's in-flight operations. These are client-side controls, not a
server-enforced monetary cap: work already accepted by Hindsight runs until it completes or is
cancelled. Without readable usage statistics nothing is submitted. Each submission holds one
retain strategy: Hindsight 1.2.1 rejects an operation_id whose items resolve to several
strategies (HTTP 400).

Bank preparation (S5 preflight): before anything is retained the bank is
created if missing, Olo's ``structured-no-llm`` retain strategy (chunks
extraction, observations off) is merged into its ``retain_strategies``, and
the bank's ``enable_auto_consolidation`` is turned off (Hindsight's
automatic consolidations are bank-wide and on by default).  Hindsight's
config PATCH replaces a top-level key wholesale, so the current strategies
are read and only Olo's entry is added or corrected; every other bank setting
is left alone.  Repeating it is a read and no write.  A bank that cannot be
prepared receives nothing: ledger-state documents would otherwise fall back
to LLM extraction.

Consolidation: auto-consolidation is off, so observations form only when the
stage asks for them.  Prose documents with a verified counterparty carry the
``olo:prose`` tag and consolidation is scoped to it.  The request scope only
selects candidates: each memory's own observation_scopes (per counterparty,
per month and cross-month) still decide batching, related-observation lookup
and the observations written — verified live with two customers in one bank
(docs/olo/m3/S5_PREFLIGHT_EVIDENCE.md).  Unlinked prose is not tagged: with
no counterparty scope Hindsight would pool every unverified sender of a month
into shared observations.  Hindsight 1.2.1 counts
and consolidates structured memories too (a retain strategy's
``enable_observations`` is not applied per memory — verified live), so a
bank-wide run would send ledger-state and structured signal memories to the
LLM and the bank-wide pending count never drains.  Once no retain of the
bank is in flight and the server reports prose memories pending
consolidation, one consolidation is triggered and tracked like a retain:
polled to completed / failed / cancelled / lost, cancelled when stale or when
the usage guard stops.  A completed retain is never taken as consolidated,
and neither is a completed consolidation (the server reports a skipped job
as completed): work is done only when the server reports no prose memory
pending (``consolidation_pending`` == 0).  At most
``max_consolidation_attempts`` consolidations run without new prose in
between, and at most ``max_consolidations_per_window`` per window.

Scope configuration is unchanged: items carry the same observation scopes as
the benchmark feed.  Isolation: one olo.db and one bank per business; the
database is bound to its bank on first projection and refuses any other.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from olo.adapters.gmail_calendar import CALENDAR_KIND
from olo.signal_content import (
    EMAIL_KINDS,
    PREP_CONTENT_ERROR,
    PREP_MISSING_CONTENT,
    PROSE_KINDS,
    load_content,
    prepare_signal,
)
from olo.hindsight_derived import (discharge, last_clear, owe_invalidation, owed_scopes,
                                   retained_scope, row_scope, withholding)
from olo.hindsight_unsettled import (OPEN, cancel, hold_open, open_retirements, overdue,
                                     refusal, refused, unsettled_operations, unsettled_retains)
from olo.ledger import OPERATOR_DECISION, PROVIDER_SOURCE_KINDS, utc_instant
from olo.memory.documents import (
    BUSINESS_SCOPE_TAG,
    BUSINESS_STRATEGY,
    BusinessBankRefused,
    BusinessSet,
    business_bank,
    counterparty_documents,
)
from olo.memory.provenance import PROVIDER_STATE
from olo.canonical import METADATA_KINDS, direction_of, projected
from olo.participants import (CALENDAR_KINDS, document_owners, email_context,
                              owner_of_document, rendered_content, superseded_document)
from olo.signals import format_utc, signal_handle
from olo.store import LeaseLost

_log = logging.getLogger(__name__)

__all__ = [
    "BANK_CONFIG_OVERRIDES",
    "LEDGER_CURRENT_TAG",
    "LEDGER_SUPERSEDED_TAG",
    "PROSE_STRATEGY",
    "STRUCTURED_STRATEGY",
    "BankNotPrepared",
    "ProjectionConfig",
    "ProjectionLimits",
    "ProjectionRefused",
    "bind_bank",
    "desired_all",
    "desired_documents",
    "ledger_document_ids",
    "olo_strategies",
    "prepare_bank",
    "reconcile_documents",
    "run_business_projection",
    "run_projection_stage",
]

_IDENTITY_SETTLED = ("resolved", "unresolved", "ambiguous", "skipped")
#: Kinds the commitment stage processes; a verified one waits for its outcome.
_AWAITS_COMMITMENT = PROSE_KINDS | PROVIDER_SOURCE_KINDS
_COMMITMENT_UNSETTLED = ("pending", "failed")
_OP_DONE = "completed"
#: Operation states that mean "still running": keep polling, never resubmit.
_OP_IN_FLIGHT = ("pending", "processing", "running", "queued")
_EARLIEST = datetime.min.replace(tzinfo=UTC)


class ProjectionRefused(Exception):
    """Projection must not run (wrong bank for this business, bad config)."""


#: Each bank role and the olo_bindings name that binds this database to its bank.
ROLES: dict[str, str] = {"counterparty": "hindsight_bank_id",
                         "business": "hindsight_business_bank_id"}
#: Documents whose desired set olo.db states completely, so one no longer desired is deleted
#: from the bank (retired): a superseded or legacy interpretation must not stay recallable.
#: A signal document is retired only when obsolete (``_obsolete_signal_document``): its signal
#: no longer stored canonically, its participant set changed, or its signal recorded as
#: superseded; one merely not projected at present is kept.
RETIRED_PREFIXES: dict[str, tuple[str, ...]] = {
    "counterparty": ("ledger:", "fact:", "bc:", "outcome:"),
    "business": ("fact:", "profile:", "config:", "bizoutcome:"),
}


class BankNotPrepared(Exception):
    """The bank's required configuration could not be applied or verified."""


@dataclass(frozen=True)
class ProjectionLimits:
    """Bounds on Hindsight work.  Window limits are persisted in olo.db, so a
    restart (or a crash loop) cannot reset them.

    Document caps are enforced locally before submission.  ``usage_guard``
    (ProjectionConfig) adds the bank's server-reported LLM spend; neither is a
    server-side monetary cap: work already submitted keeps running server-side
    until it completes or is cancelled.
    """
    max_docs_per_run: int = 200
    max_prose_docs_per_run: int = 50
    max_docs_per_window: int = 1_000
    max_prose_docs_per_window: int = 200
    window_hours: int = 24
    max_attempts_per_doc: int = 3
    operation_timeout_minutes: int = 60
    max_consolidation_attempts: int = 3
    max_consolidations_per_window: int = 24
    #: Full bank reconciliation (olo.hindsight_reconcile) at least this often,
    #: and after every Hindsight restart the supervisor records.
    reconcile_every_hours: int = 24


@dataclass(frozen=True)
class ProjectionConfig:
    """Enables the projection stage in run_source.

    ``client``: HindsightClient-compatible (retain, get_operation_status,
    cancel_operation).  ``usage_guard``: UsageGuard-compatible (snapshot,
    check) — required: without readable usage statistics nothing is
    submitted.  ``await_commitment``: hold verified prose signals until their
    commitment outcome is settled, so each is projected once with its link.
    """
    client: Any
    bank_id: str
    usage_guard: Any
    limits: ProjectionLimits = field(default_factory=ProjectionLimits)
    batch_size: int = 50
    await_commitment: bool = True
    #: ``counterparty`` (each counterparty's history) or ``business`` (the business bank:
    #: olo.memory.documents, behind its fail-closed gate).
    role: str = "counterparty"
    #: The executor's configuration file, rendered into the business bank (business role).
    enforced_config: Optional[Path] = None
    #: The business bank's stage, run after this (counterparty) one in the same run.
    business: Optional[ProjectionConfig] = None
    #: The business's other bank, (bank_id, usage_guard): its spend and its submissions count
    #: against this budget and these caps too — they are totals for the business (Fable F6).
    #: Set by run_business_projection; a bank projected alone has none.
    peers: tuple = ()
    #: The business's projection lease (olo.hindsight.lease), set by run_projection_stage when
    #: the stage runs under one: every write the stage makes to olo.db holds it (``_begin``).
    lease: Any = None

    def __post_init__(self) -> None:
        if self.role not in ROLES:
            raise ProjectionRefused(f"unknown bank role {self.role!r}")


def _fingerprint(item: dict) -> str:
    return hashlib.sha256(
        json.dumps(item, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


# ── Signal documents ──────────────────────────────────────────────────────────

#: Retain strategy of structured documents (calendar, invoices, ledger state): Hindsight's
#: ``chunks`` extraction with observations off, so they cost no LLM call.
STRUCTURED_STRATEGY = "structured-no-llm"
#: Retain strategy of prose (email, call transcripts): Hindsight's concise LLM extraction.
PROSE_STRATEGY = "prose"
#: The bank configuration that registers ``STRUCTURED_STRATEGY`` (merged by ``prepare_bank``).
BANK_CONFIG_OVERRIDES: dict = {
    "retain_strategies": {
        STRUCTURED_STRATEGY: {
            "retain_extraction_mode": "chunks",
            "enable_observations": False,
        }
    },
}

CALENDAR_RENDER_VERSION = "2"   # names only the organiser, the business and its owner
#: An email document's rendering: 2 states its sender and recipient in the context.  A change
#: here changes the metadata reconciliation compares, so an email rendered before is caught.
EMAIL_RENDER_VERSION = "2"
#: What a document is, in its retain context.
_KIND_DESCRIPTORS: dict[str, str] = {
    "call.transcript":          "Phone call transcript",
    "calendar.event.created":   "Calendar event",
    "calendar.event.changed":   "Calendar event",
    "calendar.event.cancelled": "Cancelled calendar event",
    "invoice.created":          "Invoice record",
}


def _ym_tag(occurred_at_iso: str) -> str:
    """``ym:YYYY-MM`` from an ISO instant (month-filtered recall)."""
    at = datetime.fromisoformat(occurred_at_iso)
    return f"ym:{at.year:04d}-{at.month:02d}"


#: The direction of an email, from the signal's kind or its payload's ``direction`` (the
#: adapter's reading of the provider's labels), never from its wording: the same rule as its
#: provenance label (olo.memory.provenance.signal_provenance).
_EMAIL_DIRECTIONS: dict[str, str] = {"email.sent": "sent", "email.received": "received"}


def _email_direction(kind: str, payload: dict) -> str | None:
    if kind == "email.content":
        return "sent" if payload.get("direction", "received") == "sent" else "received"
    return _EMAIL_DIRECTIONS.get(kind)


#: An unlinked email's party, in its retain context (olo.participants.email_context).
_UNLINKED = "not identified"


def _descriptor(kind: str, payload: dict) -> str:
    """What a non-email document is (an email's context is ``_EMAIL_ROLES``)."""
    if kind == "invoice.created":
        system = str(payload.get("source", "")).lower()
        if "stripe" in system:
            return "Stripe invoice record"
        if "qbo" in system:
            return "QuickBooks invoice record"
        return "Invoice record"
    return _KIND_DESCRIPTORS.get(kind, kind)


def _signal_item(row: sqlite3.Row, payload: dict, content: str, sha256: str, *, source: str,
                 contact_id: str, contact_info: dict, extra_metadata: dict, role: str = "",
                 direction: Optional[str] = None) -> dict:
    """One Hindsight retain item for a stored signal (for *contact_id* in *role*, decision A).

    The entity link is the verified canonical contact (*contact_id*, '' when none) and its
    display name and company come from the canonical contacts (*contact_info*), never from a
    payload's claims.  An unlinked item carries no entity and no observation scope.
    """
    ym = _ym_tag(row["occurred_at"])
    existing: list[str] = payload.get("tags", [])
    tags = existing if ym in existing else existing + [ym]
    prose = row["kind"] in PROSE_KINDS
    strategy = payload.get("strategy") or (PROSE_STRATEGY if prose else STRUCTURED_STRATEGY)
    if strategy == "structured":       # Olo's earlier name for it
        strategy = STRUCTURED_STRATEGY
    llm = str(payload.get("is_llm_eligible", "true" if prose else "false")).lower() == "true"
    item: dict = {
        "content": content,
        "timestamp": row["occurred_at"],
        "document_id": signal_handle(source, row["external_id"]),
        "entities": [],
        "resolve_entities": False,
        "tags": tags,
        "metadata": {
            "signal_id": row["external_id"],
            "source": payload.get("source", source),
            "kind": payload.get("kind", row["kind"]),
            "content_sha256": sha256,
            "render_version": CALENDAR_RENDER_VERSION if row["kind"] in CALENDAR_KINDS else "1",
            "is_llm_eligible": str(llm),
        },
        "strategy": strategy,
    }
    display_name, company = contact_info.get(contact_id, ("", "")) if contact_id else ("", "")
    if contact_id:
        item["entities"] = [{"text": contact_id, "type": "person"}]
        # Observation scopes: per customer and month, and per customer across months.
        ent = f"ent:{contact_id}"
        item["tags"] = [t for t in item["tags"] if not t.startswith("ent:")] + [ent]
        item["observation_scopes"] = [[ent, "ym:*"], [ent]]
    who = (f"{display_name} ({company})" if display_name and company
           else display_name or company)
    kind = payload.get("kind", row["kind"])
    direction = direction or _email_direction(kind, payload)
    if direction:
        # Sender and recipient stated, so a model reading the business's own first-person
        # words does not attribute them to the counterparty (Neon's re-audit).
        item["metadata"]["render_version"] = EMAIL_RENDER_VERSION
        parts = [email_context(direction, role, who or _UNLINKED), row["subject"] or ""]
    else:
        parts = [_descriptor(kind, payload), who, row["subject"] or ""]
    context = " · ".join(p for p in parts if p)
    if context:
        item["context"] = context
    item["metadata"].update(extra_metadata)
    return item


def _signal_documents(
    conn: sqlite3.Connection, source: str, await_commitment: bool, only: str = "",
) -> list[dict]:
    from olo.adapters.contacts import load_contact_index
    from olo.blobs import get_blob_raw
    from olo.purges import as_read

    _, contact_info = load_contact_index(conn)
    marks = ",".join("?" * len(_IDENTITY_SETTLED))
    rows = conn.execute(
        "SELECT s.external_id, s.kind, s.occurred_at, s.subject, s.payload,"
        "       sr.identity_status, sr.contact_id, sr.commitment_status,"
        "       sr.commitment_outcome, sr.commitment_id, sr.commitment_version"
        " FROM signals s JOIN signal_resolution sr"
        "   ON sr.signal_id = s.external_id AND sr.source = s.source"
        f" WHERE s.source = ? AND sr.identity_status IN ({marks}) AND ? IN ('', s.external_id)"
        " ORDER BY s.id",
        (source, *_IDENTITY_SETTLED, only),
    ).fetchall()
    items: list[dict] = []
    for row in rows:
        if row["commitment_outcome"] == "superseded" or row["kind"] == CALENDAR_KIND:
            continue                   # a calendar part is its email's evidence, not a document
        if not projected(conn, source, row["external_id"], row["kind"]):
            continue                   # one representation of a message (olo.canonical, R13)
        # Only verified identities reach the commitment stage, so only they
        # wait for its outcome; others are projected without a customer link.
        if (await_commitment and row["kind"] in _AWAITS_COMMITMENT
                and row["identity_status"] == "resolved"
                and row["commitment_status"] in _COMMITMENT_UNSETTLED):
            continue
        payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else dict(row["payload"])
        subject, payload = as_read(conn, source, row["external_id"], row["kind"], row["subject"],
                                   payload)
        row = {**dict(row), "subject": subject}      # as read: nothing a purge withholds (A26)
        loaded = load_content(payload, lambda sha: get_blob_raw(source, sha, conn))
        if loaded.status == "no_ref":
            content, sha = (row["subject"] or ""), ""
        elif loaded.status == "ok":
            content, sha = loaded.rendered, loaded.sha256
        else:
            continue                   # evidence unreadable: never project a guess
        extra = {}
        if row["kind"] in EMAIL_KINDS:
            # Retained prose is the author's own text only: quoted replies and
            # forwarded history are other people's earlier statements, which
            # Hindsight's extraction would otherwise record as facts of this
            # message (prepare_signal → authored_text, checksum authored_sha256);
            # the full original stays immutable in olo.db (content_sha256).
            prepared = prepare_signal(
                row["kind"], payload, subject=row["subject"], occurred_at=row["occurred_at"],
                blob_reader=lambda sha: get_blob_raw(source, sha, conn))
            if prepared.status in (PREP_MISSING_CONTENT, PREP_CONTENT_ERROR):
                continue
            content = prepared.authored_text
            extra["text_scope"] = "authored"
            extra["authored_sha256"] = prepared.authored_sha256
            if prepared.quoted_omitted:
                extra["quoted_history"] = "omitted"
        if not content.strip():
            continue
        if row["commitment_id"]:
            extra.update({"provider_record_id": row["commitment_id"],
                          "provider_record_version": str(row["commitment_version"] or "")})
        for contact, role, doc in document_owners(conn, source, row["external_id"]):
            mine = content if not sha else rendered_content(   # a stored event: scoped
                conn, source, row["external_id"], row["kind"], contact, content)
            if mine is None:
                continue
            item = _signal_item(row, payload, mine, sha, source=source, contact_id=contact,
                                contact_info=contact_info, extra_metadata=extra, role=role,
                                direction=direction_of(conn, source, row["external_id"],
                                                       row["kind"], payload))
            item["document_id"] = doc   # one per participant of several (olo.participants)
            # Only prose with a verified customer scope is consolidated: unlinked prose would be
            # consolidated over its own tags ({ym:YYYY-MM}), pooling every unverified sender.
            if _is_prose(item) and item.get("observation_scopes"):
                item["tags"] = [*item["tags"], PROSE_SCOPE_TAG]
            items.append(item)
    return items


# ── Provider-record documents ─────────────────────────────────────────────────

#: Tags marking which document holds a provider record's current state.  Exactly one document
#: of the record's current counterparty carries LEDGER_CURRENT_TAG; every other state version
#: carries LEDGER_SUPERSEDED_TAG and says so in its first line.  Both are derived from olo.db on
#: every run, so a new version re-renders the document it supersedes (deleted, then retained
#: anew: olo.hindsight_replace).
LEDGER_CURRENT_TAG = "ledger:current"
LEDGER_SUPERSEDED_TAG = "ledger:superseded"
#: Render contract of provider-record documents (part of every fingerprint).
#:   1 — S5 part 2;  2 — current / superseded marking;  3 — X1: provider terms, every state;
#:   4 — X1 remediation: a version is its own counterparty's, ended markers (Fable F2/F5).
LEDGER_RENDER_VERSION = "4"


def _slot(date: Optional[str], start: Optional[str]) -> str:
    return f"{date} at {start}" if date and start else (date or "no date")


def _state_text(v: Optional[dict], series: bool = False) -> str:
    """One state version as the provider states it."""
    from olo.ledger import CANCELLED, DECLINED, RESPONSE_AWAITED
    if v is None:
        return "no recorded state"
    slot = _slot(v["slot_date"], v["slot_start"])
    if v["change"] == CANCELLED:
        return f"cancelled in Google Calendar; no slot is held (it was {slot})"
    if v["change"] == DECLINED:
        return f"declined by the business in Google Calendar; no slot is held (it was {slot})"
    if v["change"] == RESPONSE_AWAITED:
        return (f"the event is at {slot} and awaits the business's response; the business "
                "holds no slot of it until it responds")
    if series:
        return (f"scheduled, recurring series, first occurrence {slot}; which occurrences are "
                "in force is read from olo.db")
    return f"scheduled, held by the business at {slot}"


def _version_line(v: dict) -> str:
    organizer = {"business": "organised by the business",
                 "counterparty": "organised by the counterparty"}.get(v["organizer"], "")
    return (f"Version {v['version']}: {v['change'].replace('_', ' ')} — Google Calendar revision "
            f"at {v['occurred_at']}" + (f", {organizer}" if organizer else ""))


@dataclass(frozen=True)
class _Record:
    rid: str
    key: str
    series: bool
    current: dict                         # olo.ledger.get_current_state
    holder: str                           # the record's current counterparty ('' for none)


def _ledger_documents(conn: sqlite3.Connection) -> list[dict]:
    """Every provider-record document, each in exactly one counterparty's memory (Fable, F2/F5):

    * a state version belongs to the counterparty recorded on it (``contact_id``) — never to
      the one whose span it sorts into — and is that counterparty's ``ledger:<id>:v<n>``;
    * a change of counterparty is the incoming counterparty's ``ledger:<id>:v<n>``, and the
      previous counterparty's ``ledger:<id>:v<n>:ended`` — the record, the provider time and
      that the association ended, nothing of the counterparty that followed.

    A counterparty's documents describe its own versions only: the current state is named only
    to the current holder, from its own versions."""
    from olo.ledger import COUNTERPARTY_CHANGED, get_all_versions, get_current_state, version_view
    try:
        records = conn.execute(
            "SELECT id, provider_key, contact_id FROM provider_records ORDER BY id").fetchall()
    except sqlite3.OperationalError:
        return []                      # provider records not initialised yet
    from olo.series_state import series_records
    # A recurring series has no single date: its first slot is not "the" meeting date, and
    # its occurrences are computed from olo.db only.
    series = series_records(conn)
    items: list[dict] = []
    for rid, key, holder in records:
        versions = version_view(get_all_versions(conn, rid))
        if not versions:
            continue
        record = _Record(rid, key, rid in series, get_current_state(conn, rid) or {}, holder or "")
        for v in versions:
            if v["change"] == COUNTERPARTY_CHANGED:
                if v["holder_before"]:
                    items.append(_ended_item(record, v))
                if v["contact_id"]:
                    items.append(_assigned_item(record, v))
            elif v["contact_id"]:
                items.append(_state_item(record, v, versions))
    return items


def _own_states(versions: list[dict], owner: str) -> list[dict]:
    """*owner*'s applied state versions, in the order Olo applied them."""
    from olo.ledger import COUNTERPARTY_CHANGED
    return [w for w in versions if w["change"] != COUNTERPARTY_CHANGED and not w["late"]
            and (w["contact_id"] or "") == owner]


def _last_ended(versions: list[dict], owner: str) -> Optional[dict]:
    """The latest change of counterparty that ended *owner*'s association, if any."""
    ended = [w for w in versions if w.get("holder_before") == owner
             and (w["contact_id"] or "") != owner]
    return ended[-1] if ended else None


def _state_item(record: _Record, v: dict, versions: list[dict]) -> dict:
    """One state version, in the memory of the counterparty recorded on it."""
    owner, version, occurred = v["contact_id"], v["version"], v["occurred_at"]
    own = _own_states(versions, owner)
    holds = record.holder == owner
    current_version = record.current.get("version") if holds else None
    is_current = holds and not v["late"] and version == current_version
    earlier = [w for w in own if w["version"] < version]
    previous = earlier[-1] if earlier else None
    supporting = [d for d in (v["notes"], v["source_doc_id"]) if d]
    follows = (f"follows version {previous['version']} ({_state_text(previous, record.series)})"
               if previous is not None
               else "the first state recorded for this counterparty")
    if v["late"]:
        role, placement = (
            f"LATE: version {version} records a Google Calendar revision older than one already "
            f"applied; it is history and was never this provider record's current state."
        ), "late"
    elif is_current:
        role, placement = f"CURRENT: version {version} is this provider record's current state.", \
            "current"
    elif holds:
        role, placement = (
            f"SUPERSEDED: version {version} is history, not the current state. Current state "
            f"(version {current_version}): {_state_text(own[-1] if own else None, record.series)}."
        ), "superseded"
    else:
        ended = _last_ended(versions, owner)
        role, placement = (
            f"ENDED: version {version} is history: counterparty {owner} is no longer this "
            f"calendar event's counterparty"
            + (f" (that ended at version {ended['version']})" if ended else "")
            + f". Last state recorded for this counterparty: "
              f"{_state_text(own[-1] if own else None, record.series)}."
        ), "ended"
    content = (
        f"{role}\n"
        f"Provider record (authoritative record: olo.db): a Google Calendar event, as "
        f"Google Calendar states it.\n"
        f"Record {record.rid} · key {record.key} · counterparty {owner}.\n"
        f"State as of version {version}: {_state_text(v, record.series)}.\n"
        f"{_version_line(v)}; {follows}.\n"
        f"Supporting documents: {', '.join(supporting) or 'none'}."
    )
    ent_tag = f"ent:{owner}"
    return {
        "content": content,
        "timestamp": occurred,
        "document_id": f"ledger:{record.rid}:v{version}",
        "entities": [{"text": owner, "type": "person"}],
        "resolve_entities": False,
        "tags": [ent_tag, _ym_tag(occurred), "kind:provider_record.state",
                 LEDGER_CURRENT_TAG if is_current else LEDGER_SUPERSEDED_TAG],
        "observation_scopes": [[ent_tag, "ym:*"], [ent_tag]],
        "metadata": {
            "kind": "provider_record.state",
            "provenance": PROVIDER_STATE,
            "record_id": record.rid,
            "version": str(version),
            "change": v["change"],
            "in_force": "true" if v["in_force"] else "false",
            "slot_date": v["slot_date"] or "",
            **({"slot_start": v["slot_start"]} if v["slot_start"] else {}),
            "organizer": v["organizer"] or "",
            "previous_version": str(previous["version"]) if previous is not None else "",
            "ledger_role": placement,
            **({"current_version": str(current_version or "")} if holds else {}),
            "supporting_documents": ",".join(supporting),
            "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "render_version": LEDGER_RENDER_VERSION,
        },
        "strategy": STRUCTURED_STRATEGY,
    }


def _assigned_item(record: _Record, v: dict) -> dict:
    """A change of counterparty, in the incoming counterparty's memory: ``ledger:<id>:v<n>``,
    with its own source (the revision that named them, or the operator's decision: Fable A3)."""
    number, occurred, by = v["version"], v["occurred_at"], v["source_kind"] == OPERATOR_DECISION
    supporting = ", ".join(d for d in (v["notes"], v["source_doc_id"]) if d) or "none"
    content = (
        f"COUNTERPARTY ASSIGNED: version {number} records that counterparty {v['contact_id']} "
        f"became this calendar event's verified counterparty at {occurred}; " + ("an operator's "
        "identity decision says so" if by else "the provider (Google Calendar) says so") +
        ".\nProvider record (authoritative record: olo.db): a Google "
        f"Calendar event.\nRecord {record.rid} · key {record.key}.\n"
        f"Supporting documents: {supporting}."
    )
    return _counterparty_item(record, f"ledger:{record.rid}:v{number}", v["contact_id"],
                              occurred, content, number, "assigned")


def _ended_item(record: _Record, v: dict) -> dict:
    """A change of counterparty, in the previous counterparty's memory:
    ``ledger:<id>:v<n>:ended`` — the record, the provider time and that the association ended;
    no successor, no supporting document from the incoming side, no later state."""
    number, occurred = v["version"], v["occurred_at"]
    content = (
        f"COUNTERPARTY ENDED: version {number} records that counterparty {v['holder_before']} "
        f"is no longer this calendar event's verified counterparty, from {occurred}; the "
        f"provider (Google Calendar) says so.  The event's later states are not this "
        f"counterparty's.\nProvider record (authoritative record: olo.db): a Google Calendar "
        f"event.\nRecord {record.rid} · key {record.key}."
    )
    return _counterparty_item(record, f"ledger:{record.rid}:v{number}:ended", v["holder_before"],
                              occurred, content, number, "ended")


def _counterparty_item(record: _Record, doc_id: str, contact: str, occurred: str,
                       content: str, number: int, role: str) -> dict:
    ent_tag = f"ent:{contact}"
    return {
        "content": content,
        "timestamp": occurred,
        "document_id": doc_id,
        "entities": [{"text": contact, "type": "person"}],
        "resolve_entities": False,
        "tags": [ent_tag, _ym_tag(occurred), "kind:provider_record.counterparty"],
        "observation_scopes": [[ent_tag, "ym:*"], [ent_tag]],
        "metadata": {
            "kind": "provider_record.counterparty",
            "provenance": PROVIDER_STATE,
            "record_id": record.rid,
            "version": str(number),
            "counterparty_role": role,
            "counterparty": contact,
            "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "render_version": LEDGER_RENDER_VERSION,
        },
        "strategy": STRUCTURED_STRATEGY,
    }


def ledger_document_ids(conn: sqlite3.Connection) -> set[str]:
    """The ids of every ledger document Hindsight should hold."""
    return {item["document_id"] for item in _ledger_documents(conn)}


def ledger_document_owners(conn: sqlite3.Connection) -> dict[str, str]:
    """Each ledger document's one counterparty, as olo.db states it now (the counterparty
    recorded on the version; the incoming and previous counterparty of a change), by the same
    derivation that projects it.  Scoped recall checks a document against this."""
    out: dict[str, str] = {}
    for item in _ledger_documents(conn):
        ents = [t[4:] for t in item["tags"] if t.startswith("ent:")]
        if len(ents) == 1:
            out[item["document_id"]] = ents[0]
    return out


def desired_documents(
    conn: sqlite3.Connection, source: str, *, await_commitment: bool = True,
    role: str = "counterparty", enforced_config: Optional[Path] = None,
) -> list[dict]:
    """Every document the bank of *role* should hold for this source's business.  The business
    bank's set is what its gate admits (olo.memory.documents.business_bank: a held document is
    left out); a systemic failure raises BusinessBankRefused."""
    if role == "business":
        return business_bank(conn, enforced_config=enforced_config).items
    return (_signal_documents(conn, source, await_commitment) + _ledger_documents(conn)
            + counterparty_documents(conn, STRUCTURED_STRATEGY))


def desired_all(conn: sqlite3.Connection, role: str, *, await_commitment: bool = True,
                enforced_config: Optional[Path] = None) -> list[dict]:
    """Every document the bank of *role* should hold for the whole business — every source's
    signals and the business-wide documents once — whether or not any signal is stored yet
    (reconciliation and recovery, olo.hindsight_reconcile; F7)."""
    if role == "business":
        return business_bank(conn, enforced_config=enforced_config).items
    sources = [r[0] for r in conn.execute("SELECT DISTINCT source FROM signals ORDER BY source")]
    items = [i for source in sources for i in _signal_documents(conn, source, await_commitment)]
    return items + _ledger_documents(conn) + counterparty_documents(conn, STRUCTURED_STRATEGY)


# ── Bank binding ──────────────────────────────────────────────────────────────

def bind_bank(conn: sqlite3.Connection, bank_id: str, now: str,
              role: str = "counterparty", *, lease: Any = None) -> None:
    """Bind this olo.db (one business) to one Hindsight bank per role, once.

    Raises ProjectionRefused when the database is already bound to another
    bank for this role, or when *bank_id* is its other role's bank: projecting
    one business into another's bank, or the counterparty and business banks
    into one, is never allowed.
    """
    from olo.memory.schema import migrate as migrate_memory
    migrate_memory(conn)
    name = ROLES[role]
    other = conn.execute("SELECT value FROM olo_bindings WHERE name IN"
                         f" ({','.join('?' * (len(ROLES) - 1))})",
                         [n for r, n in ROLES.items() if r != role]).fetchall()
    if any(r[0] == bank_id for r in other):
        raise ProjectionRefused(
            f"Hindsight bank {bank_id!r} is this business's other bank; the counterparty "
            "and business banks are never one bank")
    row = conn.execute("SELECT value FROM olo_bindings WHERE name=?", (name,)).fetchone()
    if row is None:
        _begin(conn, lease)
        conn.execute(
            "INSERT OR IGNORE INTO olo_bindings (name, value, bound_at) VALUES (?, ?, ?)",
            (name, bank_id, now))
        conn.execute("COMMIT")
        row = conn.execute("SELECT value FROM olo_bindings WHERE name=?", (name,)).fetchone()
    if row[0] != bank_id:
        raise ProjectionRefused(
            f"this business database is bound to Hindsight bank {row[0]!r}, "
            f"not {bank_id!r}; refusing to project")


# ── Bank preparation ──────────────────────────────────────────────────────────

#: Settings of Olo's prose strategy: Hindsight's own resolved defaults
#: (concise LLM extraction, observations on), stated explicitly.  Before S5
#: remediation the strategy name was never registered and Hindsight 1.2.1
#: fell back to the resolved config with a warning ("Unknown retain strategy
#: 'prose'"); registering it keeps that behaviour and makes it verifiable.
PROSE_STRATEGY_SETTINGS = {"retain_extraction_mode": "concise", "enable_observations": True}


#: Settings of the business bank's strategy: chunks extraction keeps an owner's statement
#: verbatim with no model call at retain; observations on, so consolidation learns from it.
BUSINESS_STRATEGY_SETTINGS = {"retain_extraction_mode": "chunks", "enable_observations": True}


def olo_strategies(role: str = "counterparty") -> dict[str, dict]:
    """Every retain strategy Olo submits to a bank of *role*, with the settings it requires:
    structured and prose for the counterparty bank, the business strategy for the business
    bank.  Each bank is prepared with its own only, so a document submitted to the wrong bank
    names a strategy that bank never registered and is refused before submission."""
    if role == "business":
        return {BUSINESS_STRATEGY: dict(BUSINESS_STRATEGY_SETTINGS)}
    return {STRUCTURED_STRATEGY: dict(BANK_CONFIG_OVERRIDES["retain_strategies"][STRUCTURED_STRATEGY]),
            PROSE_STRATEGY: dict(PROSE_STRATEGY_SETTINGS)}


def _strategies(state: dict) -> dict:
    return dict((state.get("config") or {}).get("retain_strategies") or {})


def _has(strategies: dict, name: str, wanted: dict) -> bool:
    got = strategies.get(name)
    return isinstance(got, dict) and all(got.get(k) == v for k, v in wanted.items())


def _prepared(state: dict, wanted: dict[str, dict]) -> bool:
    strategies = _strategies(state)
    return (all(_has(strategies, name, w) for name, w in wanted.items())
            and (state.get("config") or {}).get("enable_auto_consolidation") is False)


def prepare_bank(client: Any, bank_id: str, role: str = "counterparty") -> str:
    """Make *bank_id* ready for Olo documents; returns created/updated/unchanged.

    Creates the bank when the server does not know it, then ensures:

    * the resolved ``retain_strategies`` contain every strategy Olo submits
      (``olo_strategies(role)``) with the required settings —
      the PATCH carries the current resolved strategies plus Olo's entries,
      because Hindsight replaces a top-level config key wholesale.  Hindsight
      1.2.1 accepts an unregistered strategy name with only a warning and
      falls back to the resolved config; Olo never relies on that fallback;
    * ``enable_auto_consolidation`` is off for the bank.  Every automatic
      consolidation Hindsight 1.2.1 queues (after a retain, a document update
      or delete) is bank-wide, and its default is on: it would hand
      ledger-state and structured memories — which carry customer observation
      scopes — to the consolidation LLM.  The stage's own prose-scoped
      consolidation is the only one Olo runs.

    No other key is sent.  Raises BankNotPrepared when the server refuses or
    the result cannot be verified.
    """
    from olo.hindsight.client import HindsightAPIError, HindsightError

    wanted = olo_strategies(role)
    created = False
    try:
        try:
            state = client.get_bank_config(bank_id=bank_id)
        except HindsightAPIError as exc:
            if exc.status_code != 404:
                raise
            client.ensure_bank(bank_id)
            created = True
            state = client.get_bank_config(bank_id=bank_id)
        if _prepared(state, wanted):
            return "created" if created else "unchanged"
        updates: dict[str, Any] = {}
        strategies = _strategies(state)
        for name, settings in wanted.items():
            if not _has(strategies, name, settings):
                strategies[name] = {**(strategies.get(name) or {}), **settings}
                updates["retain_strategies"] = strategies
        if (state.get("config") or {}).get("enable_auto_consolidation") is not False:
            updates["enable_auto_consolidation"] = False
        state = client.patch_bank_config(updates, bank_id=bank_id)
    except HindsightError as exc:
        raise BankNotPrepared(
            f"bank {bank_id!r}: {type(exc).__name__} "
            f"(HTTP {getattr(exc, 'status_code', None)}): {str(exc)[:120]}") from exc
    if not _prepared(state, wanted):
        raise BankNotPrepared(
            f"bank {bank_id!r}: Olo retain strategies {sorted(wanted)} or disabled "
            "auto-consolidation not in effect after update")
    return "created" if created else "updated"


# ── Budget window (persisted) ─────────────────────────────────────────────────

#: The business's one budget window, shared by both banks (``hindsight_budget_window``).
BUSINESS_WINDOW = "business"


def _begin(conn, lease: Any) -> None:
    """Open a write transaction holding the projection *lease* in it (Fable F1): a holder
    whose lease expired or was taken raises LeaseLost before it writes anything."""
    from olo.hindsight.lease import begin_held
    begin_held(conn, lease)


def budget_banks(conn, cfg: ProjectionConfig) -> list[str]:
    """Every bank whose spend and submissions count against the business's budget and caps:
    this one, its peer, and every bank this database is bound to (Fable F6)."""
    bound = [r[0] for r in conn.execute(
        "SELECT value FROM olo_bindings WHERE name IN ('hindsight_bank_id',"
        " 'hindsight_business_bank_id')")]
    return sorted({cfg.bank_id, *(b for b, _ in cfg.peers), *bound})


def _window(conn, cfg: ProjectionConfig, now_dt: datetime, now: str) -> str:
    """Start of the business's current budget window, one for both banks (persisted in olo.db,
    so a restart never opens a new window; a window a bank opened before the windows were
    shared is kept while it is open).  Opening one first proves the usage statistics are
    readable (fails closed with StatsUnavailableError)."""
    span = timedelta(hours=cfg.limits.window_hours)
    starts = [r[0] for r in conn.execute(
        "SELECT window_start FROM hindsight_budget_window WHERE bank_id=?",
        (BUSINESS_WINDOW,))] or sorted(
        r[0] for r in conn.execute(
            f"SELECT window_start FROM hindsight_budget_window WHERE bank_id IN"
            f" ({','.join('?' * len(budget_banks(conn, cfg)))})", budget_banks(conn, cfg))
        if now_dt - datetime.fromisoformat(r[0]) < span)
    if starts and now_dt - datetime.fromisoformat(starts[0]) < span:
        start = starts[0]
    else:
        _observe_usage(conn, cfg, now)
        start = now
    _begin(conn, cfg.lease)
    conn.execute(
        "INSERT INTO hindsight_budget_window"
        " (bank_id, window_start, baseline_input_tokens, baseline_output_tokens)"
        " VALUES (?,?,0,0) ON CONFLICT(bank_id) DO UPDATE SET"
        "  window_start=excluded.window_start, baseline_input_tokens=0,"
        "  baseline_output_tokens=0",
        (BUSINESS_WINDOW, start))
    conn.execute("COMMIT")
    return start


def _hour_key(value: str) -> str:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).replace(minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:00:00Z")


def _observe_usage(conn, cfg: ProjectionConfig, now: str) -> None:
    """Record every hour bucket the server reports for this bank and its peer, keeping each
    hour's largest value: Hindsight drops trace rows after a day, Olo does not.  Usage stays
    measured per bank; the budget decision sums the banks (``_spent``)."""
    reported = [(bank, guard.hourly_usage())
                for bank, guard in ((cfg.bank_id, cfg.usage_guard), *cfg.peers)]
    _begin(conn, cfg.lease)
    for bank, hours in reported:
        for hour, snap in hours:
            conn.execute(
                "INSERT INTO hindsight_usage_hours (bank_id, hour, input_tokens, output_tokens,"
                " seen_at) VALUES (?,?,?,?,?) ON CONFLICT(bank_id, hour) DO UPDATE SET"
                "  input_tokens=MAX(input_tokens, excluded.input_tokens),"
                "  output_tokens=MAX(output_tokens, excluded.output_tokens),"
                "  seen_at=excluded.seen_at",
                (bank, _hour_key(hour), snap.input_tokens, snap.output_tokens, now))
    conn.execute("COMMIT")


def window_spend(conn, bank_id: str, window_start: str):
    """Tokens recorded for the hours overlapping the window (the partial
    first hour included: an upper bound, never an under-count)."""
    from olo.hindsight.budget import TokenSnapshot

    row = conn.execute(
        "SELECT COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0)"
        " FROM hindsight_usage_hours WHERE bank_id=? AND hour >= ?",
        (bank_id, _hour_key(window_start))).fetchone()
    return TokenSnapshot(int(row[0]), int(row[1]))


def _spent(conn, banks: list[str], window_start: str) -> float:
    """The window's recorded spend, summed over the business's banks."""
    return sum(window_spend(conn, b, window_start).cost_usd() for b in banks)


def _usage_since(conn, banks: list[str], since: str) -> tuple[int, int]:
    """Documents and prose documents submitted to any of *banks* since *since*."""
    row = conn.execute(
        "SELECT COALESCE(SUM(doc_count),0), COALESCE(SUM(prose_count),0)"
        f" FROM hindsight_operations WHERE bank_id IN ({','.join('?' * len(banks))})"
        " AND submitted_at >= ?", (*banks, since)).fetchone()
    return int(row[0]), int(row[1])


def _usage_after(conn, banks: list[str], mark: int) -> tuple[int, int]:
    """Documents and prose documents submitted to any of *banks* in operations recorded after
    row *mark* of hindsight_operations."""
    row = conn.execute(
        "SELECT COALESCE(SUM(doc_count),0), COALESCE(SUM(prose_count),0)"
        f" FROM hindsight_operations WHERE bank_id IN ({','.join('?' * len(banks))})"
        " AND rowid > ?", (*banks, mark)).fetchone()
    return int(row[0]), int(row[1])


# ── Operations ────────────────────────────────────────────────────────────────

def _settle(conn, cfg: ProjectionConfig, op: str, status: str, now: str, detail: str = "") -> int:
    """Record an operation's terminal status and its documents' outcome."""
    bank_id = cfg.bank_id
    _begin(conn, cfg.lease)
    conn.execute(
        "UPDATE hindsight_operations SET status=?, settled_at=?, detail=?"
        " WHERE operation_id=? AND bank_id=?", (status, now, detail[:500], op, bank_id))
    # Completed confirms only a rendering sent under the replacement contract (its basis is the
    # fingerprint it was sent with: olo.hindsight_replace); any other stays unconfirmed.
    n = conn.execute(
        "UPDATE hindsight_projection SET status='confirmed', confirmed_at=? WHERE bank_id=?"
        " AND operation_id=? AND status='pending' AND server_basis=content_sha256",
        (now, bank_id, op)).rowcount if status == "completed" else 0
    failed = conn.execute("UPDATE hindsight_projection SET status='failed' WHERE bank_id=?"
                          " AND operation_id=? AND status='pending'", (bank_id, op)).rowcount
    conn.execute("COMMIT")
    return n if status == "completed" else failed


#: Retain outcomes count settled documents; consolidation outcomes count
#: operations (a consolidation has no documents of its own).
_RETAIN_OUTCOME = {"completed": "confirmed", "failed": "failed",
                   "cancelled": "cancelled", "lost": "lost"}
_CONSOLIDATION_OUTCOME = {"completed": "consolidation_completed",
                          "failed": "consolidation_failed",
                          "cancelled": "consolidation_cancelled",
                          "lost": "consolidation_lost"}
#: Mental-model creation and refresh (kind ``mental_model``), counted per operation (F6).
_MODEL_OUTCOME = {"completed": "mental_model_completed", "failed": "mental_model_failed",
                  "cancelled": "mental_model_cancelled", "lost": "mental_model_lost"}
_OPERATION_OUTCOME = {"consolidation": _CONSOLIDATION_OUTCOME, "mental_model": _MODEL_OUTCOME}
#: An operation whose request was persisted before it was sent, and whose server id is not
#: known yet (the reply was lost, or has not been recorded): ``intent:<uuid>``.
INTENT_PREFIX = "intent:"


def _record(out: dict[str, int], conn, cfg: ProjectionConfig, op: str, kind: str,
            status: str, now: str, detail: str = "") -> None:
    docs = _settle(conn, cfg, op, status, now, detail)
    if kind in _OPERATION_OUTCOME:
        out[_OPERATION_OUTCOME[kind][status]] += 1
    else:
        out[_RETAIN_OUTCOME[status]] += docs


def _outcome_counts() -> dict[str, int]:
    return {k: 0 for k in (*_RETAIN_OUTCOME.values(), *_CONSOLIDATION_OUTCOME.values(),
                           *_MODEL_OUTCOME.values(), "cancelled_persisted")}


def reconcile_documents(client: Any, bank_id: str, document_ids: list[str]) -> dict:
    """What the server actually holds for *document_ids*: {persisted: {id:
    memory units}, absent: [ids], unknown: [ids]}.

    Hindsight 1.2.1 cancellation is cooperative: the operation row is flipped
    to 'cancelled' and its worker stops at its next checkpoint, after the
    batch or document it is on.  Nothing is rolled back, so a cancelled
    retain can leave documents and memories behind.  This reads them back
    rather than inferring anything from the operation status.
    """
    from olo.hindsight.client import HindsightAPIError

    out: dict[str, Any] = {"persisted": {}, "absent": [], "unknown": []}
    for doc in document_ids:
        try:
            got = client.get_document(doc, bank_id=bank_id) or {}
            out["persisted"][doc] = int(got.get("memory_unit_count") or 0)
        except HindsightAPIError as exc:
            (out["absent"] if exc.status_code == 404 else out["unknown"]).append(doc)
        except LeaseLost:
            raise
        except Exception:
            out["unknown"].append(doc)
    return out


def _record_cancelled(out: dict[str, int], conn, cfg: ProjectionConfig, op: str, kind: str,
                      now: str, why: str) -> None:
    """Record a cancellation together with what it did NOT undo.

    The documents stay 'failed'; the detail names every document the server still holds (never
    a rollback).  Unsettled until Hindsight restarts (olo.hindsight_unsettled).
    """
    _record(out, conn, cfg, op, kind, "cancelled", now, why)
    if kind in _OPERATION_OUTCOME:
        _note(conn, cfg, op, f"{why}; cooperative cancel: what the server wrote before "
                                     "the stop is kept")
        return
    docs = [r[0] for r in conn.execute(
        "SELECT document_id FROM hindsight_operation_docs WHERE operation_id=? ORDER BY document_id",
        (op,))]
    seen = reconcile_documents(cfg.client, cfg.bank_id, docs)
    out["cancelled_persisted"] += len(seen["persisted"])
    _note(conn, cfg, op, (
        f"{why}; cooperative cancel, not a rollback: persisted on server "
        f"{seen['persisted'] or 'none'}; absent {seen['absent'] or 'none'}; "
        f"unknown {seen['unknown'] or 'none'}"))


def _note(conn, cfg: ProjectionConfig, op: str, detail: str) -> None:
    _begin(conn, cfg.lease)
    conn.execute("UPDATE hindsight_operations SET detail=? WHERE operation_id=? AND bank_id=?",
                 (detail[:500], op, cfg.bank_id))
    conn.execute("COMMIT")


def _poll_in_flight(conn, cfg: ProjectionConfig, now_dt: datetime, now: str) -> dict[str, int]:
    """Drive every submitted operation of this bank (retain or consolidation)
    towards a terminal state.

    completed → documents confirmed; failed/partial → failed (retried within
    max_attempts_per_doc / max_consolidation_attempts); unknown to the server
    (404/not_found) in a later stage run → lost and retried; a retain still running past
    operation_timeout_minutes → cancelled with its child operations (olo.hindsight_unsettled
    ``cancel``); a consolidation or model request past it → reported overdue, never cancelled
    (Hindsight ends stalled work itself, §5).  A transient polling error leaves it be.
    """
    out = _outcome_counts()
    rows = conn.execute(
        "SELECT operation_id, submitted_at, kind FROM hindsight_operations"
        " WHERE bank_id=? AND status='submitted'", (cfg.bank_id,)).fetchall()
    for op, submitted_at, kind in rows:
        if op.startswith(INTENT_PREFIX):
            op = _resolve_intent(conn, cfg, op, submitted_at, now_dt, now, out)
            if op is None:
                continue
        try:
            reply = cfg.client.get_operation_status(op, bank_id=cfg.bank_id) or {}
            state = reply.get("status")
        except LeaseLost:
            raise
        except Exception as exc:
            if getattr(exc, "status_code", None) != 404:
                continue                     # transient: poll again next run
            reply, state = {}, "not_found"
        if state in _OP_IN_FLIGHT or state == "cancelled":
            if state != "cancelled" and now_dt - datetime.fromisoformat(submitted_at) < timedelta(
                    minutes=cfg.limits.operation_timeout_minutes):
                continue
            if state != "cancelled" and kind != "retain":
                continue                     # reported overdue (``overdue``), never cancelled
            if not cancel(cfg.client, cfg.bank_id, op, reply):
                continue                     # not every part cancelled: again next run
            _record_cancelled(out, conn, cfg, op, kind, now,
                              "cancelled on the server" if state == "cancelled" else "timed out")
        elif state == _OP_DONE:
            _record(out, conn, cfg, op, kind, "completed", now)
        elif state == "not_found" and submitted_at >= now:
            continue                         # the run that sent it: a lost reply may be in transit
        elif state == "not_found":
            _record(out, conn, cfg, op, kind, "lost", now, "unknown to server")
        else:
            _record(out, conn, cfg, op, kind, "failed", now, str(state))
    return out


def _resolve_intent(conn, cfg: ProjectionConfig, intent: str, submitted_at: str,
                    now_dt: datetime, now: str, out: dict) -> Optional[str]:
    """The server operation behind a persisted mental-model request whose reply was never
    recorded: the server's ``refresh_mental_model`` operation for the same model, created after
    the intent was written, that olo.db does not know — whatever its status, because a fast
    request may have finished before this poll (polling then settles it).  It is adopted (the
    intent row takes its id).  An operation a budget stop already cancelled and recorded as an
    unrecorded server operation (a budget stop did so before X2) is the same request: the intent takes
    it over, settled as that sweep recorded it (R2).  None found once the request is older than
    ``operation_timeout_minutes``: settled lost — never completed (the owed refresh still
    decides whether the models are fresh).  Returns the adopted id, or None to leave it."""
    row = conn.execute("SELECT detail FROM hindsight_operations WHERE operation_id=?"
                       " AND bank_id=?", (intent, cfg.bank_id)).fetchone()
    words = (row[0] if row and row[0] else "").split(";")[0].split()
    model = words[1] if len(words) >= 2 else ""
    try:
        found = _request_on_server(conn, cfg, model, submitted_at)
    except LeaseLost:
        raise
    except Exception:  # health: allow BLE001 -- transient: looked for again next run
        return None
    if found:
        _begin(conn, cfg.lease)
        swept = conn.execute(
            "SELECT status, settled_at, detail FROM hindsight_operations WHERE operation_id=?"
            " AND bank_id=? AND kind='server'", (found, cfg.bank_id)).fetchone()
        if swept is not None:
            conn.execute("DELETE FROM hindsight_operations WHERE operation_id=? AND bank_id=?",
                         (found, cfg.bank_id))
            conn.execute("UPDATE hindsight_operations SET operation_id=?, status=?, settled_at=?,"
                         " detail=? WHERE operation_id=? AND bank_id=?",
                         (found, swept[0], swept[1],
                          f"adopted for {intent} ({model}); {swept[2] or ''}"[:500],
                          intent, cfg.bank_id))
        else:
            conn.execute("UPDATE hindsight_operations SET operation_id=?, detail=?"
                         " WHERE operation_id=? AND bank_id=?",
                         (found, f"adopted for {intent} ({model})", intent, cfg.bank_id))
        conn.execute("UPDATE hindsight_refresh_due SET operations=replace(operations, ?, ?)"
                     " WHERE bank_id=?", (intent, found, cfg.bank_id))
        conn.execute("COMMIT")
        if swept is not None:
            out[_MODEL_OUTCOME.get(swept[0], "mental_model_cancelled")] += 1
            return None                      # settled: nothing left to poll
        return found
    if now_dt - datetime.fromisoformat(submitted_at) >= timedelta(
            minutes=cfg.limits.operation_timeout_minutes):
        _record(out, conn, cfg, intent, "mental_model", "lost", now,
                "no server operation found for the request")
    return None


def _request_on_server(conn, cfg: ProjectionConfig, model: str,
                       submitted_at: str) -> Optional[str]:
    """The newest ``refresh_mental_model`` operation for *model* the server created at or
    after *submitted_at* that olo.db records for no request of its own — unknown, or only
    swept by a budget stop as an unrecorded server operation (Hindsight lists operations
    newest first, each naming its ``mental_model_id``), or None."""
    from olo.hindsight.client import iter_operations
    since = utc_instant(submitted_at)
    if not model or since is None:
        return None
    known = {r[0] for r in conn.execute(
        "SELECT operation_id FROM hindsight_operations WHERE bank_id=? AND kind <> 'server'",
        (cfg.bank_id,))}
    for o in iter_operations(cfg.client, task_type="refresh_mental_model", bank_id=cfg.bank_id):
        created = utc_instant(str(o.get("created_at") or ""))
        if created is None:
            continue
        if created < since:
            return None                      # newest first: the rest are older
        op = str(o.get("id") or o.get("operation_id") or "")
        if op and op not in known and o.get("mental_model_id") == model:
            return op
    return None


def _add(counts: dict[str, int], more: dict[str, int]) -> None:
    for k, v in more.items():
        counts[k] = counts.get(k, 0) + v


def _guard_stops(conn, cfg: ProjectionConfig, window_start: str, now: str, counts: dict) -> bool:
    """True when the usage budget forbids more work.  Nothing is cancelled: work already
    admitted finishes, and nothing new is submitted (§5 Unsettled operations).

    The budget is the business's total (Fable F6): spend is the window's recorded hour
    buckets of every bank of the business (``window_spend``, summed), each bank's refreshed
    from the server first, so it cannot shrink when the server ages trace rows out.  With any
    bank's usage unreadable nothing is submitted.
    """
    from olo.hindsight.budget import StatsUnavailableError
    try:
        _observe_usage(conn, cfg, now)
    except StatsUnavailableError:
        counts["stats_unavailable"] = 1
        return True
    spent = _spent(conn, budget_banks(conn, cfg), window_start)
    counts["window_spend_usd"] = round(spent, 6)
    if spent >= cfg.usage_guard.budget_usd:
        counts["budget_exceeded"] = 1
        return True
    return False


# ── Consolidation ─────────────────────────────────────────────────────────────

#: Tag carried by every prose document with a verified customer, and the only
#: scope consolidation is asked to cover.  Ledger-state and structured signal
#: documents share entity tags with prose, so an entity scope would hand them
#: to the consolidation LLM; this tag never matches them.  It selects
#: candidates only: it is never part of a memory's observation_scopes.
PROSE_SCOPE_TAG = "olo:prose"
#: The tag consolidation is scoped to, per bank role.
_CONSOLIDATION_TAG = {"counterparty": PROSE_SCOPE_TAG, "business": BUSINESS_SCOPE_TAG}


def _submitted(conn, bank_id: str, kind: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM hindsight_operations"
        " WHERE bank_id=? AND kind=? AND status='submitted'", (bank_id, kind)).fetchone()[0]


def _attempts_since_new_prose(conn, bank_id: str) -> int:
    """Consolidations triggered since the newest completed prose retain.

    Reaching the trigger again means prose memories are still pending, so each
    of these attempts — failed, cancelled, lost, or completed without draining
    them (the server reports a skipped job as completed) — was unproductive.
    New prose resets the count, and so does a clear of learned memory (olo.hindsight_derived).
    rowid is insertion order.
    """
    return conn.execute(
        "SELECT COUNT(*) FROM hindsight_operations"
        " WHERE bank_id=? AND kind='consolidation' AND submitted_at > ? AND rowid > COALESCE("
        "   (SELECT MAX(rowid) FROM hindsight_operations WHERE bank_id=? AND kind='retain'"
        "      AND status='completed' AND prose_count > 0), 0)",
        (bank_id, last_clear(conn, bank_id), bank_id)).fetchone()[0]


def _consolidations_in_window(conn, bank_id: str, window_start: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM hindsight_operations"
        " WHERE bank_id=? AND kind='consolidation' AND submitted_at >= ?",
        (bank_id, window_start)).fetchone()[0]


def _server_consolidation(client: Any, bank_id: str) -> Optional[str]:
    """A consolidation of this bank the server is still running, if any (every page)."""
    from olo.hindsight.client import iter_operations
    return next((str(o.get("id") or o.get("operation_id")) for status in ("pending", "processing")
                 for o in iter_operations(client, status=status, bank_id=bank_id)
                 if (o.get("task_type") or o.get("operation_type")) == "consolidation"), None)


def _prose_pending(cfg: ProjectionConfig, counts: dict, key: str = "consolidation_pending") -> Optional[int]:
    """Prose memories the server still has to consolidate (None: unknown)."""
    try:
        pending = cfg.client.count_memories(
            consolidation_state="pending", tags=[_CONSOLIDATION_TAG[cfg.role]],
            bank_id=cfg.bank_id)
        failed = cfg.client.count_memories(
            consolidation_state="failed", tags=[_CONSOLIDATION_TAG[cfg.role]],
            bank_id=cfg.bank_id)
    except LeaseLost:
        raise
    except Exception:
        counts["consolidation_unknown"] = 1
        return None
    counts[key] = pending
    counts["consolidation_failed_memories"] = failed
    return pending


def _record_consolidation(conn, cfg: ProjectionConfig, source: str, op: str, now: str,
                          status: str = "submitted", detail: str = "") -> None:
    _begin(conn, cfg.lease)
    conn.execute(
        "INSERT OR IGNORE INTO hindsight_operations (operation_id, bank_id, source,"
        " submitted_at, doc_count, prose_count, status, settled_at, detail, kind)"
        " VALUES (?,?,?,?,0,0,?,?,?,'consolidation')",
        (op, cfg.bank_id, source, now, status,
         now if status != "submitted" else None, detail or None))
    conn.execute("COMMIT")


def _consolidate(conn, cfg: ProjectionConfig, source: str, window_start: str,
                 now: str, counts: dict) -> None:
    """Trigger one prose-scoped consolidation when the server reports prose
    memories pending consolidation.

    Waits while any retain of the bank is in flight (its facts are not there
    yet) or a consolidation is running — one this database recorded, or one
    the server is running that a crash left unrecorded (adopted, not
    duplicated).  The server's pending count, not a completed retain or a
    completed consolidation operation, decides whether work remains.
    """
    if _submitted(conn, cfg.bank_id, "retain"):
        counts["consolidation_deferred"] = 1
        return
    if unsettled_operations(conn, cfg.bank_id, ("consolidation", "server")):
        counts["consolidation_in_flight"] = 1   # or cancelled, and it may still write (§5)
        return
    if owed_scopes(conn, cfg.bank_id):
        counts["consolidation_held"] = 1        # learned memory is cleared first (§5)
        return
    pending = _prose_pending(cfg, counts)
    if not pending:
        return
    lim = cfg.limits
    if _attempts_since_new_prose(conn, cfg.bank_id) >= lim.max_consolidation_attempts:
        counts["consolidation_retries_exhausted"] = 1
        return
    if _consolidations_in_window(conn, cfg.bank_id, window_start) >= lim.max_consolidations_per_window:
        counts["consolidation_capped"] = 1
        return
    try:
        running = _server_consolidation(cfg.client, cfg.bank_id)
    except LeaseLost:
        raise
    except Exception:
        counts["consolidation_unknown"] = 1
        return
    if running is not None:
        _record_consolidation(conn, cfg, source, running, now, detail="adopted")
        counts["consolidation_in_flight"] = 1
        return
    if _guard_stops(conn, cfg, window_start, now, counts):
        return
    try:
        reply = cfg.client.trigger_consolidation(
            observation_scopes=[[_CONSOLIDATION_TAG[cfg.role]]], bank_id=cfg.bank_id) or {}
        op = str(reply["operation_id"])
    except LeaseLost:
        raise
    except Exception as exc:
        # Recorded as a failed attempt so it counts towards the retry bound.
        _record_consolidation(conn, cfg, source, f"consolidation-not-submitted:{uuid.uuid4()}",
                              now, "failed", f"submit failed: {type(exc).__name__}")
        counts["consolidation_failed"] += 1
        return
    _record_consolidation(conn, cfg, source, op, now)
    counts["consolidation_submitted"] = 1


#: Failed retains of a document since its last operator re-queue (olo.requeue).
_FAILED_SINCE_REQUEUE = (
    "SELECT COUNT(*) FROM hindsight_operation_docs d"
    " JOIN hindsight_operations o ON o.operation_id = d.operation_id"
    " WHERE o.bank_id=? AND d.document_id=?"
    "   AND o.status IN ('failed','cancelled','lost')"
    "   AND COALESCE(o.settled_at, o.submitted_at) > COALESCE((SELECT MAX(r.requeued_at)"
    "       FROM hindsight_requeues r WHERE r.document_id=d.document_id AND r.bank_id=o.bank_id), '')")


def _failed_attempts(conn, bank_id: str, document_id: str) -> int:
    return conn.execute(_FAILED_SINCE_REQUEUE, (bank_id, document_id)).fetchone()[0]


def exhausted_documents(conn, bank_id: str, max_attempts: int) -> list[str]:
    """Not-confirmed documents out of retain attempts (permanent until re-queued)."""
    docs = [r[0] for r in conn.execute(
        "SELECT signal_id FROM hindsight_projection WHERE bank_id=? AND status='failed'",
        (bank_id,))]
    return sorted(d for d in docs if _failed_attempts(conn, bank_id, d) >= max_attempts)


def _is_prose(item: dict) -> bool:
    """A document a model reads: prose at retain, and a business-bank document at
    consolidation.  Both count against the prose caps and trigger consolidation."""
    return item.get("strategy") in (PROSE_STRATEGY, BUSINESS_STRATEGY)


def _enqueue(conn, cfg: ProjectionConfig, source: str, op: str, now: str,
             batch: list[tuple[dict, str]], prose_n: int) -> None:
    """Record a submission (operation, its documents, outbox rows); caller commits."""
    from olo.hindsight_replace import admit
    conn.execute(
        "INSERT INTO hindsight_operations (operation_id, bank_id, source, submitted_at,"
        " doc_count, prose_count, status) VALUES (?,?,?,?,?,?,'submitted')",
        (op, cfg.bank_id, source, now, len(batch), prose_n))
    for item, fp in batch:
        conn.execute("INSERT INTO hindsight_operation_docs VALUES (?,?)",
                     (op, item["document_id"]))
        admit(conn, cfg.bank_id, item["document_id"], fp, op,     # never over another rendering
              retained_scope(item, cfg.role))


# ── Stage ─────────────────────────────────────────────────────────────────────

def run_business_projection(
    conn: sqlite3.Connection,
    source: str,
    cfg: ProjectionConfig,
    clock: Callable[[], datetime],
    *,
    owner: str,
    _fault: Optional[Callable[[str], None]] = None,
) -> dict:
    """Both banks' stages under the business's one projection lease (Fable F1): the
    counterparty bank, then the business bank.  Each counts the other's spend and submissions
    against the business's one budget and caps (F6).  When another holder has the lease the
    run projects nothing and reports ``busy`` — not a failure."""
    from olo.hindsight.lease import ProjectionBusy, projection_lease
    banks = cfg if cfg.business is None else replace(
        cfg, peers=((cfg.business.bank_id, cfg.business.usage_guard),))
    try:
        with projection_lease(conn, owner, clock=clock) as lease:
            counts = run_projection_stage(conn, source, banks, clock, lease=lease, _fault=_fault)
            if cfg.business is not None:
                business = replace(cfg.business, peers=((cfg.bank_id, cfg.usage_guard),))
                _record_enforced_config(conn, business.enforced_config, format_utc(clock()),
                                        lease)
                counts["business_bank"] = run_projection_stage(
                    conn, source, business, clock, lease=lease, _fault=_fault)
            return counts
    except ProjectionBusy as exc:
        return {"busy": 1, "busy_holder": str(exc)[:200]}


def _record_enforced_config(conn, path: Optional[Path], now: str, lease: Any = None) -> None:
    """Record which executor configuration the scheduled business projection renders (''
    for none), so manual reconciliation uses the same one (F7)."""
    value = str(Path(path).resolve()) if path is not None else ""
    row = conn.execute("SELECT value FROM projection_settings WHERE name='enforced_config'"
                       ).fetchone()
    if row is None or row[0] != value:
        _begin(conn, lease)
        conn.execute("INSERT INTO projection_settings (name, value, set_at) VALUES"
                     " ('enforced_config', ?, ?) ON CONFLICT(name) DO UPDATE SET"
                     " value=excluded.value, set_at=excluded.set_at", (value, now))
        conn.execute("COMMIT")


def run_projection_stage(
    conn: sqlite3.Connection,
    source: str,
    cfg: ProjectionConfig,
    clock: Callable[[], datetime],
    *,
    lease: Any = None,
    _fault: Optional[Callable[[str], None]] = None,
) -> dict[str, int]:
    """Bring Hindsight in line with olo.db for *source*, within budget.

    Order: bank binding check → bank preparation (nothing is submitted to a
    bank that is not prepared) → settle submitted operations → persisted
    budget window → diff desired documents against the outbox → submit in
    batches while the run/window document caps and the usage guard allow →
    settle → consolidation when the server reports pending memories.
    Idempotent and resumable; never resubmits an in-flight document.
    """
    from olo.hindsight.budget import StatsUnavailableError

    now_dt = clock()
    now = format_utc(now_dt)
    if lease is not None:
        # Every Hindsight call renews the business's lease first: a holder whose lease expired
        # or was taken stops before its next call (olo.hindsight.lease, Fable F1).
        from olo.hindsight.lease import FencedClient
        cfg = replace(cfg, client=FencedClient(cfg.client, lease), lease=lease)
    # The run's caps count what this lease's holder submitted to either bank: operations
    # recorded after the mark taken when the lease was acquired (none for a bare stage run).
    run_mark = lease.ops_mark if lease is not None else None
    bind_bank(conn, cfg.bank_id, now, cfg.role, lease=lease)
    counts: dict[str, Any] = {
        "submitted": 0, "unchanged": 0, "deferred": 0, "retries_exhausted": 0,
        "budget_exceeded": 0, "stats_unavailable": 0, "bank_unprepared": 0,
        "unregistered_strategy": 0, "consolidation_submitted": 0, "retired": 0,
        "refused": 0, **_outcome_counts()}
    try:
        if cfg.role == "business":
            chosen = business_bank(conn, enforced_config=cfg.enforced_config)
            _record_holds(conn, chosen, now, counts, lease)
            desired = bank_wide = chosen.items
        else:
            # This source's documents are scheduled here; what the bank should hold is every
            # source's (another source's run schedules its own), and only that decides what is
            # retired, what a clear waits for and what withholds learned memory (§5).
            desired = desired_documents(conn, source, await_commitment=cfg.await_commitment)
            bank_wide = desired_all(conn, cfg.role, await_commitment=cfg.await_commitment)
    except BusinessBankRefused as exc:
        counts["refused"] = 1                # systemic: nothing submitted or retired
        counts["refused_reason"] = f"{type(exc).__name__}: {exc}"[:300]
        return counts
    _add(counts, _poll_in_flight(conn, cfg, now_dt, now))
    try:
        counts["bank_prepared"] = prepare_bank(cfg.client, cfg.bank_id, cfg.role)
    except BankNotPrepared as exc:
        counts["bank_unprepared"] = 1        # fail closed: nothing submitted
        counts["bank_unprepared_reason"] = str(exc)[:200]
        return counts
    _reconcile(conn, cfg, now_dt, now, counts)
    rendering = {i["document_id"]: _fingerprint(i) for i in bank_wide}
    _retire(conn, cfg, set(rendering), now, counts)

    def deleting(doc: str, basis: Optional[str]) -> bool:
        """A replacement or retirement of *doc* this stage still owes (§5 Derived
        invalidation): a document neither desired nor retirable is never deleted, so it never
        holds the clear back (recall withholds its scope: olo.hindsight_derived)."""
        if doc in rendering:
            return basis != rendering[doc]
        return _retirable(conn, cfg.role, doc)
    discharge(conn, cfg, now, counts, deleting)   # learned memory cleared once deletions are

    try:
        window_start = _window(conn, cfg, now_dt, now)
    except StatsUnavailableError:
        counts["stats_unavailable"] = 1      # fail closed: nothing submitted
        return counts

    if cfg.role == "business":
        from olo.memory.mental_models import ensure_mental_models
        # Creating or correcting a model runs Hindsight's model: it passes the usage guard and
        # is accounted as an operation like any other (F6).
        counts["mental_models"] = ensure_mental_models(
            cfg.client, cfg.bank_id, ops=_ModelOps(conn, cfg, source, now),
            allowed=lambda: not _guard_stops(conn, cfg, window_start, now, counts))
        _refresh_owed(conn, cfg, source, window_start, now, counts)
        _model_health(counts)

    todo = _changed_documents(conn, cfg, desired, counts)
    stopped = _submit(conn, cfg, source, todo, window_start, run_mark, now, counts, _fault)
    _add(counts, _poll_in_flight(conn, cfg, now_dt, now))
    discharge(conn, cfg, now, counts, deleting)   # done and consolidations settled (§5)
    kept = withholding(conn, cfg.bank_id, lambda d: d not in rendering
                       and not _retirable(conn, cfg.role, d))
    if kept:
        counts["learned_withheld_documents"] = kept[:20]   # health names them (§5)
    late = overdue(conn, cfg.bank_id, now_dt, cfg.limits.operation_timeout_minutes)
    if late:
        counts["operations_overdue"] = len(late)
    if stopped:
        return counts
    # Over budget, nothing new starts; work already admitted finishes (§5).
    in_flight = sum(_submitted(conn, cfg.bank_id, k) for k in ("retain", "consolidation",
                                                               "mental_model"))
    if in_flight and _guard_stops(conn, cfg, window_start, now, counts):
        return counts
    _consolidate(conn, cfg, source, window_start, now, counts)
    if counts["consolidation_submitted"]:
        settled = _poll_in_flight(conn, cfg, now_dt, now)
        _add(counts, settled)
        if settled["consolidation_completed"]:
            # Completed is not proof: re-read what the server still has pending.
            _prose_pending(cfg, counts, "consolidation_pending_after")
    return counts


def _reconcile(conn, cfg: ProjectionConfig, now_dt: datetime, now: str, counts: dict) -> None:
    """Notice a lost bank or a restarted server and correct the outbox.

    A bank the preparation just had to create while olo.db holds confirmed
    documents for it was lost: every one is marked missing and resubmitted
    (within the usual caps).  Otherwise the bank is reconciled in full when
    one is due (``reconcile_every_hours``, or a restart recorded by the
    supervisor since the last reconciliation).  Reconciliation reads only.
    """
    from olo.hindsight_reconcile import last_reconciliation, mark_bank_lost, reconcile_bank
    confirmed = conn.execute(
        "SELECT COUNT(*) FROM hindsight_projection WHERE bank_id=? AND status='confirmed'",
        (cfg.bank_id,)).fetchone()[0]
    if counts.get("bank_prepared") == "created" and confirmed:
        counts["bank_recreated"] = mark_bank_lost(conn, cfg.bank_id, now, "bank_recreated",
                                                  await_commitment=cfg.await_commitment,
                                                  enforced_config=cfg.enforced_config,
                                                  lease=cfg.lease)
        return
    last = last_reconciliation(conn, cfg.bank_id)
    restarted = _restart_since(conn, cfg.bank_id, last["at"] if last else None)
    due = (last is None or now_dt - datetime.fromisoformat(last["at"])
           >= timedelta(hours=cfg.limits.reconcile_every_hours))
    tracked = conn.execute("SELECT COUNT(*) FROM hindsight_projection WHERE bank_id=?",
                           (cfg.bank_id,)).fetchone()[0]
    if not (tracked and (due or restarted)):
        return
    try:
        report = reconcile_bank(conn, cfg.client, cfg.bank_id, now,
                                trigger="restart" if restarted else "scheduled",
                                await_commitment=cfg.await_commitment,
                                enforced_config=cfg.enforced_config, lease=cfg.lease)
    except LeaseLost:
        raise
    except Exception as exc:  # health: allow BLE001 -- reported in health; projection continues; logged with traceback
        _log.warning("bank %s reconciliation failed", cfg.bank_id, exc_info=True)
        counts["reconcile_failed"] = 1
        counts["reconcile_failed_reason"] = f"{type(exc).__name__}: {exc}"[:200]
        return
    if report.bank_missing:
        counts["bank_recreated"] = mark_bank_lost(conn, cfg.bank_id, now, "bank_missing",
                                                  await_commitment=cfg.await_commitment,
                                                  enforced_config=cfg.enforced_config,
                                                  lease=cfg.lease)
        return
    for key in ("missing", "drifted", "present_unconfirmed", "unexpected"):
        counts[f"reconcile_{key}"] = len(getattr(report, key))


def _restart_since(conn, bank_id: str, since: Optional[str]) -> bool:
    """A Hindsight restart (olo.hindsight_service) after *since*."""
    try:
        row = conn.execute(
            "SELECT MAX(at) FROM hindsight_service_events WHERE event IN ('started','restarted')"
        ).fetchone()
    except sqlite3.OperationalError:
        return False
    return bool(row and row[0] and (since is None or row[0] > since))


def _retire(conn, cfg: ProjectionConfig, desired: set[str], now: str, counts: dict) -> None:
    """Delete from the bank each document olo.db no longer wants, so it and the observations
    citing it are no longer recallable: a document of RETIRED_PREFIXES Olo projected (tracked
    in the outbox, not in flight) that is not desired — a retracted, rescoped or held fact, a
    version moved to legacy storage, an outcome document under an identifier Olo no longer
    uses — and each document reconciliation found the bank holding unwanted
    (``hindsight_pending_retirements``).  A row goes only after its delete succeeds (a missing
    document counts as deleted), so a failure or a crash retries next run.  Each deletion from
    the business bank records, in the same transaction, that its mental models must be
    refreshed (``hindsight_refresh_due``): deleting a document is not refreshing what was
    derived from it."""
    from olo.hindsight.client import HindsightAPIError
    waiting = unsettled_retains(conn, cfg.bank_id)
    in_flight = {r[0] for r in conn.execute(
        "SELECT d.document_id FROM hindsight_operation_docs d"
        " JOIN hindsight_operations o ON o.operation_id = d.operation_id"
        " WHERE o.bank_id=? AND o.status='submitted'", (cfg.bank_id,))}
    tracked = {r[0]: "tracked" for r in conn.execute(
        "SELECT signal_id FROM hindsight_projection WHERE bank_id=? ORDER BY signal_id",
        (cfg.bank_id,)) if _retirable(conn, cfg.role, r[0])}
    pending = {r[0]: "open" if r[1] == OPEN else "pending" for r in conn.execute(
        "SELECT document_id, reason FROM hindsight_pending_retirements WHERE bank_id=?",
        (cfg.bank_id,))}
    for doc, why in sorted({**tracked, **pending}.items()):
        if doc in desired or doc in in_flight:
            if why != "tracked" and doc in desired:
                _begin(conn, cfg.lease)
                conn.execute("DELETE FROM hindsight_pending_retirements WHERE bank_id=?"
                             " AND document_id=?", (cfg.bank_id, doc))
                conn.execute("COMMIT")
            continue
        if hold_open(conn, cfg, doc, why == "open", waiting, now, counts):
            continue                         # an unsettled retain may still write it (§5)
        _begin(conn, cfg.lease)              # owed before the deletion is sent (§5)
        owe_invalidation(conn, cfg.bank_id, row_scope(conn, cfg.bank_id, doc)
                         if cfg.role == "counterparty" else "*", now, f"retired {doc}")
        conn.execute("COMMIT")
        try:
            cfg.client.delete_document(doc, bank_id=cfg.bank_id)
        except HindsightAPIError as exc:
            if exc.status_code != 404:
                counts["retire_failed"] = counts.get("retire_failed", 0) + 1
                continue
        except LeaseLost:
            raise
        except Exception:  # health: allow BLE001 -- counted; the next run retries the delete
            counts["retire_failed"] = counts.get("retire_failed", 0) + 1
            continue
        _begin(conn, cfg.lease)
        conn.execute("DELETE FROM hindsight_projection WHERE bank_id=? AND signal_id=?",
                     (cfg.bank_id, doc))
        conn.execute("DELETE FROM hindsight_pending_retirements WHERE bank_id=?"
                     " AND document_id=?", (cfg.bank_id, doc))
        conn.execute("INSERT OR IGNORE INTO hindsight_retirements (document_id, bank_id,"
                     " retired_at) VALUES (?,?,?)", (doc, cfg.bank_id, now))
        if cfg.role == "business":
            from olo.hindsight_replace import owe_refresh
            owe_refresh(conn, cfg.bank_id, now, f"retired {doc}")
        conn.execute("COMMIT")
        counts["retired"] += 1
    if cfg.role == "business":
        # Deletions still owed (a failed delete retries next run): the bank is not healthy
        # until they are done (F7).
        counts["retire_pending"] = conn.execute(
            "SELECT COUNT(*) FROM hindsight_pending_retirements WHERE bank_id=?",
            (cfg.bank_id,)).fetchone()[0]


def _retirable(conn, role: str, doc: str) -> bool:
    """A tracked document ``_retire`` deletes once olo.db no longer wants it.  A commitment
    merely unsettled (a replay is owed, C19.3) is not projected for now, not unwanted: its
    document is kept, and recall excludes it until it is projected again."""
    if role == "counterparty" and doc.startswith("bc:"):
        from olo.memory.business_commitments import RETRACTED, current_commitment
        found = current_commitment(conn, doc[len("bc:"):])
        return found is None or found.status == RETRACTED
    return doc.startswith(RETIRED_PREFIXES[role]) or (
        role == "counterparty" and _obsolete_signal_document(conn, doc))


def _obsolete_signal_document(conn, doc: str) -> bool:
    """A signal document under an identifier that names no stored signal canonically: one
    projected before signals were named by source and external id (``sig:<external id>``),
    retired so it is not recallable under an identifier no reader can verify (F8); one its
    signal's participant set no longer matches (decision A: olo.participants); or one, single or
    a participant's copy, whose signal's commitment outcome is recorded as superseded: another
    document is authoritative (§5).  A signal merely unreadable or unsettled for now is not
    obsolete: its document is kept, and withholds its scope's learned memory until current."""
    from olo.store import signal_by_handle
    if doc.startswith("sig:") and signal_by_handle(conn, doc) is None:
        return True
    if superseded_document(conn, doc):
        return True
    _, handle = owner_of_document(doc)
    row = signal_by_handle(conn, handle) if handle.startswith("sig:") else None
    if row is not None and row[3] in METADATA_KINDS and not projected(
            conn, row[1], row[2], row[3]):
        return True                    # a switched message's metadata (olo.canonical, R13)
    outcome = row and conn.execute(
        "SELECT commitment_outcome FROM signal_resolution WHERE source=? AND signal_id=?",
        (row[1], row[2])).fetchone()
    return bool(outcome) and outcome[0] == "superseded"


def _record_holds(conn, chosen: BusinessSet, now: str, counts: dict, lease: Any = None) -> None:
    """Replace the business bank's held documents with this run's (health reports them)."""
    _begin(conn, lease)
    since = {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT document_id, version, held_at FROM business_bank_holds")}
    conn.execute("DELETE FROM business_bank_holds")
    for h in chosen.held:
        before = since.get(h.document_id)
        at = before[1] if before and before[0] == h.version else now
        conn.execute("INSERT INTO business_bank_holds (document_id, version, reason, held_at)"
                     " VALUES (?,?,?,?)", (h.document_id, h.version, h.reason, at))
    conn.execute("COMMIT")
    counts["held"] = len(chosen.held)
    if chosen.held:
        counts["held_documents"] = [f"{h.document_id} v{h.version}: {h.reason}"
                                    for h in chosen.held][:20]


_OP_WAITING = ("pending", "processing", "running", "queued")


class _ModelOps:
    """The operation accounting of mental-model requests (olo.memory.mental_models.Operations;
    F6).  The intent is a submitted ``mental_model`` operation (``intent:<uuid>``) before the
    request is sent; the server's operation id replaces it when the reply names one, so polling,
    timeout and cancellation cover it.  A request the server answered with an HTTP error is a
    failed operation; one whose outcome is unknown (no answer: the reply was lost) stays
    submitted, and polling
    adopts the server's operation for it or settles it lost (``_resolve_intent``)."""

    def __init__(self, conn, cfg: ProjectionConfig, source: str, now: str) -> None:
        self.conn, self.cfg, self.source, self.now = conn, cfg, source, now
        self._model_of: dict[str, str] = {}
        #: model id -> intent of a request sent whose reply was lost (outcome unknown).
        self.unknown: dict[str, str] = {}

    def intent(self, model_id: str, action: str) -> str:
        op = f"{INTENT_PREFIX}{uuid.uuid4()}"
        self._model_of[op] = model_id
        _begin(self.conn, self.cfg.lease)
        self.conn.execute(
            "INSERT INTO hindsight_operations (operation_id, bank_id, source, submitted_at,"
            " doc_count, prose_count, status, detail, kind)"
            " VALUES (?,?,?,?,0,0,'submitted',?,'mental_model')",
            (op, self.cfg.bank_id, self.source, self.now, f"{action} {model_id}"))
        self.conn.execute("COMMIT")
        return op

    def sent(self, intent: str, reply: dict) -> Optional[str]:
        op = reply.get("operation_id")
        if not op:
            _settle(self.conn, self.cfg, intent, "completed", self.now,
                    "the server named no operation")
            return None
        _begin(self.conn, self.cfg.lease)
        known = self.conn.execute("SELECT 1 FROM hindsight_operations WHERE operation_id=?",
                                  (str(op),)).fetchone()
        if known:
            self.conn.execute("DELETE FROM hindsight_operations WHERE operation_id=?", (intent,))
        else:
            self.conn.execute("UPDATE hindsight_operations SET operation_id=? WHERE"
                              " operation_id=?", (str(op), intent))
        self.conn.execute("COMMIT")
        return str(op)

    def failed(self, intent: str, exc: BaseException) -> None:
        if isinstance(exc, LeaseLost):
            # The fence refused the request before it was sent, and the lease is another
            # holder's now: nothing is recorded (the successor owns the bookkeeping).  The
            # intent was written while the lease was held, a moment before (``intent``).
            return
        if refused(exc):
            # The server refused the request: it was not taken.  Any other outcome (no answer,
            # a lost reply, a server error) is unknown.
            _settle(self.conn, self.cfg, intent, "failed", self.now, refusal(exc))
        else:
            self.unknown[self._model_of[intent]] = intent
            # Appended: the request ("<action> <model id>") is how polling finds its operation.
            _begin(self.conn, self.cfg.lease)
            self.conn.execute(
                "UPDATE hindsight_operations SET detail=substr(detail || ?, 1, 500)"
                " WHERE operation_id=? AND bank_id=?",
                (f"; outcome unknown ({type(exc).__name__}); polling looks for it", intent,
                 self.cfg.bank_id))
            self.conn.execute("COMMIT")


def _model_health(counts: dict) -> None:
    """Degraded mental-model work, as counters health reads (D2): a model Hindsight could not
    serve, and an owed refresh the per-window cap holds back."""
    states = counts.get("mental_models") or {}
    unavailable = sum(1 for v in states.values() if str(v).startswith("unavailable"))
    unavailable += sum(1 for v in (counts.get("mental_models_refreshed") or {}).values()
                       if str(v).startswith("unavailable"))
    if unavailable:
        counts["mental_models_unavailable"] = unavailable
    if counts.get("mental_models_refresh") == "capped":
        counts["mental_models_refresh_capped"] = 1


def _refresh_owed(conn, cfg: ProjectionConfig, source: str, window_start: str, now: str,
                  counts: dict) -> None:
    """Settle a mental-model refresh this bank owes (``hindsight_refresh_due``).

    Owed until a refresh Olo requested after the latest deletion has completed for every model
    and each model reports content refreshed since that request — a refresh begun before the
    deletion never settles it.  Until then a refresh is requested while none is running (a
    request is given ``operation_timeout_minutes``), at most ``max_consolidations_per_window``
    times a window and only while the usage budget allows.  The requirement survives every
    failure, stop and restart: only this check clears it."""
    from olo.memory.mental_models import refresh_mental_models, refreshed_since, utc_instant
    row = conn.execute("SELECT since, requested_at, operations FROM hindsight_refresh_due"
                       " WHERE bank_id=?", (cfg.bank_id,)).fetchone()
    if row is None:
        return
    since, requested_at, operations = row
    counts["mental_models_refresh"] = "owed"
    ops = json.loads(operations) if operations else {}
    if requested_at is not None and utc_instant(requested_at) >= utc_instant(since) and ops:
        states = {}
        for model, op in ops.items():
            if op and op.startswith(INTENT_PREFIX):
                # A request whose reply was lost, not adopted yet: still in flight, or lost.
                row = conn.execute("SELECT status FROM hindsight_operations WHERE"
                                   " operation_id=? AND bank_id=?", (op, cfg.bank_id)).fetchone()
                states[model] = "pending" if row and row[0] == "submitted" else "lost"
                continue
            try:
                states[model] = (str((cfg.client.get_operation_status(
                    op, bank_id=cfg.bank_id) or {}).get("status")) if op else "completed")
            except LeaseLost:
                raise
            except Exception:  # health: allow BLE001 -- unknown: asked again below
                states[model] = "unknown"
        generated = refreshed_since(cfg.client, cfg.bank_id, requested_at)
        none_may_overwrite = not unsettled_operations(conn, cfg.bank_id, ("mental_model", "server"))
        if all(s == _OP_DONE for s in states.values()) and all(generated.values()) and none_may_overwrite:
            _begin(conn, cfg.lease)
            conn.execute("DELETE FROM hindsight_refresh_due WHERE bank_id=? AND since=?",
                         (cfg.bank_id, since))
            conn.execute("COMMIT")
            counts["mental_models_refresh"] = "done"
            return
        waiting = any(s in _OP_WAITING for s in states.values()) or (
            all(s == _OP_DONE for s in states.values()) and not all(generated.values()))
        fresh = (datetime.fromisoformat(now) - datetime.fromisoformat(requested_at)
                 < timedelta(minutes=cfg.limits.operation_timeout_minutes))
        if waiting and fresh:
            counts["mental_models_refresh"] = "requested"
            return
    if unsettled_operations(conn, cfg.bank_id, ("mental_model", "server")) or open_retirements(
            conn, cfg.bank_id) or owed_scopes(conn, cfg.bank_id):
        # A model request in flight or cancelled (a refresh has no checkpoint) is never joined by
        # a second it could overwrite (F6, §5); a retirement held open owes its refresh until final;
        # and models are refreshed only after the bank's learned memory is cleared (§5).
        counts["mental_models_refresh"] = "waiting"
        return
    made = conn.execute("SELECT COUNT(*) FROM hindsight_refresh_requests WHERE bank_id=?"
                        " AND requested_at >= ?", (cfg.bank_id, window_start)).fetchone()[0]
    if made >= cfg.limits.max_consolidations_per_window:
        counts["mental_models_refresh"] = "capped"
        return
    if _guard_stops(conn, cfg, window_start, now, counts):
        return
    model_ops = _ModelOps(conn, cfg, source, now)
    report = refresh_mental_models(cfg.client, cfg.bank_id, ops=model_ops)
    counts["mental_models_refreshed"] = {
        m: ("sent, reply lost" if m in model_ops.unknown else f"unavailable: {r['error']}")
        if r["error"] else "refresh_requested" for m, r in report.items()}
    # A request whose reply was lost was made: its intent stands for it until polling adopts
    # the server's operation (``_resolve_intent``), so it settles what is owed, not a second
    # request.  Only a request the server refused, or one never sent, is a failure.
    failed = {m: r["error"] for m, r in report.items()
              if r["error"] and m not in model_ops.unknown}
    _begin(conn, cfg.lease)
    conn.execute("INSERT INTO hindsight_refresh_requests (bank_id, requested_at, result)"
                 " VALUES (?,?,?)", (cfg.bank_id, now, json.dumps(report, sort_keys=True)))
    conn.execute(
        "UPDATE hindsight_refresh_due SET requested_at=?, operations=?, requests=requests+1,"
        " last_error=? WHERE bank_id=?",
        (None if failed else now,
         None if failed else json.dumps({m: r["operation_id"] or model_ops.unknown.get(m)
                                         for m, r in report.items()}),
         json.dumps(failed) if failed else None, cfg.bank_id))
    conn.execute("COMMIT")


def _changed_documents(conn, cfg: ProjectionConfig, desired: list[dict],
                       counts: dict) -> list[tuple[dict, str]]:
    """Desired documents that are neither in flight, confirmed unchanged,
    nor out of retry attempts."""
    in_flight = {r[0] for r in conn.execute(
        "SELECT d.document_id FROM hindsight_operation_docs d"
        " JOIN hindsight_operations o ON o.operation_id = d.operation_id"
        " WHERE o.bank_id=? AND o.status='submitted'", (cfg.bank_id,))}
    existing = {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT signal_id, content_sha256, status FROM hindsight_projection WHERE bank_id=?",
        (cfg.bank_id,))}
    registered = olo_strategies(cfg.role)
    todo: list[tuple[dict, str]] = []
    for item in desired:
        if item.get("strategy") not in registered:
            # Fail closed: Hindsight would silently fall back to its default.
            counts["unregistered_strategy"] += 1
            continue
        doc, fp = item["document_id"], _fingerprint(item)
        prior = existing.get(doc)
        if doc in in_flight or (prior is not None and prior == (fp, "confirmed")):
            counts["unchanged"] += 1
            continue
        if _failed_attempts(conn, cfg.bank_id, doc) >= cfg.limits.max_attempts_per_doc:
            counts["retries_exhausted"] += 1
            continue
        todo.append((item, fp))
    return todo


def _next_batch(queue, cfg: ProjectionConfig, used: list[int]):
    """Split *queue* into (batch, rest) within batch size and run/window caps.
    ``used`` = [run_docs, run_prose, win_docs, win_prose].

    A batch holds one retain strategy: Hindsight 1.2.1 rejects a retain with
    an operation_id whose items resolve to more than one strategy (HTTP 400).
    """
    lim = cfg.limits
    run_docs, run_prose, win_docs, win_prose = used
    strategy = queue[0][0].get("strategy") if queue else None
    batch: list[tuple[dict, str]] = []
    rest: list[tuple[dict, str]] = []
    for item, fp in queue:
        fits = (item.get("strategy") == strategy
                and len(batch) < cfg.batch_size
                and run_docs + len(batch) < lim.max_docs_per_run
                and win_docs + len(batch) < lim.max_docs_per_window)
        if fits and _is_prose(item):
            p = sum(1 for i, _ in batch if _is_prose(i))
            fits = (run_prose + p < lim.max_prose_docs_per_run
                    and win_prose + p < lim.max_prose_docs_per_window)
        (batch if fits else rest).append((item, fp))
    return batch, rest


def _submit(conn, cfg: ProjectionConfig, source: str, todo, window_start: str,
            run_mark: Optional[int], now: str, counts: dict, _fault) -> bool:
    """Submit *todo* in batches; True when the usage guard stopped the run.  The run and window
    caps count what every bank of the business submitted (Fable F6)."""
    from olo.hindsight_replace import ready
    banks = budget_banks(conn, cfg)
    run_docs, run_prose = (0, 0) if run_mark is None else _usage_after(conn, banks, run_mark)
    win_docs, win_prose = _usage_since(conn, banks, window_start)
    used = [run_docs, run_prose, win_docs, win_prose]
    queue = list(todo)
    stopped = False
    while queue:
        if _guard_stops(conn, cfg, window_start, now, counts):
            stopped = True
            break
        batch, rest = _next_batch(queue, cfg, used)
        if not batch:
            break
        # Delete-then-retain (§5 Replacement): the guard and caps above admitted this batch.
        batch, queue = ready(conn, cfg, batch, now, counts), rest
        if not batch:
            continue
        prose_n = sum(1 for i, _ in batch if _is_prose(i))
        # A fresh id per submission: the outbox, not the id, prevents
        # duplicate submissions, and a retry must never collide with the
        # failed operation it replaces.
        op = str(uuid.uuid4())
        _begin(conn, cfg.lease)
        try:
            _enqueue(conn, cfg, source, op, now, batch, prose_n)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        used = [used[0] + len(batch), used[1] + prose_n,
                used[2] + len(batch), used[3] + prose_n]
        if _fault:
            _fault("after_projection_enqueue")
        try:
            cfg.client.retain([i for i, _ in batch], operation_id=op,
                              async_=True, bank_id=cfg.bank_id)
            counts["submitted"] += len(batch)
        except LeaseLost:
            raise
        except Exception as exc:
            if refused(exc):                 # never accepted: settled
                counts["failed"] += _settle(conn, cfg, op, "failed", now, refusal(exc))
            else:                            # outcome unknown: polled until settled (§5)
                _note(conn, cfg, op, f"outcome unknown ({type(exc).__name__}): polled")
    counts["deferred"] = len(queue)
    return stopped
