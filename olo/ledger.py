"""olo/ledger.py — provider records: what a provider says exists, as versioned records.

A provider record mirrors one object that exists in a provider, such as a Google Calendar event
(specification §5, "Provider records").  The provider is its authority: Olo records what the
provider says, deterministically, and never queues it for a person.

Storage (X1, three tables):

* ``provider_records`` — one row per provider object.  Its identity is its provider key alone
  (``gcal:<calendar>:<event>``), enforced by the unique index ``uk_provider_record``: two records
  for one provider object cannot exist.  ``contact_id`` is the record's current counterparty,
  ``''`` while the provider names none.
* ``provider_record_versions`` — append-only.  Each version is one provider revision, stated in
  the provider's own terms: what the revision changed (``change``), the event's slot in that
  revision (``slot_date``/``slot_start``), whether the business holds that slot
  (``in_force``), who organises the event (``organizer``: business | counterparty | '') and the
  counterparty the revision named (``contact_id``, NULL for none).  Nothing in a version is
  anyone's request or confirmation: it is the provider's state.
* ``provider_record_aliases`` — other identities of one record (its iCalendar UID, its place in a
  recurring series, the provider key it is held under as an alias).  One alias names one record,
  forever.

Changes (``CHANGES``): the provider vocabulary a version may carry.

  ==================  =====================================================  =========
  change              the provider shows                                     in force
  ==================  =====================================================  =========
  scheduled           the event, organised or accepted by the business       yes
  restored            the event again after it was cancelled or declined     yes
  rescheduled         a new slot, still organised or accepted by the         yes
                      business
  response_restored   the business's acceptance again, at the same slot      yes
  recurrence_changed  a series' new recurrence rule, still accepted          yes
  occurrence_covered  an occurrence's original slot, held by the business's  yes
                      acceptance of its series
  slot_restated       a revision's slot restated from the stored revision    yes
                      (written before X1 by an operator repair)
  response_awaited    the event at its current slot with the business's      no
                      response no longer 'accepted' (Google withdrew the
                      acceptance when the organiser changed the event)
  cancelled           the event cancelled                                    no
  declined            the business's response 'declined'                     no
  counterparty_changed the provider now names another counterparty (or none) —
  ==================  =====================================================  =========

A withdrawn acceptance is provider state: the event exists at its current slot and awaits the
business's response.  ``get_current_state`` reports it as ``awaiting_response`` with that slot,
and the last slot the business held as history (``held_date``/``held_start``), never in force.

Reading for others (Fable's P2, P3).  ``held_state`` is the current state as anyone outside the
ledger may state it: the current holder's, recorded since the latest change of counterparty.
``newest_revision`` names the newest stored revision of a record's provider object, found by
provider key and provider time through the provider's own reader (``_REVISION_READERS``), so
a caller learns who is on the object now without reading any provider's format.

Counterparty (specification §5).  The counterparty is a versioned attribute.  A change of
verified counterparty is one ``counterparty_changed`` version written by ``reassign``; it changes
no state, never merges or edits contacts, and earlier versions keep the counterparty they had.
The record's version increases, so anything based on the earlier version is stale.

Migration (``migrate``).  A database written before X1 holds ``commitments``,
``commitment_versions`` and ``commitment_aliases``.  ``migrate`` moves them, in one transaction:
provider-sourced records, versions and aliases are rewritten into the three tables above under
their existing ids and version numbers (``MIGRATED_CHANGE`` says how each earlier action is
stated in provider terms); records of the prose era (keys that are not provider keys), versions
from any other source, and aliases that are not provider identities are moved verbatim into
``legacy_commitments``, ``legacy_commitment_versions`` and ``legacy_commitment_aliases``; the
columns X1 removes from retained versions (actor, action, confirmation, requested dates) are kept
verbatim in ``legacy_provider_version_columns``.  No production reader reads a legacy table.
Every row is counted in and out (``provider_record_migrations``); if the counts do not reconcile,
or two provider records hold one provider key, nothing changes and ``LedgerIntegrityError`` says
why.  Running it again changes nothing.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import sqlite3
import uuid
from dataclasses import dataclass
from enum import Enum
from typing import Optional

__all__ = [
    "CALENDAR_EVENT",
    "CHANGES",
    "COUNTERPARTY_CHANGED",
    "CREATING_CHANGES",
    "ENDED_CHANGES",
    "IN_FORCE_CHANGES",
    "OPERATOR_DECISION",
    "PROVIDER_KEY_PREFIX",
    "PROVIDER_SOURCE_KINDS",
    "RESPONSE_AWAITED",
    "STATUS_AWAITING_RESPONSE",
    "STATUS_CANCELLED",
    "STATUS_SCHEDULED",
    "ApplyResult",
    "AuthorizationError",
    "LedgerIntegrityError",
    "NewestRevision",
    "OutcomeKind",
    "ProviderRevision",
    "add_alias",
    "alias_target",
    "assign_by_operator",
    "counterparty",
    "get_all_versions",
    "get_current_state",
    "held_state",
    "holder_states",
    "is_provider_key",
    "is_valid_iso_date",
    "latest_version",
    "migrate",
    "newest_revision",
    "reassign",
    "record",
    "record_for_key",
    "state_of",
    "utc_instant",
    "version_view",
]

#: Provider keys minted from a provider's own record identity (a Google Calendar event id:
#: ``gcal:<calendar_id>:<event_id>``), never from model output.
PROVIDER_KEY_PREFIX: str = "gcal:"
#: The only source kinds a provider record's versions come from.
PROVIDER_SOURCE_KINDS: frozenset[str] = frozenset({
    "calendar.event.changed", "calendar.event.cancelled",
})
#: The source kind of a change of counterparty an operator's identity decision made (Fable's
#: A3 decision): never a provider revision, so its time (the decision's) orders no provider
#: revision and makes none late.
OPERATOR_DECISION: str = "operator.identity_decision"
#: The record type of a Google Calendar event (or one occurrence of a series).
CALENDAR_EVENT: str = "calendar.event"

SCHEDULED, RESTORED, RESCHEDULED = "scheduled", "restored", "rescheduled"
RESPONSE_RESTORED, RECURRENCE_CHANGED = "response_restored", "recurrence_changed"
OCCURRENCE_COVERED, SLOT_RESTATED = "occurrence_covered", "slot_restated"
RESPONSE_AWAITED, CANCELLED, DECLINED = "response_awaited", "cancelled", "declined"
COUNTERPARTY_CHANGED = "counterparty_changed"

#: Changes after which the business holds the revision's slot.
IN_FORCE_CHANGES: frozenset[str] = frozenset({
    SCHEDULED, RESTORED, RESCHEDULED, RESPONSE_RESTORED, RECURRENCE_CHANGED,
    OCCURRENCE_COVERED, SLOT_RESTATED,
})
#: Changes after which the event holds no slot of the business's.
ENDED_CHANGES: frozenset[str] = frozenset({CANCELLED, DECLINED})
#: Every change a state version may carry (``counterparty_changed`` is written by reassign).
STATE_CHANGES: frozenset[str] = IN_FORCE_CHANGES | ENDED_CHANGES | {RESPONSE_AWAITED}
CHANGES: frozenset[str] = STATE_CHANGES | {COUNTERPARTY_CHANGED}
#: The only changes that may create a record: the business holds the provider's object.
CREATING_CHANGES: frozenset[str] = frozenset({SCHEDULED, OCCURRENCE_COVERED})
ORGANIZERS: frozenset[str] = frozenset({"business", "counterparty", ""})

#: Record status reported by get_current_state().
STATUS_SCHEDULED: str = "scheduled"
STATUS_CANCELLED: str = "cancelled"
#: The event exists at its current slot; the business's response to it is awaited.
STATUS_AWAITING_RESPONSE: str = "awaiting_response"

_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_CID_PREFIX = "cid_"


def is_provider_key(key: str) -> bool:
    """True when *key* names a provider record (see PROVIDER_KEY_PREFIX)."""
    return key.startswith(PROVIDER_KEY_PREFIX)


def is_valid_iso_date(value: object) -> bool:
    """True when *value* is a ``YYYY-MM-DD`` string naming a real calendar date."""
    if not isinstance(value, str) or not _ISO_DATE_RE.fullmatch(value):
        return False
    try:
        _dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def utc_instant(value: object) -> Optional[_dt.datetime]:
    """The UTC instant of an ISO 8601 timestamp carrying an offset, else None.

    Chronological comparisons use this instant, never the raw text: strings with different
    offsets ("…-05:00" vs "…Z") do not sort chronologically.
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


# ── Schema ────────────────────────────────────────────────────────────────────

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS provider_records (
    id            TEXT NOT NULL PRIMARY KEY,
    provider_key  TEXT NOT NULL,
    record_type   TEXT NOT NULL,
    contact_id    TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
)""",
    "CREATE UNIQUE INDEX IF NOT EXISTS uk_provider_record ON provider_records (provider_key)",
    """CREATE TABLE IF NOT EXISTS provider_record_versions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id      TEXT NOT NULL,
    version        INTEGER NOT NULL,
    change         TEXT NOT NULL,
    slot_date      TEXT,
    slot_start     TEXT,
    in_force       INTEGER,
    organizer      TEXT NOT NULL DEFAULT '',
    contact_id     TEXT,
    source_doc_id  TEXT NOT NULL,
    source_kind    TEXT NOT NULL,
    occurred_at    TEXT NOT NULL,
    recorded_at    TEXT NOT NULL,
    notes          TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (record_id) REFERENCES provider_records (id)
)""",
    "CREATE UNIQUE INDEX IF NOT EXISTS uk_provider_record_version"
    " ON provider_record_versions (record_id, version)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uk_provider_record_source"
    " ON provider_record_versions (record_id, source_doc_id)",
    # Other identities of one record: a provider key held as an alias (``provider_key``), an
    # iCalendar UID (``ical:<uid>``, basis ``ical_uid``), a series' marker (``recurring:<key>``,
    # ``recurring_series``) and an occurrence's place in its series
    # (``series:<series key>@<original start>``, ``series_occurrence``, never matched).
    """CREATE TABLE IF NOT EXISTS provider_record_aliases (
    alias          TEXT NOT NULL PRIMARY KEY,
    record_id      TEXT NOT NULL,
    basis          TEXT NOT NULL,
    source_doc_id  TEXT NOT NULL,
    recorded_at    TEXT NOT NULL,
    FOREIGN KEY (record_id) REFERENCES provider_records (id)
)""",
    # One row per migration that moved rows (``migrate``): what came in and where it went.
    """CREATE TABLE IF NOT EXISTS provider_record_migrations (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    migrated_at              TEXT NOT NULL,
    records_in               INTEGER NOT NULL,
    versions_in              INTEGER NOT NULL,
    aliases_in               INTEGER NOT NULL,
    provider_records         INTEGER NOT NULL,
    provider_versions        INTEGER NOT NULL,
    provider_aliases         INTEGER NOT NULL,
    legacy_records           INTEGER NOT NULL,
    legacy_versions          INTEGER NOT NULL,
    legacy_aliases           INTEGER NOT NULL,
    detail                   TEXT NOT NULL DEFAULT ''
)""",
)

#: The pre-X1 tables, by their columns in order (the latest pre-X1 shape).
_OLD_RECORD_COLUMNS = ("id", "contact_id", "event_type", "business_key", "created_at")
_OLD_VERSION_COLUMNS = (
    "id", "commitment_id", "version", "actor_role", "action", "confirmed_date",
    "prior_confirmed_date", "proposed_date", "is_confirmed", "thread_id", "source_doc_id",
    "source_kind", "occurred_at", "recorded_at", "notes", "confirmed_start", "proposed_start",
    "contact_id")
_OLD_ALIAS_COLUMNS = ("alias", "commitment_id", "basis", "source_doc_id", "recorded_at")
#: Columns X1 removes from a retained version; kept verbatim in legacy_provider_version_columns.
_REMOVED_VERSION_COLUMNS = (
    "actor_role", "action", "confirmed_date", "prior_confirmed_date", "proposed_date",
    "is_confirmed", "thread_id", "confirmed_start", "proposed_start")
#: Aliases that are provider identities (they stay with their provider record).
_PROVIDER_ALIAS_BASES = frozenset({"provider_key", "ical_uid", "recurring_series",
                                   "series_occurrence"})


def _legacy_ddl() -> tuple[str, ...]:
    def table(name: str, columns: tuple[str, ...], key: str) -> str:
        # Untyped columns: every value is kept exactly as it was stored (no type affinity).
        body = ",\n    ".join(c + (" NOT NULL" if c == key else "") for c in columns)
        return (f"CREATE TABLE IF NOT EXISTS {name} (\n    {body},\n"
                f"    migrated_at TEXT NOT NULL,\n    PRIMARY KEY ({key}))")
    return (
        table("legacy_commitments", _OLD_RECORD_COLUMNS, "id"),
        table("legacy_commitment_versions", _OLD_VERSION_COLUMNS, "id"),
        table("legacy_commitment_aliases", _OLD_ALIAS_COLUMNS, "alias"),
        table("legacy_provider_version_columns", ("id", *_REMOVED_VERSION_COLUMNS), "id"),
    )


class LedgerIntegrityError(RuntimeError):
    """The stored records break a rule the migration enforces; nothing was changed."""


class AuthorizationError(Exception):
    """Raised when an operation requires explicit authorization."""


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def migrate(conn: sqlite3.Connection, *, now: Optional[str] = None) -> dict:
    """Create the provider-record tables, moving any pre-X1 ledger into them.  Idempotent.

    Returns ``{"migrated": False}`` when there was nothing to move, else the counts recorded in
    ``provider_record_migrations``.  One transaction: on any refusal (LedgerIntegrityError) or
    error, nothing is changed.  See the module docstring.
    """
    present = _tables(conn)
    old = {"commitments", "commitment_versions", "commitment_aliases"} & present
    conn.execute("SAVEPOINT provider_records_migrate")
    try:
        for ddl in (*_SCHEMA, *_legacy_ddl()):
            conn.execute(ddl)
        report: dict = {"migrated": False}
        if old:
            report = _move_pre_x1(conn, old, now or _dt.datetime.now(_dt.UTC).isoformat())
            # X0.5 named its provider-key index on ``commitments`` uk_provider_record, so the
            # first pass found that name taken; it went with the old table, so create it now.
            for ddl in _SCHEMA:
                conn.execute(ddl)
        _require_indexes(conn)
        # Versions moved from a pre-X1 ledger cite their signal by external id alone: give them
        # the canonical handle now, in this transaction (F8).
        from olo.memory.signal_migration import migrate_signal_references
        migrate_signal_references(conn)
    except BaseException:
        conn.execute("ROLLBACK TO provider_records_migrate")
        conn.execute("RELEASE provider_records_migrate")
        raise
    conn.execute("RELEASE provider_records_migrate")
    conn.commit()
    return report


#: The unique indexes the provider-record rules rest on, and the table each must be on.
_INDEXES = {"uk_provider_record": "provider_records",
            "uk_provider_record_version": "provider_record_versions",
            "uk_provider_record_source": "provider_record_versions"}


def _require_indexes(conn: sqlite3.Connection) -> None:
    """Fail closed unless every rule-bearing unique index exists on its own table."""
    on = dict(conn.execute(
        "SELECT name, tbl_name FROM sqlite_master WHERE type='index' AND name IN (?,?,?)",
        tuple(_INDEXES)).fetchall())
    wrong = {name: on.get(name) for name, table in _INDEXES.items() if on.get(name) != table}
    if wrong:
        raise LedgerIntegrityError(f"provider-record indexes missing or misplaced: {wrong}")


def _old_rows(conn: sqlite3.Connection, table: str, columns: tuple[str, ...],
              old: set[str]) -> list[dict]:
    """Every row of a pre-X1 table as a dict over *columns* (a column an older database never
    had reads as NULL, except a version's counterparty, which is its record's)."""
    if table not in old:
        return []
    have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    select = ", ".join(c if c in have else f"NULL AS {c}" for c in columns)
    rows = [dict(zip(columns, r)) for r in conn.execute(f"SELECT {select} FROM {table}")]
    if table == "commitment_versions" and "contact_id" not in have:
        owners = {r[0]: r[1] for r in conn.execute(
            "SELECT id, contact_id FROM commitments")} if "commitments" in old else {}
        for r in rows:
            r["contact_id"] = owners.get(r["commitment_id"]) or None
    return rows


def _move_pre_x1(conn: sqlite3.Connection, old: set[str], now: str) -> dict:
    records = _old_rows(conn, "commitments", _OLD_RECORD_COLUMNS, old)
    versions = _old_rows(conn, "commitment_versions", _OLD_VERSION_COLUMNS, old)
    aliases = _old_rows(conn, "commitment_aliases", _OLD_ALIAS_COLUMNS, old)
    already = conn.execute("SELECT COUNT(*) FROM provider_records").fetchone()[0]
    if already and (records or versions or aliases):
        raise LedgerIntegrityError(
            "both the pre-X1 ledger tables and provider_records hold rows: the pre-X1 tables "
            "were recreated after migration; nothing is moved")
    provider = {r["id"] for r in records if is_provider_key(r["business_key"] or "")}
    keys: dict[str, list[str]] = {}
    for r in records:
        if r["id"] in provider:
            keys.setdefault(r["business_key"], []).append(r["id"])
    shared = {k: ids for k, ids in keys.items() if len(ids) > 1}
    if shared:
        raise LedgerIntegrityError(
            "one provider key names several records: "
            + "; ".join(f"{k}: {', '.join(sorted(ids))}" for k, ids in sorted(shared.items())))
    known = {r["id"] for r in records}
    orphans = sorted({v["commitment_id"] for v in versions} - known)
    if orphans:
        raise LedgerIntegrityError(f"versions name records that do not exist: {orphans}")
    kept = [v for v in versions if v["commitment_id"] in provider
            and v["source_kind"] in PROVIDER_SOURCE_KINDS]
    kept_ids = {v["id"] for v in kept}
    kept_aliases = [a for a in aliases if a["commitment_id"] in provider
                    and a["basis"] in _PROVIDER_ALIAS_BASES]
    kept_alias_ids = {a["alias"] for a in kept_aliases}

    for r in records:
        if r["id"] in provider:
            conn.execute(
                "INSERT INTO provider_records (id, provider_key, record_type, contact_id,"
                " created_at) VALUES (?,?,?,?,?)",
                (r["id"], r["business_key"], CALENDAR_EVENT, r["contact_id"] or "",
                 r["created_at"]))
        else:
            _insert_legacy(conn, "legacy_commitments", _OLD_RECORD_COLUMNS, r, now)
    for v, stated in _stated_versions(conn, kept):
        conn.execute(
            "INSERT INTO provider_record_versions (id, record_id, version, change, slot_date,"
            " slot_start, in_force, organizer, contact_id, source_doc_id, source_kind,"
            " occurred_at, recorded_at, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (v["id"], v["commitment_id"], v["version"], stated["change"], stated["slot_date"],
             stated["slot_start"], stated["in_force"], stated["organizer"], v["contact_id"],
             v["source_doc_id"], v["source_kind"], v["occurred_at"], v["recorded_at"],
             v["notes"] or ""))
        _insert_legacy(conn, "legacy_provider_version_columns", ("id", *_REMOVED_VERSION_COLUMNS),
                       v, now)
    for v in versions:
        if v["id"] not in kept_ids:
            _insert_legacy(conn, "legacy_commitment_versions", _OLD_VERSION_COLUMNS, v, now)
    for a in aliases:
        if a["alias"] in kept_alias_ids:
            conn.execute(
                "INSERT INTO provider_record_aliases (alias, record_id, basis, source_doc_id,"
                " recorded_at) VALUES (?,?,?,?,?)",
                (a["alias"], a["commitment_id"], a["basis"], a["source_doc_id"], a["recorded_at"]))
        else:
            _insert_legacy(conn, "legacy_commitment_aliases", _OLD_ALIAS_COLUMNS, a, now)
    _reserve_version_ids(conn, max((v["id"] for v in versions), default=0))
    report = _reconcile(conn, records, versions, aliases, provider, kept, kept_aliases)
    for table in ("commitment_aliases", "commitment_versions", "commitments"):
        if table in old:
            conn.execute(f"DROP TABLE {table}")
    conn.execute(
        "INSERT INTO provider_record_migrations (migrated_at, records_in, versions_in,"
        " aliases_in, provider_records, provider_versions, provider_aliases, legacy_records,"
        " legacy_versions, legacy_aliases, detail) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (now, report["records_in"], report["versions_in"], report["aliases_in"],
         report["provider_records"], report["provider_versions"], report["provider_aliases"],
         report["legacy_records"], report["legacy_versions"], report["legacy_aliases"],
         json.dumps(report["changes"], sort_keys=True)))
    return {"migrated": True, **report}


def _reserve_version_ids(conn: sqlite3.Connection, top: int) -> None:
    """New versions never take the id of a moved one: ids stay unique across both stores."""
    if not top:
        return
    if conn.execute("SELECT 1 FROM sqlite_sequence WHERE name='provider_record_versions'").fetchone():
        conn.execute("UPDATE sqlite_sequence SET seq=MAX(seq, ?) WHERE name='provider_record_versions'",
                     (top,))
    else:
        conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('provider_record_versions', ?)",
                     (top,))


def _insert_legacy(conn: sqlite3.Connection, table: str, columns: tuple[str, ...], row: dict,
                   now: str) -> None:
    conn.execute(f"INSERT INTO {table} ({', '.join(columns)}, migrated_at)"
                 f" VALUES ({', '.join('?' * (len(columns) + 1))})",
                 (*(row[c] for c in columns), now))


def _reconcile(conn: sqlite3.Connection, records: list, versions: list, aliases: list,
               provider: set, kept: list, kept_aliases: list) -> dict:
    """Count every row in and out; LedgerIntegrityError unless each is in exactly one place."""
    def count(table: str) -> int:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    report = {
        "records_in": len(records), "versions_in": len(versions), "aliases_in": len(aliases),
        "provider_records": count("provider_records"),
        "provider_versions": count("provider_record_versions"),
        "provider_aliases": count("provider_record_aliases"),
        "legacy_records": count("legacy_commitments"),
        "legacy_versions": count("legacy_commitment_versions"),
        "legacy_aliases": count("legacy_commitment_aliases"),
        "removed_columns": count("legacy_provider_version_columns"),
    }
    expected = {
        "provider_records": len(provider), "provider_versions": len(kept),
        "provider_aliases": len(kept_aliases), "legacy_records": len(records) - len(provider),
        "legacy_versions": len(versions) - len(kept), "legacy_aliases": len(aliases) - len(kept_aliases),
        "removed_columns": len(kept),
    }
    wrong = {k: (report[k], v) for k, v in expected.items() if report[k] != v}
    if wrong or report["provider_records"] + report["legacy_records"] != len(records) or (
            report["provider_versions"] + report["legacy_versions"] != len(versions)) or (
            report["provider_aliases"] + report["legacy_aliases"] != len(aliases)):
        raise LedgerIntegrityError(f"migration counts do not reconcile (got, expected): {wrong}")
    changes: dict[str, int] = {}
    for (change, n) in conn.execute(
            "SELECT change, COUNT(*) FROM provider_record_versions GROUP BY change"):
        changes[change] = n
    report["changes"] = changes
    return report


#: How each pre-X1 action of a provider-sourced version is stated in provider terms (the
#: context-dependent cases are decided by ``_stated_versions``).
MIGRATED_CHANGE: dict[str, str] = {
    "reassign": COUNTERPARTY_CHANGED,
    "commit": SCHEDULED,               # or restored (after an end) / occurrence_covered
    "reaffirm": RECURRENCE_CHANGED,    # or response_restored / slot_restated
    "confirm_change": RESCHEDULED,
    "request_change": RESPONSE_AWAITED,
    "cancel": CANCELLED,               # or declined, when its revision says so
}


def _stated_versions(conn: sqlite3.Connection, kept: list[dict]):
    """Each retained pre-X1 version with its provider statement, record by record in order."""
    by_record: dict[str, list[dict]] = {}
    for v in kept:
        by_record.setdefault(v["commitment_id"], []).append(v)
    for rows in by_record.values():
        rows.sort(key=lambda v: (_order_key(v["occurred_at"]), v["version"]))
        previous: Optional[str] = None
        for v in rows:
            stated = _stated(conn, v, previous)
            if stated["change"] != COUNTERPARTY_CHANGED:
                previous = stated["change"]
            yield v, stated


def _stated_commit(v: dict, doc: str, previous: Optional[str], revision, change: str):
    if "#" in doc:
        change = OCCURRENCE_COVERED
    elif previous in ENDED_CHANGES:
        change = RESTORED
    return change, (v["confirmed_date"], v["confirmed_start"])


def _stated_reaffirm(v: dict, doc: str, previous: Optional[str], revision, change: str):
    if "#restored@" in doc:
        change = SLOT_RESTATED
    elif previous == RESPONSE_AWAITED:
        change = RESPONSE_RESTORED
    return change, (v["confirmed_date"], v["confirmed_start"])


def _stated_request_change(v: dict, doc: str, previous: Optional[str], revision, change: str):
    return change, (v["proposed_date"], v["proposed_start"])


def _stated_cancel(v: dict, doc: str, previous: Optional[str], revision, change: str):
    if revision is not None and revision.declined and revision.status != "cancelled":
        change = DECLINED
    return change, (v["prior_confirmed_date"], None)


def _stated_reassign(v: dict, doc: str, previous: Optional[str], revision, change: str):
    return change, (None, None)


def _stated_confirmed(v: dict, doc: str, previous: Optional[str], revision, change: str):
    return change, (v["confirmed_date"], v["confirmed_start"])


#: A pre-X1 action -> (change, slot) of the version it migrates to.
_STATED_BY_ACTION = {"commit": _stated_commit, "reaffirm": _stated_reaffirm,
                     "request_change": _stated_request_change, "cancel": _stated_cancel,
                     "reassign": _stated_reassign}


def _stated(conn: sqlite3.Connection, v: dict, previous: Optional[str]) -> dict:
    action, doc = v["action"], v["source_doc_id"] or ""
    if action not in MIGRATED_CHANGE:
        raise LedgerIntegrityError(f"version row {v['id']}: unknown action {action!r}")
    revision = _cited_revision(conn, v)
    change, slot = _STATED_BY_ACTION.get(action, _stated_confirmed)(
        v, doc, previous, revision, MIGRATED_CHANGE[action])
    organizer = ""
    if revision is not None and revision.organiser:
        organizer = revision.organiser
    elif action == "cancel" and v["actor_role"] == "customer":
        organizer = "counterparty"
    in_force = None if change == COUNTERPARTY_CHANGED else int(change in IN_FORCE_CHANGES)
    return {"change": change, "slot_date": slot[0], "slot_start": slot[1],
            "in_force": in_force, "organizer": organizer}


def _cited_revision(conn: sqlite3.Connection, v: dict):
    """The calendar revision a pre-X1 version cites (``sig:<signal>``), read from the stored
    event document, or None when it cites none or it cannot be read."""
    notes = v["notes"] or ""
    if not notes.startswith("sig:") or "signals" not in _tables(conn):
        return None
    from olo.calendar_commitments import read_revision, version_document
    from olo.memory.signal_migration import resolve_reference
    # A pre-X1 version names its signal by external id alone: only a single stored signal with
    # that id is read (none or several: no revision is read, nothing is guessed).
    handle = resolve_reference(conn, notes)
    doc = version_document(conn, handle) if handle else None
    if doc is None:
        return None
    key = v.get("thread_id") or ""
    calendar_id = key[len(PROVIDER_KEY_PREFIX):].rpartition(":")[0] if is_provider_key(key) else ""
    return read_revision(doc, calendar_id)


# ── Aliases ───────────────────────────────────────────────────────────────────

def alias_target(conn: sqlite3.Connection, alias: str) -> Optional[str]:
    """The record *alias* names, if any."""
    row = conn.execute("SELECT record_id FROM provider_record_aliases WHERE alias=?",
                       (alias,)).fetchone()
    return row[0] if row else None


def add_alias(conn: sqlite3.Connection, alias: str, record_id: str, basis: str,
              source_doc_id: str, recorded_at: str) -> bool:
    """Record *alias* for *record_id*; False when it names another one.  No commit."""
    current = alias_target(conn, alias)
    if current is not None:
        return current == record_id
    conn.execute(
        "INSERT INTO provider_record_aliases (alias, record_id, basis, source_doc_id, recorded_at)"
        " VALUES (?,?,?,?,?)", (alias, record_id, basis, source_doc_id, recorded_at))
    return True


# ── Revisions ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ProviderRevision:
    """One provider revision of a record, as code read it from the provider's fields.

    ``contact_id`` is the counterparty the provider's verified identifiers name ('' for none);
    ``change`` one of STATE_CHANGES; ``slot_date``/``slot_start`` the event's slot in this
    revision (the start, when given, an offset timestamp on that date); ``organizer`` who
    organises the event (business | counterparty | '' when the revision does not say).
    ``source_doc_id`` names the revision (unique to it); ``notes`` cites its stored signal
    (``sig:<signal id>``).
    """
    provider_key: str
    contact_id: str
    change: str
    source_doc_id: str
    source_kind: str
    occurred_at: str
    slot_date: Optional[str] = None
    slot_start: Optional[str] = None
    organizer: str = ""
    notes: str = ""
    record_type: str = CALENDAR_EVENT


class OutcomeKind(str, Enum):
    CREATED = "created"        # new record created; version 1 written
    UPDATED = "updated"        # new version appended
    UNCHANGED = "unchanged"    # this revision is already recorded (idempotent)
    INVALID = "invalid"        # refused; nothing written


@dataclass(frozen=True)
class ApplyResult:
    """Result of one ``record`` or ``reassign`` call."""
    outcome: OutcomeKind
    record_id: Optional[str]
    version: Optional[int]
    message: str


def _validate(rev: ProviderRevision) -> Optional[str]:
    if rev.record_type != CALENDAR_EVENT:
        return f"record_type must be {CALENDAR_EVENT!r} (got {rev.record_type!r})"
    if not is_provider_key(rev.provider_key) or len(rev.provider_key) <= len(PROVIDER_KEY_PREFIX):
        return f"provider_key must be a provider key ({PROVIDER_KEY_PREFIX}…), got {rev.provider_key!r}"
    if rev.contact_id and not rev.contact_id.startswith(_CID_PREFIX):
        return f"contact_id must be '' or a canonical {_CID_PREFIX}… identifier (got {rev.contact_id!r})"
    if rev.change not in STATE_CHANGES:
        return f"change must be one of {sorted(STATE_CHANGES)} (got {rev.change!r})"
    if rev.organizer not in ORGANIZERS:
        return f"organizer must be one of {sorted(ORGANIZERS)} (got {rev.organizer!r})"
    if rev.source_kind not in PROVIDER_SOURCE_KINDS:
        return f"source_kind must be one of {sorted(PROVIDER_SOURCE_KINDS)} (got {rev.source_kind!r})"
    if not rev.source_doc_id:
        return "source_doc_id must not be empty"
    if utc_instant(rev.occurred_at) is None:
        return f"occurred_at must be an ISO 8601 timestamp with an offset (got {rev.occurred_at!r})"
    if rev.notes and _signal_link(rev.notes) is None:
        return f"notes must be '' or a signal handle sig:<source>:<external id> (got {rev.notes!r})"
    if rev.slot_date is not None and not is_valid_iso_date(rev.slot_date):
        return f"slot_date must be None or a YYYY-MM-DD date (got {rev.slot_date!r})"
    if rev.change not in ENDED_CHANGES and rev.slot_date is None:
        return f"change {rev.change!r} states the event's slot: slot_date is required"
    if rev.slot_start is not None:
        if rev.slot_date is None:
            return "slot_start needs the slot_date it falls on"
        start = utc_instant(rev.slot_start)
        try:
            local = _dt.datetime.fromisoformat(rev.slot_start).date().isoformat()
        except ValueError:
            local = None
        if start is None or local != rev.slot_date:
            return f"slot_start {rev.slot_start!r} must be an offset timestamp on {rev.slot_date}"
    return None


def _signal_link(notes: str) -> Optional[tuple[str, str]]:
    from olo.signals import parse_signal_handle
    return parse_signal_handle(notes)


def _newest_applied(conn: sqlite3.Connection, record_id: str) -> Optional[_dt.datetime]:
    """The provider time of the newest revision applied to the record (late ones never are; an
    operator decision's time is not a provider time)."""
    newest = None
    for v in version_view(get_all_versions(conn, record_id)):
        at = utc_instant(v["occurred_at"])
        if (not v["late"] and at is not None and v["source_kind"] != OPERATOR_DECISION
                and (newest is None or at > newest)):
            newest = at
    return newest


def record_for_key(conn: sqlite3.Connection, provider_key: str) -> Optional[str]:
    """The record a provider key names: the one holding it as its key, else as an alias."""
    row = conn.execute("SELECT id FROM provider_records WHERE provider_key=?",
                       (provider_key,)).fetchone()
    return row[0] if row else alias_target(conn, provider_key)


def counterparty(conn: sqlite3.Connection, record_id: str) -> str:
    """The record's current counterparty ('' when its provider names none)."""
    row = conn.execute("SELECT contact_id FROM provider_records WHERE id=?", (record_id,)).fetchone()
    return row[0] if row else ""


def latest_version(conn: sqlite3.Connection, record_id: str) -> Optional[int]:
    """The record's highest version number (any change), or None."""
    return conn.execute("SELECT MAX(version) FROM provider_record_versions WHERE record_id=?",
                        (record_id,)).fetchone()[0]


def _recorded(conn: sqlite3.Connection, source_doc_id: str) -> Optional[tuple[str, int]]:
    row = conn.execute("SELECT record_id, version FROM provider_record_versions"
                       " WHERE source_doc_id=? ORDER BY record_id LIMIT 1",
                       (source_doc_id,)).fetchone()
    return (row[0], row[1]) if row else None


def _insert_version(conn: sqlite3.Connection, record_id: str, rev: ProviderRevision,
                    recorded_at: str) -> int:
    version = (latest_version(conn, record_id) or 0) + 1
    conn.execute(
        "INSERT INTO provider_record_versions (record_id, version, change, slot_date, slot_start,"
        " in_force, organizer, contact_id, source_doc_id, source_kind, occurred_at, recorded_at,"
        " notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (record_id, version, rev.change, rev.slot_date, rev.slot_start,
         int(rev.change in IN_FORCE_CHANGES), rev.organizer, rev.contact_id or None,
         rev.source_doc_id, rev.source_kind, rev.occurred_at, recorded_at, rev.notes))
    return version


def record(conn: sqlite3.Connection, rev: ProviderRevision, *,
           recorded_at: Optional[str] = None) -> ApplyResult:
    """Record one provider revision.  Does not commit.

    The revision is found a record by its provider key (as name or alias) only.  With none, a
    creating change (the business holds the object) creates one; any other is refused.  A
    revision already recorded is UNCHANGED.  A revision naming another counterparty than the
    record's current one is refused: the change of counterparty is ``reassign``'s version.

    A *late* revision — its provider time older than a revision already applied — is still
    recorded, under the counterparty it names (whoever holds the record now), and never
    reassigns the record or becomes its current state (``version_view``, Fable F2/F5).
    """
    recorded_at = recorded_at or _dt.datetime.now(_dt.UTC).isoformat()
    err = _validate(rev)
    if err:
        return ApplyResult(OutcomeKind.INVALID, None, None, err)
    done = _recorded(conn, rev.source_doc_id)
    if done is not None:
        return ApplyResult(OutcomeKind.UNCHANGED, done[0], done[1], "revision already recorded")
    record_id = record_for_key(conn, rev.provider_key)
    if record_id is None:
        if rev.change not in CREATING_CHANGES:
            return ApplyResult(OutcomeKind.INVALID, None, None,
                               f"{rev.provider_key} has no record; only {sorted(CREATING_CHANGES)} "
                               f"create one (got {rev.change!r})")
        record_id = str(uuid.uuid4())
        conn.execute("INSERT INTO provider_records (id, provider_key, record_type, contact_id,"
                     " created_at) VALUES (?,?,?,?,?)",
                     (record_id, rev.provider_key, rev.record_type, rev.contact_id, recorded_at))
        _insert_version(conn, record_id, rev, recorded_at)
        return ApplyResult(OutcomeKind.CREATED, record_id, 1, "record created")
    newest = _newest_applied(conn, record_id)
    if newest is not None and utc_instant(rev.occurred_at) < newest:
        version = _insert_version(conn, record_id, rev, recorded_at)
        return ApplyResult(OutcomeKind.UPDATED, record_id, version,
                           "late revision recorded under the counterparty it names; it is "
                           "history and never the current state")
    current = counterparty(conn, record_id)
    if current != rev.contact_id:
        return ApplyResult(
            OutcomeKind.INVALID, None, None,
            f"{rev.provider_key} is recorded for counterparty {current or 'none'}, not "
            f"{rev.contact_id or 'none'}; a change of counterparty is recorded by reassign")
    version = _insert_version(conn, record_id, rev, recorded_at)
    return ApplyResult(OutcomeKind.UPDATED, record_id, version, "version appended")


def reassign(conn: sqlite3.Connection, record_id: str, contact_id: str, *, source_doc_id: str,
             source_kind: str, occurred_at: str, recorded_at: str, notes: str = "") -> ApplyResult:
    """Record that the provider's verified counterparty of *record_id* is now *contact_id*
    ('' for none): one ``counterparty_changed`` version, and the record's current counterparty
    set to it.  Earlier versions keep theirs; no contact or alias is touched.  UNCHANGED when
    *source_doc_id* is already recorded or the counterparty is already *contact_id*.  No commit.
    """
    row = conn.execute("SELECT contact_id FROM provider_records WHERE id=?",
                       (record_id,)).fetchone()
    if row is None:
        return ApplyResult(OutcomeKind.INVALID, None, None, f"record {record_id!r} not found")
    if contact_id and not contact_id.startswith(_CID_PREFIX):
        return ApplyResult(OutcomeKind.INVALID, None, None,
                           f"contact_id must start with {_CID_PREFIX!r} (got {contact_id!r})")
    if source_kind not in PROVIDER_SOURCE_KINDS or utc_instant(occurred_at) is None:
        return ApplyResult(OutcomeKind.INVALID, None, None,
                           "a change of counterparty cites a provider revision with an offset timestamp")
    if notes and _signal_link(notes) is None:
        return ApplyResult(OutcomeKind.INVALID, None, None,
                           f"notes must be '' or a signal handle sig:<source>:<external id> "
                           f"(got {notes!r})")
    done = conn.execute("SELECT version FROM provider_record_versions WHERE record_id=?"
                        " AND source_doc_id=?", (record_id, source_doc_id)).fetchone()
    if done is not None:
        return ApplyResult(OutcomeKind.UNCHANGED, record_id, done[0], "revision already recorded")
    if row[0] == contact_id:
        return ApplyResult(OutcomeKind.UNCHANGED, record_id, None, "counterparty unchanged")
    newest = _newest_applied(conn, record_id)
    if newest is not None and utc_instant(occurred_at) < newest:
        return ApplyResult(OutcomeKind.INVALID, None, None,
                           "only a revision newer than the newest one applied changes the "
                           "counterparty; a late revision is recorded by record() under the "
                           "counterparty it names")
    version = (latest_version(conn, record_id) or 0) + 1
    conn.execute(
        "INSERT INTO provider_record_versions (record_id, version, change, in_force, contact_id,"
        " source_doc_id, source_kind, occurred_at, recorded_at, notes)"
        " VALUES (?,?,?,NULL,?,?,?,?,?,?)",
        (record_id, version, COUNTERPARTY_CHANGED, contact_id or None, source_doc_id,
         source_kind, occurred_at, recorded_at, notes))
    conn.execute("UPDATE provider_records SET contact_id=? WHERE id=?", (contact_id, record_id))
    return ApplyResult(OutcomeKind.UPDATED, record_id, version,
                       f"counterparty {row[0] or 'none'} -> {contact_id or 'none'}")


def assign_by_operator(conn: sqlite3.Connection, record_id: str, contact_id: str, *,
                       decision_id: int, decided_at: str, recorded_at: str,
                       notes: str) -> ApplyResult:
    """Record that an operator's identity decision made *contact_id* the counterparty of a
    record that has none (Fable's A3 decision): one ``counterparty_changed`` version whose
    source is the decision (``operator:decision:<id>``, kind OPERATOR_DECISION) and whose time is
    the decision's, and the record's current counterparty set to it.  No existing version is
    touched.  INVALID when the record has a counterparty.  No commit."""
    row = conn.execute("SELECT contact_id FROM provider_records WHERE id=?",
                       (record_id,)).fetchone()
    if row is None:
        return ApplyResult(OutcomeKind.INVALID, None, None, f"record {record_id!r} not found")
    if not contact_id.startswith(_CID_PREFIX):
        return ApplyResult(OutcomeKind.INVALID, None, None,
                           f"contact_id must start with {_CID_PREFIX!r} (got {contact_id!r})")
    if row[0]:
        return ApplyResult(OutcomeKind.INVALID, None, None,
                           f"record {record_id!r} already has counterparty {row[0]}; an operator "
                           "decision assigns only a record with none")
    if utc_instant(decided_at) is None:
        return ApplyResult(OutcomeKind.INVALID, None, None,
                           f"decided_at must be an offset timestamp (got {decided_at!r})")
    if _signal_link(notes) is None:
        return ApplyResult(OutcomeKind.INVALID, None, None,
                           f"notes must be the decided signal's handle (got {notes!r})")
    version = (latest_version(conn, record_id) or 0) + 1
    conn.execute(
        "INSERT INTO provider_record_versions (record_id, version, change, in_force, contact_id,"
        " source_doc_id, source_kind, occurred_at, recorded_at, notes)"
        " VALUES (?,?,?,NULL,?,?,?,?,?,?)",
        (record_id, version, COUNTERPARTY_CHANGED, contact_id,
         f"operator:decision:{decision_id}", OPERATOR_DECISION, decided_at, recorded_at, notes))
    conn.execute("UPDATE provider_records SET contact_id=? WHERE id=?", (contact_id, record_id))
    return ApplyResult(OutcomeKind.UPDATED, record_id, version,
                       f"counterparty none -> {contact_id} (operator decision {decision_id})")


# ── Read helpers ──────────────────────────────────────────────────────────────

_VERSION_FIELDS = ("version", "change", "slot_date", "slot_start", "in_force", "organizer",
                   "contact_id", "source_doc_id", "source_kind", "occurred_at", "recorded_at",
                   "notes")


def get_all_versions(conn: sqlite3.Connection, record_id: str) -> list[dict]:
    """Every version of a record, oldest first (by version number)."""
    rows = conn.execute(
        f"SELECT {', '.join(_VERSION_FIELDS)} FROM provider_record_versions"
        " WHERE record_id=? ORDER BY version", (record_id,)).fetchall()
    out = []
    for r in rows:
        v = dict(zip(_VERSION_FIELDS, r))
        v["in_force"] = None if v["in_force"] is None else bool(v["in_force"])
        out.append(v)
    return out


def version_view(versions: list[dict]) -> list[dict]:
    """Every version of one record in the order Olo applied them (version number), each with:

    * ``late`` — a state version whose provider time is older than a revision applied before
      it.  It is recorded under the counterparty it names but was never applied: it never
      reassigned the record and is never its current state;
    * ``holder_before`` — on a change of counterparty, the counterparty it ended ('' for none).

    A version belongs to the counterparty recorded on it (``contact_id``), never to the one
    whose span it happens to sort into (Fable, F2/F5).  A change of counterparty is applied by
    definition (``reassign`` refuses a late one), so the holders are the first version's
    counterparty and then each change's."""
    out: list[dict] = []
    newest: Optional[_dt.datetime] = None
    holder: Optional[str] = None
    for v in sorted(versions, key=lambda v: v["version"]):
        at = utc_instant(v["occurred_at"])
        w = dict(v)
        w["late"] = (v["change"] != COUNTERPARTY_CHANGED and newest is not None
                     and (at is None or at < newest))
        if v["change"] == COUNTERPARTY_CHANGED:
            w["holder_before"] = holder or ""
            holder = v["contact_id"] or ""
        elif holder is None:
            holder = v["contact_id"] or ""
        # Only a provider's time orders provider revisions: an operator decision's never does.
        if (not w["late"] and at is not None and v.get("source_kind") != OPERATOR_DECISION
                and (newest is None or at > newest)):
            newest = at
        out.append(w)
    return out


def holder_states(versions: list[dict], holder: str) -> list[dict]:
    """The state versions of *holder* ('' for none) that were applied, in the order Olo applied
    them: what the record's current state is read from while *holder* holds it."""
    return [v for v in version_view(versions)
            if v["change"] != COUNTERPARTY_CHANGED and not v["late"]
            and (v["contact_id"] or "") == (holder or "")]


def get_current_state(conn: sqlite3.Connection, record_id: str) -> Optional[dict]:
    """The record's current state, from its current counterparty's latest applied state version
    (None: no such record).  Only the current holder's own versions count: when it has none,
    there is no state (``status`` None) — never an earlier holder's (Fable, F2/F5).

    ``status``: 'scheduled' (the business holds ``scheduled_date``/``scheduled_start``),
    'awaiting_response' (the provider shows the event at ``slot_date``/``slot_start`` and the
    business's response is awaited; ``held_date``/``held_start`` is the last slot it held,
    history, not in force), 'cancelled' (cancelled or declined: no slot), or None (no state
    version).  ``version`` is the latest state version's number; ``change``, ``organizer``,
    ``source_doc_id``, ``source_kind``, ``occurred_at`` and ``notes`` are its own.
    """
    row = conn.execute("SELECT id, contact_id, record_type, provider_key, created_at"
                       " FROM provider_records WHERE id=?", (record_id,)).fetchone()
    if row is None:
        return None
    return {"id": row[0], "contact_id": row[1] or None, "record_type": row[2],
            "provider_key": row[3], "created_at": row[4],
            **state_of(holder_states(get_all_versions(conn, record_id), row[1] or ""))}


def state_of(states: list[dict]) -> dict:
    """The state that *states* (one counterparty's state versions, in the order they apply)
    leave: the ``status`` .. ``notes`` fields of ``get_current_state``."""
    latest = states[-1] if states else None
    held = next((v for v in reversed(states) if v["in_force"]), None)
    status: Optional[str] = None
    scheduled: tuple = (None, None)
    held_slot: tuple = (None, None)
    if latest is None:
        pass
    elif latest["change"] in ENDED_CHANGES:
        status = STATUS_CANCELLED
    elif latest["change"] == RESPONSE_AWAITED:
        status = STATUS_AWAITING_RESPONSE
        if held is not None:
            held_slot = (held["slot_date"], held["slot_start"])
    else:
        status = STATUS_SCHEDULED
        scheduled = (latest["slot_date"], latest["slot_start"])
    pick = (lambda k: latest[k] if latest else None)
    return {
        "status": status,
        "scheduled_date": scheduled[0],
        "scheduled_start": scheduled[1],
        "slot_date": pick("slot_date"),
        "slot_start": pick("slot_start"),
        "held_date": held_slot[0],
        "held_start": held_slot[1],
        "version": pick("version"),
        "change": pick("change"),
        "organizer": pick("organizer"),
        "source_doc_id": pick("source_doc_id"),
        "source_kind": pick("source_kind"),
        "occurred_at": pick("occurred_at"),
        "notes": pick("notes") or "",
    }


# ── Reading for others (Fable's P2, P3) ───────────────────────────────────────

def held_state(conn: sqlite3.Connection, record_id: str) -> Optional[dict]:
    """The record's current state (``get_current_state``) when its current holder has one
    recorded since the latest change of counterparty, else None.  An earlier period under the
    same holder — "no counterparty" included, which may have meant other people — is history,
    never the current state."""
    state = get_current_state(conn, record_id)
    if state is None or state["status"] is None:
        return None
    changed = max((v["version"] for v in get_all_versions(conn, record_id)
                   if v["change"] == COUNTERPARTY_CHANGED), default=0)
    return state if state["version"] > changed else None


@dataclass(frozen=True)
class NewestRevision:
    """The newest stored revision of a record's provider object (``newest_revision``).

    ``status``: ``found`` (``source``/``signal_id`` name its stored signal), ``missing`` (none
    stored, or no reader for the record's type), ``unreadable`` (a revision's provider time,
    or the parties of the newest, cannot be read from what is stored), ``unprocessed`` (the
    provider-record stage has not yet recorded the newest) or ``refused`` (the ledger refused
    the newest for good: the record's state predates it).  A revision older than another is
    never the newest, whenever it arrived."""
    status: str
    source: str = ""
    signal_id: str = ""


def _calendar_revision(conn: sqlite3.Connection, keys: tuple[str, ...]) -> NewestRevision:
    from olo.calendar_commitments import newest_revision as calendar_newest
    return calendar_newest(conn, keys)


#: record type → the provider's reader of its newest stored revision.
_REVISION_READERS = {CALENDAR_EVENT: _calendar_revision}


def newest_revision(conn: sqlite3.Connection, record_id: str) -> NewestRevision:
    """The newest stored revision of the record's provider object, by provider key (the
    record's own and those it holds as aliases) and provider time."""
    row = conn.execute("SELECT record_type, provider_key FROM provider_records WHERE id=?",
                       (record_id,)).fetchone()
    reader = _REVISION_READERS.get(row[0]) if row else None
    if reader is None:
        return NewestRevision("missing")
    keys = {row[1]} | {r[0] for r in conn.execute(
        "SELECT alias FROM provider_record_aliases WHERE record_id=? AND basis='provider_key'",
        (record_id,))}
    return reader(conn, tuple(sorted(keys)))
