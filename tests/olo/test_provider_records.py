"""One authoritative record per provider key; the counterparty is a versioned attribute (X0.5, X1).

The specification's provider-record rule (section 5, invariant I15): exactly one record per
provider key, enforced structurally; a verified change of counterparty is a new version of that
record, never a second record and never a question for a person; earlier versions, aliases,
contacts and source signals are kept; a proposal built on the earlier version is refused (the
executor's ledger basis covers the latest version and the current state).  The Calendar path
end to end is in ``test_calendar_commitments`` (reassignment) and
``test_calendar_move_executor`` (an approved move refused after reassignment).  The migration
of a pre-X1 ledger is covered in depth by ``test_provider_record_migration``; here only what
this rule needs of it.
"""

from __future__ import annotations

import sqlite3

import pytest

from olo.executor.ledger_view import ledger_basis
from olo.ledger import (
    COUNTERPARTY_CHANGED,
    LedgerIntegrityError,
    OutcomeKind,
    ProviderRevision,
    add_alias,
    counterparty,
    get_all_versions,
    get_current_state,
    migrate,
    reassign,
    record,
)

pytestmark = pytest.mark.not_integration

KEY = "gcal:primary:e1"
T = "2026-11-20T10:00:00+00:00"
ALICE, CAROL = "cid_alice", "cid_carol"


@pytest.fixture()
def db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    return conn


def _cal(contact: str = ALICE, **kw) -> ProviderRevision:
    base = dict(provider_key=KEY, contact_id=contact, change="scheduled",
                source_doc_id="gcal:e1@1", source_kind="calendar.event.changed",
                occurred_at=T, slot_date="2027-01-15", organizer="business")
    base.update(kw)
    return ProviderRevision(**base)


def _reassign(db, cid: str, contact: str, doc: str = "gcal:e1@2#counterparty", **kw):
    args = dict(source_doc_id=doc, source_kind="calendar.event.changed",
                occurred_at="2026-11-21T10:00:00+00:00", recorded_at="2026-11-21T10:00:01+00:00")
    args.update(kw)
    return reassign(db, cid, contact, **args)


def _record(db) -> str:
    created = record(db, _cal(), recorded_at=T)
    assert created.outcome == OutcomeKind.CREATED
    return created.record_id


# ── structure ─────────────────────────────────────────────────────────────────

def test_the_database_refuses_a_second_record_for_a_provider_key(db) -> None:
    cid = _record(db)
    row = db.execute("SELECT * FROM provider_records WHERE id=?", (cid,)).fetchone()
    cols = [r[1] for r in db.execute("PRAGMA table_info(provider_records)")]
    other = dict(zip(cols, row), id="another", contact_id=CAROL)
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(f"INSERT INTO provider_records ({','.join(other)}) VALUES"
                   f" ({','.join('?' * len(other))})", tuple(other.values()))


def test_an_event_for_another_counterparty_never_forks_the_record(db) -> None:
    cid = _record(db)
    res = record(db, _cal(CAROL, source_doc_id="gcal:e1@2", change="rescheduled",
                          slot_date="2027-01-17", occurred_at="2026-11-21T10:00:00+00:00"),
                 recorded_at=T)
    assert res.outcome == OutcomeKind.INVALID and "reassign" in res.message
    assert db.execute("SELECT COUNT(*) FROM provider_records").fetchone()[0] == 1
    assert len(get_all_versions(db, cid)) == 1


# ── reassignment ──────────────────────────────────────────────────────────────

def test_reassignment_is_a_new_version_and_keeps_the_history(db) -> None:
    cid = _record(db)
    add_alias(db, "ical:e1@google.com", cid, "ical_uid", "gcal:e1@1", T)
    before = ledger_basis(db, cid)
    state_before = get_current_state(db, cid)
    res = _reassign(db, cid, CAROL, notes="sig:gcal_biz:e1@2")
    assert (res.outcome, res.record_id, res.version) == (OutcomeKind.UPDATED, cid, 2)
    assert counterparty(db, cid) == CAROL
    versions = get_all_versions(db, cid)
    assert [(v["version"], v["change"], v["contact_id"], v["in_force"]) for v in versions] == [
        (1, "scheduled", ALICE, True), (2, COUNTERPARTY_CHANGED, CAROL, None)]
    # Fable (X1 remediation, F2): current state comes only from the current counterparty's
    # own versions, so Carol has none yet; Alice's schedule stays in Alice's history.
    after = get_current_state(db, cid)
    assert after["contact_id"] == CAROL and state_before["contact_id"] == ALICE
    assert (after["change"], after["scheduled_date"], after["version"]) == (None, None, None)
    assert versions[0]["slot_date"] == state_before["scheduled_date"]
    # Aliases are kept; the record is still found by its key and its alias.
    assert db.execute("SELECT alias FROM provider_record_aliases WHERE record_id=?",
                      (cid,)).fetchall() == [("ical:e1@google.com",)]
    # A proposal built on version 1 no longer matches the ledger.
    assert ledger_basis(db, cid) != before


def test_events_for_the_new_counterparty_apply_to_the_same_record(db) -> None:
    cid = _record(db)
    _reassign(db, cid, CAROL)
    res = record(db, _cal(CAROL, source_doc_id="gcal:e1@3", change="rescheduled",
                          slot_date="2027-01-17", occurred_at="2026-11-22T10:00:00+00:00"),
                 recorded_at=T)
    assert (res.outcome, res.record_id) == (OutcomeKind.UPDATED, cid)
    assert get_current_state(db, cid)["scheduled_date"] == "2027-01-17"
    stale = record(db, _cal(ALICE, source_doc_id="gcal:e1@4", change="cancelled",
                            slot_date="2027-01-17", occurred_at="2026-11-23T10:00:00+00:00"),
                   recorded_at=T)
    assert stale.outcome == OutcomeKind.INVALID


def test_reassignment_is_idempotent_and_needs_a_change(db) -> None:
    cid = _record(db)
    assert _reassign(db, cid, CAROL).outcome == OutcomeKind.UPDATED
    again = _reassign(db, cid, CAROL)
    assert (again.outcome, again.version) == (OutcomeKind.UNCHANGED, 2)
    same = _reassign(db, cid, CAROL, doc="gcal:e1@3#counterparty")
    assert same.outcome == OutcomeKind.UNCHANGED
    assert len(get_all_versions(db, cid)) == 2


def test_reassignment_to_no_counterparty(db) -> None:
    cid = _record(db)
    assert _reassign(db, cid, "").outcome == OutcomeKind.UPDATED
    assert counterparty(db, cid) == ""
    assert get_current_state(db, cid)["contact_id"] is None
    assert [v["contact_id"] for v in get_all_versions(db, cid)] == [ALICE, None]


@pytest.mark.parametrize("change, why", [
    (dict(contact="ent_carol"), "contact_id"),
    (dict(source_kind="email.content"), "provider revision"),
    (dict(occurred_at="2026-11-21T10:00:00"), "provider revision"),
])
def test_reassignment_is_refused_without_a_verified_provider_revision(db, change, why) -> None:
    cid = _record(db)
    contact = change.pop("contact", CAROL)
    res = _reassign(db, cid, contact, **change)
    assert res.outcome == OutcomeKind.INVALID and why in res.message
    assert counterparty(db, cid) == ALICE and len(get_all_versions(db, cid)) == 1


def test_only_a_recorded_provider_record_is_reassigned(db) -> None:
    assert _reassign(db, "no-such-record", CAROL).outcome == OutcomeKind.INVALID
    assert db.execute("SELECT COUNT(*) FROM provider_record_versions").fetchone()[0] == 0


# ── migration of a ledger written before the rule ─────────────────────────────

#: The ledger tables before X1 (``git show c24a7c713c:olo/ledger.py``), as a database written
#: before X0.5 had them: no per-version counterparty and no ``uk_provider_record`` index.
_PRE_X05_DDL = """
CREATE TABLE commitments (
    id              TEXT NOT NULL PRIMARY KEY,
    contact_id      TEXT NOT NULL,
    event_type      TEXT NOT NULL,
    business_key    TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL
);
CREATE UNIQUE INDEX uk_named_commitment
    ON commitments (contact_id, event_type, business_key)
    WHERE business_key != '';
CREATE TABLE commitment_versions (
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
    confirmed_start      TEXT,
    proposed_start       TEXT,
    FOREIGN KEY (commitment_id) REFERENCES commitments (id)
);
CREATE UNIQUE INDEX uk_commitment_version ON commitment_versions (commitment_id, version);
CREATE UNIQUE INDEX uk_commitment_source ON commitment_versions (commitment_id, source_doc_id);
CREATE TABLE commitment_aliases (
    alias          TEXT NOT NULL PRIMARY KEY,
    commitment_id  TEXT NOT NULL,
    basis          TEXT NOT NULL,
    source_doc_id  TEXT NOT NULL,
    recorded_at    TEXT NOT NULL,
    FOREIGN KEY (commitment_id) REFERENCES commitments (id)
);
CREATE TABLE unresolved_matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT, source_doc_id TEXT NOT NULL,
    contact_id TEXT NOT NULL, event_type TEXT NOT NULL, candidate_ids TEXT NOT NULL,
    event_json TEXT NOT NULL, recorded_at TEXT NOT NULL, resolved_at TEXT, resolved_by TEXT,
    resolved_to TEXT, reason TEXT NOT NULL DEFAULT '', blocked_by TEXT NOT NULL DEFAULT '[]',
    decision_id INTEGER);
INSERT INTO unresolved_matches (source_doc_id, contact_id, event_type, candidate_ids,
    event_json, recorded_at, reason) VALUES ('sig:4471', 'cid_x', 'delivery', '[]', '{}',
    '2026-11-01T00:00:00+00:00', 'held');
"""


@pytest.fixture()
def old_db() -> sqlite3.Connection:
    """A ledger written before X0.5 (and so before X1)."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(_PRE_X05_DDL)
    return conn


def _old_record(db, rid: str = "c1", contact: str = ALICE) -> str:
    db.execute("INSERT INTO commitments (id, contact_id, event_type, business_key, created_at)"
               " VALUES (?, ?, 'meeting', ?, ?)", (rid, contact, KEY, T))
    return rid


def _old_version(db, rid: str, version: int, action: str, doc: str, occurred_at: str, *,
                 confirmed: str | None = None, prior: str | None = None) -> None:
    db.execute(
        "INSERT INTO commitment_versions (commitment_id, version, actor_role, action,"
        " confirmed_date, prior_confirmed_date, is_confirmed, thread_id, source_doc_id,"
        " source_kind, occurred_at, recorded_at) VALUES (?,?,?,?,?,?,1,?,?,?,?,?)",
        (rid, version, "business", action, confirmed, prior, KEY, doc,
         "calendar.event.changed", occurred_at, occurred_at))


def test_migration_gives_every_version_its_records_counterparty(old_db) -> None:
    db = old_db
    cid = _old_record(db)
    _old_version(db, cid, 1, "commit", "gcal:e1@1", T, confirmed="2027-01-15")
    _old_version(db, cid, 2, "confirm_change", "gcal:e1@2", "2026-11-21T10:00:00+00:00",
                 confirmed="2027-01-17", prior="2027-01-15")
    db.commit()
    migrate(db)
    versions = get_all_versions(db, cid)
    assert [(v["change"], v["slot_date"], v["contact_id"]) for v in versions] == [
        ("scheduled", "2027-01-15", ALICE), ("rescheduled", "2027-01-17", ALICE)]
    assert get_current_state(db, cid)["scheduled_date"] == "2027-01-17"
    # The earlier design's rows are history: kept as they were, never read.
    assert db.execute("SELECT source_doc_id, resolved_at FROM unresolved_matches").fetchall() == [
        ("sig:4471", None)]
    migrate(db)                                             # idempotent
    assert [v["contact_id"] for v in get_all_versions(db, cid)] == [ALICE, ALICE]
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO provider_records (id, provider_key, record_type, contact_id,"
                   " created_at) VALUES ('x', ?, 'calendar.event', ?, ?)", (KEY, CAROL, T))


def test_migration_never_chooses_between_two_records_for_one_key(old_db) -> None:
    db = old_db
    cid = _old_record(db)
    _old_version(db, cid, 1, "commit", "gcal:e1@1", T, confirmed="2027-01-15")
    _old_record(db, "second", CAROL)
    db.commit()
    with pytest.raises(LedgerIntegrityError, match=KEY) as exc:
        migrate(db)
    assert cid in str(exc.value) and "second" in str(exc.value)
    # Nothing was changed: both records, the version as it was, no provider-record table.
    assert db.execute("SELECT COUNT(*) FROM commitments").fetchone()[0] == 2
    assert db.execute("SELECT commitment_id, action FROM commitment_versions").fetchall() == [
        (cid, "commit")]
    assert "contact_id" not in {r[1] for r in db.execute("PRAGMA table_info(commitment_versions)")}
    assert db.execute("SELECT name FROM sqlite_master WHERE name IN"
                      " ('provider_records', 'uk_provider_record')").fetchall() == []
    # Once the duplicate is settled outside Olo, migration completes with the backfill.
    db.execute("DELETE FROM commitments WHERE id='second'")
    db.commit()
    migrate(db)
    assert [v["contact_id"] for v in get_all_versions(db, cid)] == [ALICE]
