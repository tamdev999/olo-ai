"""olo/ledger.py — Deterministic commitment ledger (core).

Tracks delivery orders and meeting slots as append-only versioned records.

Design constraints:
  - Append-only: once written, versions are never modified or deleted.
  - Current state = latest *confirmed* version (D1 fix): a customer's
    pending proposal never overwrites the confirmed date.  Proposals are
    tracked separately and returned by get_pending_proposal().
  - Non-commit actions with no matching commitment are refused (D2 fix):
    a confirm_change, reaffirm, request_change or cancel whose key names no
    recorded commitment returns INVALID and writes nothing; it never forks a
    new record.
  - Deterministic: same event sequence → identical database state.
  - Business isolation: event_type is a first-class key; delivery ≠ meeting.
  - Customer isolation: contact_id must be a canonical cid_... identifier.
  - An event names its commitment by key (business key, or a provider key
    and its aliases); nothing is inferred from a date or a thread.  An event
    that names no recorded commitment is refused, unless it is a 'commit',
    which creates one.  Nothing is queued for a person.

Provider records (a calendar event: a provider key, PROVIDER_KEY_PREFIX).  A
record's identity is its provider key alone: one record per key, enforced by
the unique index ``uk_provider_record``.  The counterparty is a versioned
attribute: every version carries the counterparty (``commitment_versions.
contact_id``) it was recorded for, and ``commitments.contact_id`` is the
record's current one ('' when the provider names none).  A change of verified
counterparty is one new version written by ``reassign`` (action 'reassign',
actor 'provider'), which states the new counterparty and changes nothing
else: it never merges or edits contacts, aliases stay with the record, and
earlier versions keep the counterparty they had.  The record's version
increases, so anything based on the earlier version is stale.  A 'reassign'
version is history: the state readers below skip it.

Actor roles and actions:
  actor_role: 'business' | 'customer'
  action:     'commit'          — original commitment (may create; business)
              'reaffirm'        — business restates existing date (must match)
              'request_change'  — customer proposes a new date (must match)
              'confirm_change'  — business confirms a customer's request (must match)
              'cancel'          — commitment cancelled (must match)

Cancellation contract: a cancel carries the cancelled date in
prior_confirmed_date and null confirmed_date/proposed_date (see
cancellation_field_error).  A business cancel is confirmed: the commitment's
status becomes 'cancelled' with no current scheduled date, while its history
is preserved.  A customer cancel is a pending request (is_confirmed=0); the
status stays 'scheduled' until the business confirms.  A later confirmed
business version that matches the commitment (e.g. a recommit with the same
business_key) restores status 'scheduled'.  The one exception is a provider
record (a calendar event, PROVIDER_SOURCE_KINDS) cancelled by its customer
organiser: the event no longer exists, so that cancellation is confirmed and
attributed to the customer.

Withdrawn acceptance (calendar).  A customer-organised calendar event whose
business acceptance Google withdrew (the customer changed it, and the
business's response is no longer 'accepted') is recorded as a pending
customer request_change from the calendar (source_kind in
PROVIDER_SOURCE_KINDS), carrying the event's current slot.  While such a
request postdates the latest confirmed version, the last confirmed slot is
history, not an appointment: get_current_state reports
'reschedule_pending' (a different slot) or 'reacceptance_pending' (the same
slot), with no scheduled date.  A pending request from email never
withdraws anything: the confirmed slot stays in force.

Only 'commit' may create a new commitment record.  All other actions require
their key to name an existing commitment.
"""
from __future__ import annotations

import datetime as _dt
import re
import sqlite3
import uuid
from dataclasses import dataclass
from enum import Enum
from typing import Optional

# ── Supported event types ─────────────────────────────────────────────────────

SUPPORTED_EVENT_TYPES: frozenset[str] = frozenset({"delivery", "meeting"})
ACTOR_ROLES:           frozenset[str] = frozenset({"business", "customer"})
ACTIONS:               frozenset[str] = frozenset({
    "commit", "reaffirm", "request_change", "confirm_change", "cancel",
})

#: The version ``reassign`` writes: a provider record's counterparty changed.  Not a
#: LedgerEvent action (it changes no state); written by ``reassign`` only, as the provider's.
REASSIGN_ACTION: str = "reassign"
PROVIDER_ACTOR: str = "provider"

#: Only 'commit' creates a new commitment record when no match is found.
CREATE_ACTIONS: frozenset[str] = frozenset({"commit"})

#: Actions that produce a binding confirmed state (is_confirmed = 1).
CONFIRMED_ACTIONS: frozenset[str] = frozenset({
    "commit", "reaffirm", "confirm_change", "cancel",
})

#: Cross-field actor/action rules.
#: A customer may only request a change or cancel.
#: A business may commit, reaffirm, confirm a change, or cancel.
#: These rules are enforced in _validate() so invalid combinations return INVALID.
#:
#: S3 customer-cancel fix (applied in _write_version):
#: ``customer + cancel`` produces is_confirmed=0 (a proposal awaiting business
#: confirmation), NOT is_confirmed=1.  Only ``business + cancel`` produces a
#: confirmed cancellation.  This isolates the fix to the version-write path
#: without touching the validation rules or the action schema.
ACTOR_ACTION_ALLOWED: dict[str, frozenset[str]] = {
    "business": frozenset({"commit", "reaffirm", "confirm_change", "cancel"}),
    "customer": frozenset({"request_change", "cancel"}),  # cancel→is_confirmed=0 (S3 fix)
}

#: Cancellation date contract (S4 C1–C4), enforced by the ledger (_validate):
#:   * the cancelled date goes in ``prior_confirmed_date`` (YYYY-MM-DD);
#:   * ``confirmed_date`` and ``proposed_date`` must be null — a cancellation
#:     neither confirms nor proposes a date.
#: Violations are rejected, never remapped to another field.
CANCEL_ACTION: str = "cancel"
CANCEL_NULL_FIELDS: tuple[str, ...] = ("confirmed_date", "proposed_date")

#: Commitment status values reported by get_current_state().
STATUS_SCHEDULED: str = "scheduled"
STATUS_CANCELLED: str = "cancelled"
#: The calendar event moved to another slot and the business has not accepted it.
STATUS_RESCHEDULE_PENDING: str = "reschedule_pending"
#: The calendar event's slot is unchanged but its acceptance was withdrawn.
STATUS_REACCEPTANCE_PENDING: str = "reacceptance_pending"
#: Statuses whose last confirmed slot is not in force (no scheduled date).
WITHDRAWN_STATUSES: frozenset[str] = frozenset({STATUS_RESCHEDULE_PENDING,
                                                STATUS_REACCEPTANCE_PENDING})

#: Actions that assert a binding date and therefore require a valid
#: confirmed_date (S1–S4 hardening, L6).
DATED_ACTIONS: frozenset[str] = frozenset({"commit", "reaffirm", "confirm_change"})

#: Date fields carried by a LedgerEvent; each must be None or a valid date.
DATE_FIELDS: tuple[str, ...] = ("confirmed_date", "proposed_date", "prior_confirmed_date")

#: Business keys minted from a provider's own record identity (a Google
#: Calendar event id: ``gcal:<calendar_id>:<event_id>``), never from model
#: output.  Such a commitment IS that record: it is matched by its exact key
#: only and never claimed through dates or threads, so two calendar events
#: on the same day stay two commitments.
PROVIDER_KEY_PREFIX: str = "gcal:"
#: The only source kinds that may carry (and must carry) a provider key.
PROVIDER_SOURCE_KINDS: frozenset[str] = frozenset({
    "calendar.event.changed", "calendar.event.cancelled",
})

_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

_CID_PREFIX = "cid_"


def is_provider_key(key: str) -> bool:
    """True when *key* names a provider record (see PROVIDER_KEY_PREFIX)."""
    return key.startswith(PROVIDER_KEY_PREFIX)


def is_valid_iso_date(value: object) -> bool:
    """True when *value* is a ``YYYY-MM-DD`` string naming a real calendar date.

    Rejects impossible dates such as
    2024-02-30 and any other format (no coercion is attempted).
    """
    if not isinstance(value, str) or not _ISO_DATE_RE.fullmatch(value):
        return False
    try:
        _dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def utc_instant(value: object) -> Optional[_dt.datetime]:
    """The UTC instant of an ISO 8601 timestamp carrying an offset, else None.

    Chronological comparisons use this instant, never the raw text: strings
    with different offsets ("…-05:00" vs "…Z") do not sort chronologically.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = _dt.datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
        return None
    return parsed.astimezone(_dt.UTC)


_EPOCH_UTC = _dt.datetime.min.replace(tzinfo=_dt.UTC)


def _order_key(occurred_at: object) -> _dt.datetime:
    """Sort key: UTC instant (unparseable legacy values sort first)."""
    return utc_instant(occurred_at) or _EPOCH_UTC


def cancellation_field_error(
    *,
    confirmed_date: object,
    proposed_date: object,
    prior_confirmed_date: object,
) -> Optional[str]:
    """Check a cancellation's date fields against the cancellation contract.

    Takes the raw field values (any type) so callers can apply it before any
    cleaning or coercion.  Returns None when the fields are valid, otherwise a
    human-readable reason.  Never suggests or performs a remap.
    """
    values = {"confirmed_date": confirmed_date, "proposed_date": proposed_date}
    for name in CANCEL_NULL_FIELDS:
        if values[name] is not None:
            return (
                f"action='cancel' requires {name}=None (got {values[name]!r}); "
                "the cancelled date belongs in prior_confirmed_date"
            )
    if prior_confirmed_date is not None and not is_valid_iso_date(prior_confirmed_date):
        return (
            "action='cancel' requires prior_confirmed_date to be None or a "
            f"YYYY-MM-DD date (got {prior_confirmed_date!r})"
        )
    return None


# ── Schema ────────────────────────────────────────────────────────────────────

_SCHEMA_DDL = """\
CREATE TABLE IF NOT EXISTS commitments (
    id              TEXT NOT NULL PRIMARY KEY,
    contact_id      TEXT NOT NULL,
    event_type      TEXT NOT NULL,
    business_key    TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL
);

-- Named commitments (non-empty business_key) are unique per customer per type.
-- Unnamed commitments may coexist when their dates differ.
CREATE UNIQUE INDEX IF NOT EXISTS uk_named_commitment
    ON commitments (contact_id, event_type, business_key)
    WHERE business_key != '';

CREATE TABLE IF NOT EXISTS commitment_versions (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    commitment_id        TEXT NOT NULL,
    version              INTEGER NOT NULL,
    actor_role           TEXT NOT NULL DEFAULT 'business',
    action               TEXT NOT NULL DEFAULT 'commit',
    confirmed_date       TEXT,
    prior_confirmed_date TEXT,
    proposed_date        TEXT,
    is_confirmed         INTEGER NOT NULL,
    thread_id            TEXT NOT NULL DEFAULT '',
    source_doc_id        TEXT NOT NULL,
    source_kind          TEXT NOT NULL,
    occurred_at          TEXT NOT NULL,
    recorded_at          TEXT NOT NULL,
    notes                TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (commitment_id) REFERENCES commitments (id)
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_commitment_version
    ON commitment_versions (commitment_id, version);

CREATE UNIQUE INDEX IF NOT EXISTS uk_commitment_source
    ON commitment_versions (commitment_id, source_doc_id);
"""

#: Other identities of one commitment (post-audit batch 4).  A provider key
#: (``gcal:<calendar>:<event>``) or an iCalendar UID (``ical:<uid>``, carried
#: by the calendar event and by the invitation emails Gmail delivers for it)
#: names the commitment it was first recorded on; an event bearing that
#: identity belongs to it.  One alias names one commitment, forever.
#: ``series:<series key>@<original start>`` (basis series_occurrence) records
#: which recurring series an occurrence's commitment belongs to; it is never
#: used to match an event (a recurring series' UID names every occurrence).
_ALIASES_DDL = """\
CREATE TABLE IF NOT EXISTS commitment_aliases (
    alias          TEXT NOT NULL PRIMARY KEY,
    commitment_id  TEXT NOT NULL,
    basis          TEXT NOT NULL,       -- provider_key | ical_uid | operator | series_occurrence
    source_doc_id  TEXT NOT NULL,
    recorded_at    TEXT NOT NULL,
    FOREIGN KEY (commitment_id) REFERENCES commitments (id)
);
"""


class LedgerIntegrityError(RuntimeError):
    """The stored ledger breaks a rule the schema now enforces; nothing was changed."""


def migrate(conn: sqlite3.Connection) -> None:
    """Create ledger tables if they do not exist.  Idempotent.

    A database written before the provider-record rule keeps every row: each
    existing version takes the counterparty of its commitment (the only one it
    could have had), and ``uk_provider_record`` is created only when no two
    commitments hold the same provider key.  If two do, LedgerIntegrityError
    names them and nothing is changed: which record a provider key denotes is
    not decided here.  Tables of earlier designs that this module no longer
    defines are left as they are, unread: their rows are history.
    """
    conn.executescript(_SCHEMA_DDL)
    conn.executescript(_ALIASES_DDL)
    shared = conn.execute(
        "SELECT business_key, GROUP_CONCAT(id, ', ') FROM commitments WHERE substr(business_key, 1, ?)=?"
        " GROUP BY business_key HAVING COUNT(*) > 1 ORDER BY business_key",
        (len(PROVIDER_KEY_PREFIX), PROVIDER_KEY_PREFIX)).fetchall()
    if shared:
        raise LedgerIntegrityError(
            "one provider key names several commitments: "
            + "; ".join(f"{key}: {ids}" for key, ids in shared))
    # One unit: a column added without its backfill would leave history with no counterparty.
    conn.execute("SAVEPOINT ledger_migrate")
    try:
        _migrate_columns(conn)
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uk_provider_record ON commitments (business_key)"
            f" WHERE substr(business_key, 1, {len(PROVIDER_KEY_PREFIX)}) = '{PROVIDER_KEY_PREFIX}'")
    except BaseException:
        conn.execute("ROLLBACK TO ledger_migrate")
        conn.execute("RELEASE ledger_migrate")
        raise
    conn.execute("RELEASE ledger_migrate")
    conn.commit()


def _migrate_columns(conn: sqlite3.Connection) -> None:
    columns = {r[1] for r in conn.execute("PRAGMA table_info(commitment_versions)")}
    if "confirmed_start" not in columns:
        # Batch 4: the confirmed start time of a dated version (calendar).
        conn.execute("ALTER TABLE commitment_versions ADD COLUMN confirmed_start TEXT")
    if "proposed_start" not in columns:
        # Pre-M4: the start time of a calendar revision awaiting acceptance.
        conn.execute("ALTER TABLE commitment_versions ADD COLUMN proposed_start TEXT")
    if "contact_id" not in columns:
        # X0.5: the counterparty each version was recorded for.
        conn.execute("ALTER TABLE commitment_versions ADD COLUMN contact_id TEXT")
        conn.execute("UPDATE commitment_versions SET contact_id = (SELECT c.contact_id FROM"
                     " commitments c WHERE c.id = commitment_versions.commitment_id)")


def alias_target(conn: sqlite3.Connection, alias: str) -> Optional[str]:
    """The commitment *alias* names, if any."""
    row = conn.execute("SELECT commitment_id FROM commitment_aliases WHERE alias=?",
                       (alias,)).fetchone()
    return row[0] if row else None


def add_alias(conn: sqlite3.Connection, alias: str, commitment_id: str, basis: str,
              source_doc_id: str, recorded_at: str) -> bool:
    """Record *alias* for *commitment_id*; False when it names another one.

    Does not commit the connection.
    """
    current = alias_target(conn, alias)
    if current is not None:
        return current == commitment_id
    conn.execute(
        "INSERT INTO commitment_aliases (alias, commitment_id, basis, source_doc_id, recorded_at)"
        " VALUES (?,?,?,?,?)", (alias, commitment_id, basis, source_doc_id, recorded_at))
    return True


# ── Event dataclass ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class LedgerEvent:
    """A business event to apply to the commitment ledger.

    Attributes:
        event_type:           'delivery' or 'meeting'.
        contact_id:           Canonical cid_... identifier from the CRM; '' only for
                              a provider record whose provider names no
                              counterparty.
        business_key:         Specific identifier such as an order ID.
                              '' when unknown.
        source_doc_id:        document_id of the source Hindsight item.
        source_kind:          Signal kind (e.g. 'email.sent', 'call.transcript').
        occurred_at:          ISO 8601 — when the original event happened.
        actor_role:           'business' or 'customer'.
        action:               'commit' | 'reaffirm' | 'request_change' |
                              'confirm_change' | 'cancel'.
        proposed_date:        ISO 8601 date the customer is requesting.
                              None when the event carries no proposal.
        confirmed_date:       ISO 8601 date confirmed by the business.
                              None for customer requests; must be None for
                              cancellations (rejected otherwise).
        prior_confirmed_date: The previously-confirmed date this event supersedes.
                              Evidence for cross-channel linking.  For a
                              cancellation, the date being cancelled.
        thread_id:            Email thread or call-session identifier.
                              Linking anchor when business_key is unavailable.
        notes:                Optional annotation.
        confirmed_start:      ISO 8601 start time (with offset) on confirmed_date,
                              when the source states one (calendar events);
                              None otherwise.  A changed start on the same
                              date is a change of the commitment.
        proposed_start:       ISO 8601 start time (with offset) on proposed_date,
                              for a calendar revision awaiting the business's
                              acceptance; None otherwise.
    """
    event_type:           str
    contact_id:           str
    business_key:         str
    source_doc_id:        str
    source_kind:          str
    occurred_at:          str
    actor_role:           str
    action:               str
    proposed_date:        Optional[str] = None
    confirmed_date:       Optional[str] = None
    prior_confirmed_date: Optional[str] = None
    thread_id:            str = ""
    notes:                str = ""
    confirmed_start:      Optional[str] = None
    proposed_start:       Optional[str] = None


# ── Result types ──────────────────────────────────────────────────────────────

class OutcomeKind(str, Enum):
    CREATED     = "created"    # new commitment created; version 1 written
    UPDATED     = "updated"    # new version appended to existing commitment
    UNCHANGED   = "unchanged"  # source_doc_id already applied — idempotent
    INVALID     = "invalid"    # refused (validation, or no record for a non-commit); NOT applied
    #: a confirmed state from any source but the calendar event itself, for a commitment
    #: that is a calendar event: NOT applied (the event's own revisions record its slot)
    CALENDAR_AUTHORITATIVE = "calendar_authoritative"


@dataclass(frozen=True)
class ApplyResult:
    """Result of one apply_event call."""
    outcome:       OutcomeKind
    commitment_id: Optional[str]
    version:       Optional[int]
    message:       str


class AuthorizationError(Exception):
    """Raised when an operation requires explicit authorization."""


# ── Validation ────────────────────────────────────────────────────────────────

def _validate(event: LedgerEvent) -> Optional[str]:
    if event.event_type not in SUPPORTED_EVENT_TYPES:
        return (
            f"event_type must be one of {sorted(SUPPORTED_EVENT_TYPES)!r}, "
            f"got {event.event_type!r}"
        )
    if not event.contact_id.startswith(_CID_PREFIX) and not (
            event.contact_id == "" and is_provider_key(event.business_key)):
        return (
            f"contact_id must start with {_CID_PREFIX!r} (canonical CRM identifier); "
            f"got {event.contact_id!r}. "
            "ULID generator entity IDs (ent_...) are not accepted."
        )
    if event.actor_role not in ACTOR_ROLES:
        return (
            f"actor_role must be one of {sorted(ACTOR_ROLES)!r}, "
            f"got {event.actor_role!r}"
        )
    if event.action not in ACTIONS:
        return (
            f"action must be one of {sorted(ACTIONS)!r}, "
            f"got {event.action!r}"
        )
    if not event.source_doc_id:
        return "source_doc_id must not be empty"
    if not event.source_kind:
        return "source_kind must not be empty"
    if is_provider_key(event.business_key) != (event.source_kind in PROVIDER_SOURCE_KINDS):
        return (
            f"a provider key ({PROVIDER_KEY_PREFIX}...) is carried by calendar events "
            f"only, and every calendar event carries one (got business_key="
            f"{event.business_key!r} from {event.source_kind!r})"
        )
    if not event.occurred_at:
        return "occurred_at must not be empty"
    if utc_instant(event.occurred_at) is None:
        return (
            "occurred_at must be an ISO 8601 timestamp with a UTC offset "
            f"(got {event.occurred_at!r})"
        )
    # Cross-field: actor_role × action combination
    allowed = ACTOR_ACTION_ALLOWED.get(event.actor_role, frozenset())
    if event.action not in allowed:
        return (
            f"actor_role={event.actor_role!r} does not permit "
            f"action={event.action!r}. "
            f"Allowed for {event.actor_role!r}: {sorted(allowed)!r}. "
            "A customer may only request_change or cancel; "
            "a business may commit, reaffirm, confirm_change, or cancel."
        )
    # Every date field must be None or a real calendar date (no coercion).
    for name in DATE_FIELDS:
        value = getattr(event, name)
        if value is not None and not is_valid_iso_date(value):
            return f"{name} must be None or a valid YYYY-MM-DD date (got {value!r})"
    # Binding actions must carry the date they bind (L6).
    if event.action in DATED_ACTIONS and event.confirmed_date is None:
        return (
            f"action={event.action!r} requires a valid confirmed_date; "
            "a binding update without a date is never applied"
        )
    # Cross-field: cancellation date contract
    if event.action == CANCEL_ACTION:
        cancel_err = cancellation_field_error(
            confirmed_date=event.confirmed_date,
            proposed_date=event.proposed_date,
            prior_confirmed_date=event.prior_confirmed_date,
        )
        if cancel_err:
            return cancel_err
    start_err = _start_error(event)
    if start_err:
        return start_err
    # Last, so a malformed event is reported by its field: the ledger matches by key or
    # provider alias only (I15), and an event naming no commitment applies to none.
    if not event.business_key:
        return f"action={event.action!r} names no commitment (no business_key)"
    return None


def _start_error(event: LedgerEvent) -> Optional[str]:
    """Each start, when given, is an offset timestamp on the date it goes with."""
    for start_field, date_field in (("confirmed_start", "confirmed_date"),
                                    ("proposed_start", "proposed_date")):
        raw, day = getattr(event, start_field), getattr(event, date_field)
        if raw is None:
            continue
        if day is None:
            return f"{start_field} needs the {date_field} it falls on"
        try:
            start = _dt.datetime.fromisoformat(raw)
        except (TypeError, ValueError):
            start = None
        if start is None or start.utcoffset() is None:
            return f"{start_field} must be ISO 8601 with an offset (got {raw!r})"
        if start.date().isoformat() != day:
            return f"{start_field} {raw} is not on {date_field} {day}"
    return None


# ── Matching ──────────────────────────────────────────────────────────────────

def _record_for(conn: sqlite3.Connection, event: LedgerEvent) -> Optional[str]:
    """The commitment *event*'s key names, or None.

    A provider key names one record whatever its counterparty: the record holding it as its
    key, else the one holding it as an alias.  Any other key names the customer's commitment
    of that type with exactly that key.  Nothing else (a date, a thread, the customer's only
    appointment) links an event to a commitment.
    """
    if is_provider_key(event.business_key):
        row = conn.execute("SELECT id FROM commitments WHERE event_type=? AND business_key=?",
                           (event.event_type, event.business_key)).fetchone()
        if row:
            return row[0]
        aliased = alias_target(conn, event.business_key)
        if aliased and conn.execute("SELECT 1 FROM commitments WHERE id=? AND event_type=?",
                                    (aliased, event.event_type)).fetchone():
            return aliased
        return None
    row = conn.execute(
        "SELECT id FROM commitments WHERE contact_id=? AND event_type=? AND business_key=?",
        (event.contact_id, event.event_type, event.business_key)).fetchone()
    return row[0] if row else None


def counterparty(conn: sqlite3.Connection, commitment_id: str) -> str:
    """The record's current counterparty ('' when its provider names none)."""
    row = conn.execute("SELECT contact_id FROM commitments WHERE id=?", (commitment_id,)).fetchone()
    return row[0] if row else ""


def calendar_identified(conn: sqlite3.Connection, commitment_id: str) -> bool:
    """The commitment is (or is linked to) a calendar event."""
    row = conn.execute("SELECT business_key FROM commitments WHERE id=?", (commitment_id,)).fetchone()
    if row and is_provider_key(row[0]):
        return True
    return conn.execute("SELECT 1 FROM commitment_aliases WHERE commitment_id=? AND alias LIKE ?",
                        (commitment_id, f"{PROVIDER_KEY_PREFIX}%")).fetchone() is not None


def _applied_anywhere(
    conn: sqlite3.Connection, event: LedgerEvent,
) -> Optional[tuple[str, int]]:
    """Return (commitment_id, version) if this source already applied here.

    Scoped to the event's customer, type and key so replay is idempotent.  A provider
    revision's source doc is unique to it: it is found on whichever record holds it (by key or
    alias), whatever that record's counterparty is now.
    """
    sql = (
        "SELECT cv.commitment_id, cv.version FROM commitment_versions cv"
        " JOIN commitments c ON c.id = cv.commitment_id"
        " WHERE cv.source_doc_id=? AND c.event_type=?"
    )
    params: list = [event.source_doc_id, event.event_type]
    if not is_provider_key(event.business_key):
        sql += " AND c.contact_id=? AND c.business_key=?"
        params += [event.contact_id, event.business_key]
    row = conn.execute(sql + " ORDER BY cv.commitment_id LIMIT 1", params).fetchone()
    return (row[0], row[1]) if row else None


def _current_scheduled_date(conn: sqlite3.Connection, commitment_id: str) -> Optional[str]:
    """Scheduled date of the latest confirmed version (None if cancelled/none)."""
    row = _latest_version(conn, commitment_id, confirmed=True)
    if row is None or row[2] == CANCEL_ACTION:
        return None
    return row[3]


_VERSION_COLUMNS = (
    "version, actor_role, action, confirmed_date,"
    " prior_confirmed_date, proposed_date, is_confirmed,"
    " thread_id, source_doc_id, source_kind,"
    " occurred_at, recorded_at, notes, confirmed_start, proposed_start, contact_id"
)


def _latest_version(
    conn: sqlite3.Connection, commitment_id: str, *, confirmed: bool,
) -> Optional[tuple]:
    """Latest confirmed (or pending) version by UTC instant, then version; a 'reassign'
    version states a counterparty, not a state, and is never it.

    Columns follow _VERSION_COLUMNS (occurred_at at index 10).
    """
    rows = conn.execute(
        f"SELECT {_VERSION_COLUMNS} FROM commitment_versions"
        " WHERE commitment_id=? AND is_confirmed=? AND action != ?",
        (commitment_id, 1 if confirmed else 0, REASSIGN_ACTION),
    ).fetchall()
    if not rows:
        return None
    return tuple(max(rows, key=lambda r: (_order_key(r[10]), r[0])))


# ── Idempotency ───────────────────────────────────────────────────────────────

def _applied_version(
    conn: sqlite3.Connection,
    commitment_id: str,
    source_doc_id: str,
) -> Optional[int]:
    row = conn.execute(
        "SELECT version FROM commitment_versions"
        " WHERE commitment_id=? AND source_doc_id=?",
        (commitment_id, source_doc_id),
    ).fetchone()
    return row[0] if row else None


# ── Write helpers ─────────────────────────────────────────────────────────────

def _next_version(conn: sqlite3.Connection, commitment_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) FROM commitment_versions"
        " WHERE commitment_id=?",
        (commitment_id,),
    ).fetchone()
    return (row[0] if row else 0) + 1


def _create_commitment(
    conn: sqlite3.Connection, event: LedgerEvent, recorded_at: str
) -> str:
    cid = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO commitments (id, contact_id, event_type, business_key, created_at)"
        " VALUES (?,?,?,?,?)",
        (cid, event.contact_id, event.event_type, event.business_key, recorded_at),
    )
    return cid


def _binds(event: LedgerEvent) -> bool:
    """The event writes a confirmed state (is_confirmed=1)."""
    return event.action in CONFIRMED_ACTIONS and not (
        event.actor_role == "customer" and event.action == "cancel"
        and event.source_kind not in PROVIDER_SOURCE_KINDS
    )


def _calendar_held(conn: sqlite3.Connection, commitment_id: str,
                   event: LedgerEvent) -> Optional[str]:
    """Why *event* may not bind *commitment_id*, or None.

    A commitment that is a calendar event takes its confirmed date and time
    from the event's own revisions only.  A confirmed state from anywhere
    else (an email's prose, the business's own confirmation of a move
    included) carries no start time and may describe a slot the event never
    held; appended, it would replace the slot in force (M4 review F1).
    """
    if (event.source_kind in PROVIDER_SOURCE_KINDS or not _binds(event)
            or not calendar_identified(conn, commitment_id)):
        return None
    return (f"the commitment is a calendar event: its confirmed date and time come from "
            f"the event's revisions, never from {event.source_kind} "
            f"({event.actor_role} {event.action})")


def _write_version(
    conn: sqlite3.Connection,
    commitment_id: str,
    version: int,
    event: LedgerEvent,
    recorded_at: str,
) -> None:
    # S3 fix for customer-cancel: a customer's cancellation request is a
    # proposal, not a confirmed state.  Only a business can confirm cancellation.
    # Previously 'cancel' was unconditionally in CONFIRMED_ACTIONS; this caused
    # customer-initiated cancels to set is_confirmed=1, bypassing the proposal
    # pipeline.  The check below gates confirmation on actor_role.
    # A calendar event its customer organiser cancelled no longer exists:
    # that is a fact about the provider record, not a request.
    is_confirmed = 1 if _binds(event) else 0
    conn.execute(
        "INSERT INTO commitment_versions"
        " (commitment_id, version, actor_role, action,"
        "  confirmed_date, prior_confirmed_date, proposed_date,"
        "  is_confirmed, thread_id, source_doc_id, source_kind,"
        "  occurred_at, recorded_at, notes, confirmed_start, proposed_start, contact_id)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            commitment_id, version,
            event.actor_role, event.action,
            event.confirmed_date,
            event.prior_confirmed_date,
            event.proposed_date,
            is_confirmed,
            event.thread_id,
            event.source_doc_id,
            event.source_kind,
            event.occurred_at,
            recorded_at,
            event.notes,
            event.confirmed_start,
            event.proposed_start,
            event.contact_id or None,
        ),
    )


# ── Core state machine ────────────────────────────────────────────────────────

def apply_event(
    conn: sqlite3.Connection,
    event: LedgerEvent,
    *,
    recorded_at: Optional[str] = None,
) -> ApplyResult:
    """Apply one event to the commitment ledger.

    Does NOT commit the connection; the caller must commit (or roll back).

    Args:
        conn:        Open SQLite connection with ledger tables present.
        event:       The business event to apply.
        recorded_at: ISO 8601 datetime to stamp on the written rows.
                     Supply a fixed value for deterministic replay.
                     Defaults to the current UTC time when None.

    Returns:
        ApplyResult.  An INVALID outcome writes nothing.

    D1 guarantee: proposals (is_confirmed=0) never overwrite the confirmed state.
    D2 guarantee: a non-commit action naming no recorded commitment is refused, never CREATED.
    """
    if recorded_at is None:
        from datetime import datetime, timezone
        recorded_at = datetime.now(timezone.utc).isoformat()

    err = _validate(event)
    if err:
        return ApplyResult(OutcomeKind.INVALID, None, None, err)

    # Idempotency first: a replayed source never re-enters matching.
    applied = _applied_anywhere(conn, event)
    if applied is not None:
        return ApplyResult(
            OutcomeKind.UNCHANGED, applied[0], applied[1],
            "source_doc_id already applied to this commitment",
        )

    commitment_id = _record_for(conn, event)
    if commitment_id is None:
        if event.action not in CREATE_ACTIONS:
            # D2: never fork a second commitment because the key names none.
            return ApplyResult(
                OutcomeKind.INVALID, None, None,
                f"action={event.action!r} for {event.business_key} requires a recorded "
                "commitment; only 'commit' creates one")
        commitment_id = _create_commitment(conn, event, recorded_at)
        _write_version(conn, commitment_id, 1, event, recorded_at)
        return ApplyResult(OutcomeKind.CREATED, commitment_id, 1, "commitment created")

    current = counterparty(conn, commitment_id)
    if current != event.contact_id:
        # A change of counterparty is its own version (reassign), never implied by another.
        return ApplyResult(
            OutcomeKind.INVALID, None, None,
            f"{event.business_key} is recorded for counterparty {current or 'none'}, not "
            f"{event.contact_id or 'none'}; a change of counterparty is recorded by reassign")
    # A reaffirm restates the current confirmed date; it can never change it (L4).
    if (event.action == "reaffirm"
            and _current_scheduled_date(conn, commitment_id) != event.confirmed_date):
        return ApplyResult(
            OutcomeKind.INVALID, None, None,
            f"reaffirm date {event.confirmed_date} does not equal the current confirmed date "
            f"{_current_scheduled_date(conn, commitment_id)!r}; a reaffirm cannot change the date")
    return _append(conn, commitment_id, event, recorded_at)


def _append(conn: sqlite3.Connection, commitment_id: str, event: LedgerEvent,
            recorded_at: str) -> ApplyResult:
    """Append *event* as the next version; an unnamed commitment takes its key."""
    held = _calendar_held(conn, commitment_id, event)
    if held is not None:
        return ApplyResult(OutcomeKind.CALENDAR_AUTHORITATIVE, commitment_id, None, held)
    matched_key_row = conn.execute(
        "SELECT business_key FROM commitments WHERE id=?", (commitment_id,)
    ).fetchone()
    matched_key = matched_key_row[0] if matched_key_row else ""
    # A provider key reaching another commitment is held as an alias, never
    # as that commitment's name.
    if event.business_key and matched_key == "" and not is_provider_key(event.business_key):
        conn.execute(
            "UPDATE commitments SET business_key=? WHERE id=?",
            (event.business_key, commitment_id),
        )
        outcome_msg = "commitment claimed (business_key assigned) and version appended"
    else:
        outcome_msg = "version appended"
    version = _next_version(conn, commitment_id)
    _write_version(conn, commitment_id, version, event, recorded_at)
    return ApplyResult(OutcomeKind.UPDATED, commitment_id, version, outcome_msg)


def reassign(
    conn: sqlite3.Connection,
    commitment_id: str,
    contact_id: str,
    *,
    source_doc_id: str,
    source_kind: str,
    occurred_at: str,
    recorded_at: str,
    notes: str = "",
) -> ApplyResult:
    """Record that a provider record's verified counterparty is now *contact_id* ('' for
    none): one new version (action 'reassign', actor 'provider') carrying it, and the
    record's current counterparty set to it.  Earlier versions keep theirs; no contact or
    alias is touched.  UNCHANGED when *source_doc_id* is already recorded or the counterparty
    is already *contact_id*.  Does not commit the connection.
    """
    row = conn.execute("SELECT business_key, contact_id FROM commitments WHERE id=?",
                       (commitment_id,)).fetchone()
    if row is None:
        return ApplyResult(OutcomeKind.INVALID, None, None, f"commitment {commitment_id!r} not found")
    if not calendar_identified(conn, commitment_id):
        return ApplyResult(OutcomeKind.INVALID, None, None,
                           "only a provider record's counterparty is a versioned attribute")
    if contact_id and not contact_id.startswith(_CID_PREFIX):
        return ApplyResult(OutcomeKind.INVALID, None, None,
                           f"contact_id must start with {_CID_PREFIX!r} (got {contact_id!r})")
    if source_kind not in PROVIDER_SOURCE_KINDS or utc_instant(occurred_at) is None:
        return ApplyResult(OutcomeKind.INVALID, None, None,
                           "a reassignment cites a provider revision with an offset timestamp")
    existing = _applied_version(conn, commitment_id, source_doc_id)
    if existing is not None:
        return ApplyResult(OutcomeKind.UNCHANGED, commitment_id, existing,
                           "source_doc_id already applied to this commitment")
    if row[1] == contact_id:
        return ApplyResult(OutcomeKind.UNCHANGED, commitment_id, None, "counterparty unchanged")
    version = _next_version(conn, commitment_id)
    conn.execute(
        "INSERT INTO commitment_versions"
        " (commitment_id, version, actor_role, action, is_confirmed, thread_id, source_doc_id,"
        "  source_kind, occurred_at, recorded_at, notes, contact_id)"
        " VALUES (?,?,?,?,0,?,?,?,?,?,?,?)",
        (commitment_id, version, PROVIDER_ACTOR, REASSIGN_ACTION, row[0], source_doc_id,
         source_kind, occurred_at, recorded_at, notes, contact_id or None))
    conn.execute("UPDATE commitments SET contact_id=? WHERE id=?", (contact_id, commitment_id))
    return ApplyResult(OutcomeKind.UPDATED, commitment_id, version,
                       f"counterparty {row[1] or 'none'} -> {contact_id or 'none'}")


# ── Read helpers ──────────────────────────────────────────────────────────────

def get_current_state(
    conn: sqlite3.Connection,
    commitment_id: str,
) -> Optional[dict]:
    """Return the current confirmed state of a commitment.

    D1 fix: returns the latest version where is_confirmed=1.
    A pending customer proposal never overrides the confirmed date.
    Call get_pending_proposal() to retrieve any open proposal.

    ``status`` is 'cancelled' when the latest confirmed version is a cancel
    (``scheduled_date`` is then None and ``prior_confirmed_date`` holds the
    cancelled date); otherwise 'scheduled' with ``scheduled_date`` set to the
    confirmed date.  A pending customer cancel shows as pending_action='cancel'
    and does not change the status.

    Withdrawn acceptance (module docstring): while a calendar request_change
    postdates the latest confirmed version, ``status`` is
    'reschedule_pending' or 'reacceptance_pending', ``scheduled_date`` and
    ``scheduled_start`` are None, ``withdrawn_date``/``withdrawn_start`` hold
    the last confirmed slot (history, not in force) and
    ``revision_date``/``revision_start`` the calendar's current, unaccepted
    slot.  Email requests never set these.

    Returns None if the commitment does not exist.
    """
    row = conn.execute(
        "SELECT id, contact_id, event_type, business_key, created_at"
        " FROM commitments WHERE id=?",
        (commitment_id,),
    ).fetchone()
    if not row:
        return None

    # D1 fix: latest CONFIRMED version (is_confirmed=1), chronologically by
    # UTC instant (never by raw timestamp text).
    confirmed = _latest_version(conn, commitment_id, confirmed=True)

    # Also check for a pending proposal to include in the state.
    # D1: only surface a pending proposal that postdates the latest confirmed
    # version — otherwise the confirmed change already superseded the proposal.
    latest_pending = _latest_version(conn, commitment_id, confirmed=False)
    pending = (
        (latest_pending[5], latest_pending[2], latest_pending[8], latest_pending[10],
         latest_pending[14], latest_pending[1], latest_pending[9])
        if latest_pending else None
    )
    # Suppress the proposal when it predates or equals the confirmed version
    if pending and confirmed and _order_key(pending[3]) <= _order_key(confirmed[10]):
        pending = None
    revision = _open_calendar_revision(conn, commitment_id, confirmed)

    # Status from the latest confirmed version: a confirmed (business) cancel
    # leaves no current scheduled date; any other confirmed action schedules.
    scheduled_start: Optional[str] = None
    if confirmed is None:
        status: Optional[str] = None
        scheduled_date: Optional[str] = None
    elif confirmed[2] == CANCEL_ACTION:
        status, scheduled_date = STATUS_CANCELLED, None
    else:
        status, scheduled_date = STATUS_SCHEDULED, confirmed[3]
        scheduled_start = confirmed[13]
    withdrawn: Optional[tuple] = None
    if status == STATUS_SCHEDULED and revision is not None:
        withdrawn = (scheduled_date, scheduled_start)
        same = revision[5] == scheduled_date and _same_start(revision[14], scheduled_start)
        status = STATUS_REACCEPTANCE_PENDING if same else STATUS_RESCHEDULE_PENDING
        scheduled_date, scheduled_start = None, None

    return {
        "id":             row[0],
        # The record's current counterparty (None when its provider names none)
        "contact_id":     row[1] or None,
        "event_type":     row[2],
        "business_key":   row[3],
        "created_at":     row[4],
        # 'scheduled' | 'cancelled' (None when no confirmed version exists)
        "status":         status,
        # Current scheduled date; None when cancelled
        "scheduled_date": scheduled_date,
        # Its start time when the source states one (calendar); else None
        "scheduled_start": scheduled_start,
        # Latest confirmed version fields
        "version":              confirmed[0]  if confirmed else None,
        "actor_role":           confirmed[1]  if confirmed else None,
        "action":               confirmed[2]  if confirmed else None,
        "confirmed_date":       confirmed[3]  if confirmed else None,
        "prior_confirmed_date": confirmed[4]  if confirmed else None,
        "proposed_date":        confirmed[5]  if confirmed else None,
        "is_confirmed":         bool(confirmed[6]) if confirmed else False,
        "thread_id":            confirmed[7]  if confirmed else "",
        "source_doc_id":        confirmed[8]  if confirmed else None,
        "source_kind":          confirmed[9]  if confirmed else None,
        "occurred_at":          confirmed[10] if confirmed else None,
        "recorded_at":          confirmed[11] if confirmed else None,
        "notes":                confirmed[12] if confirmed else "",
        # Pending proposal summary (None when no open proposal)
        "pending_proposed_date": pending[0] if pending else None,
        "pending_action":        pending[1] if pending else None,
        "pending_source_doc_id": pending[2] if pending else None,
        "pending_occurred_at":   pending[3] if pending else None,
        "pending_proposed_start": pending[4] if pending else None,
        "pending_actor_role":    pending[5] if pending else None,
        "pending_source_kind":   pending[6] if pending else None,
        # Withdrawn acceptance: the last confirmed slot (not in force) and the
        # calendar's current slot awaiting the business (None otherwise).
        "withdrawn_date":  withdrawn[0] if withdrawn else None,
        "withdrawn_start": withdrawn[1] if withdrawn else None,
        "revision_date":   revision[5] if withdrawn else None,
        "revision_start":  revision[14] if withdrawn else None,
        "revision_source_doc_id": revision[8] if withdrawn else None,
    }


def _same_start(a: Optional[str], b: Optional[str]) -> bool:
    if a is None or b is None:
        return a == b
    return utc_instant(a) == utc_instant(b)


def _open_calendar_revision(conn: sqlite3.Connection, commitment_id: str,
                            confirmed: Optional[tuple]) -> Optional[tuple]:
    """The latest calendar request_change newer than the latest confirmed
    version (a revision awaiting the business's acceptance), or None."""
    marks = ",".join("?" * len(PROVIDER_SOURCE_KINDS))
    rows = conn.execute(
        f"SELECT {_VERSION_COLUMNS} FROM commitment_versions"
        " WHERE commitment_id=? AND is_confirmed=0 AND action='request_change'"
        f" AND source_kind IN ({marks})",
        (commitment_id, *sorted(PROVIDER_SOURCE_KINDS))).fetchall()
    if not rows:
        return None
    latest = max(rows, key=lambda r: (_order_key(r[10]), r[0]))
    if confirmed is not None and _order_key(latest[10]) <= _order_key(confirmed[10]):
        return None
    return tuple(latest)


def get_pending_proposal(
    conn: sqlite3.Connection,
    commitment_id: str,
) -> Optional[dict]:
    """Return the latest pending (is_confirmed=0) version, or None."""
    row = _latest_version(conn, commitment_id, confirmed=False)
    if not row:
        return None
    return {
        "version":              row[0],
        "actor_role":           row[1],
        "action":               row[2],
        "confirmed_date":       row[3],
        "prior_confirmed_date": row[4],
        "proposed_date":        row[5],
        "is_confirmed":         bool(row[6]),
        "thread_id":            row[7],
        "source_doc_id":        row[8],
        "source_kind":          row[9],
        "occurred_at":          row[10],
        "recorded_at":          row[11],
        "notes":                row[12],
        "proposed_start":       row[14],
    }


def get_all_versions(
    conn: sqlite3.Connection,
    commitment_id: str,
) -> list[dict]:
    """Return all versions for a commitment, oldest first (by version number)."""
    rows = conn.execute(
        "SELECT version, actor_role, action, confirmed_date,"
        "       prior_confirmed_date, proposed_date, is_confirmed,"
        "       thread_id, source_doc_id, source_kind,"
        "       occurred_at, recorded_at, notes, confirmed_start, proposed_start, contact_id"
        " FROM commitment_versions"
        " WHERE commitment_id=?"
        " ORDER BY version ASC",
        (commitment_id,),
    ).fetchall()
    return [
        {
            "version":              r[0],
            "actor_role":           r[1],
            "action":               r[2],
            "confirmed_date":       r[3],
            "prior_confirmed_date": r[4],
            "proposed_date":        r[5],
            "is_confirmed":         bool(r[6]),
            "thread_id":            r[7],
            "source_doc_id":        r[8],
            "source_kind":          r[9],
            "occurred_at":          r[10],
            "recorded_at":          r[11],
            "notes":                r[12],
            "confirmed_start":      r[13],
            "proposed_start":       r[14],
            "contact_id":           r[15],
        }
        for r in rows
    ]


def replay_events(
    conn: sqlite3.Connection,
    events: list[LedgerEvent],
    *,
    recorded_at: str = "2026-01-01T00:00:00+00:00",
) -> list[ApplyResult]:
    """Apply a list of events in order and commit once.

    Fixed recorded_at for deterministic replay and rebuild verification.
    Returns the list of ApplyResult objects, one per event.
    """
    results: list[ApplyResult] = []
    for event in events:
        results.append(apply_event(conn, event, recorded_at=recorded_at))
    conn.commit()
    return results
