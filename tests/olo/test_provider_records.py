"""One authoritative record per provider key; the counterparty is a versioned attribute (X0.5).

The specification's provider-record rule (section 5, invariant I15): exactly one record per
provider key, enforced structurally; a verified change of counterparty is a new version of that
record, never a second record and never a question for a person; earlier versions, aliases,
contacts and source signals are kept; a proposal built on the earlier version is refused (the
executor's ledger basis covers the latest version and the current state).  The Calendar path
end to end is in ``test_calendar_commitments`` (reassignment) and
``test_calendar_move_executor`` (an approved move refused after reassignment).
"""

from __future__ import annotations

import sqlite3

import pytest

from olo.executor.ledger_view import ledger_basis
from olo.ledger import (
    REASSIGN_ACTION,
    LedgerEvent,
    LedgerIntegrityError,
    OutcomeKind,
    add_alias,
    apply_event,
    counterparty,
    get_all_versions,
    get_current_state,
    migrate,
    reassign,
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


def _cal(contact: str = ALICE, **kw) -> LedgerEvent:
    base = dict(event_type="meeting", contact_id=contact, business_key=KEY,
                source_doc_id="gcal:e1@1", source_kind="calendar.event.changed",
                occurred_at=T, actor_role="business", action="commit",
                confirmed_date="2027-01-15")
    base.update(kw)
    return LedgerEvent(**base)


def _reassign(db, cid: str, contact: str, doc: str = "gcal:e1@2#counterparty", **kw):
    args = dict(source_doc_id=doc, source_kind="calendar.event.changed",
                occurred_at="2026-11-21T10:00:00+00:00", recorded_at="2026-11-21T10:00:01+00:00")
    args.update(kw)
    return reassign(db, cid, contact, **args)


def _record(db) -> str:
    created = apply_event(db, _cal(), recorded_at=T)
    assert created.outcome == OutcomeKind.CREATED
    return created.commitment_id


# ── structure ─────────────────────────────────────────────────────────────────

def test_the_database_refuses_a_second_record_for_a_provider_key(db) -> None:
    cid = _record(db)
    row = db.execute("SELECT * FROM commitments WHERE id=?", (cid,)).fetchone()
    cols = [r[1] for r in db.execute("PRAGMA table_info(commitments)")]
    other = dict(zip(cols, row), id="another", contact_id=CAROL)
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(f"INSERT INTO commitments ({','.join(other)}) VALUES"
                   f" ({','.join('?' * len(other))})", tuple(other.values()))
    # Keys that are not provider keys keep their per-customer identity.
    for contact in (ALICE, CAROL):
        assert apply_event(db, LedgerEvent(
            event_type="delivery", contact_id=contact, business_key="ORD-1",
            source_doc_id=f"m:{contact}", source_kind="email.sent", occurred_at=T,
            actor_role="business", action="commit", confirmed_date="2027-01-15"),
            recorded_at=T).outcome == OutcomeKind.CREATED


def test_an_event_for_another_counterparty_never_forks_the_record(db) -> None:
    cid = _record(db)
    res = apply_event(db, _cal(CAROL, source_doc_id="gcal:e1@2", action="confirm_change",
                               confirmed_date="2027-01-17", prior_confirmed_date="2027-01-15",
                               occurred_at="2026-11-21T10:00:00+00:00"), recorded_at=T)
    assert res.outcome == OutcomeKind.INVALID and "reassign" in res.message
    assert db.execute("SELECT COUNT(*) FROM commitments").fetchone()[0] == 1
    assert len(get_all_versions(db, cid)) == 1


# ── reassignment ──────────────────────────────────────────────────────────────

def test_reassignment_is_a_new_version_and_keeps_the_history(db) -> None:
    cid = _record(db)
    add_alias(db, "ical:e1@google.com", cid, "ical_uid", "gcal:e1@1", T)
    before = ledger_basis(db, cid)
    state_before = get_current_state(db, cid)
    res = _reassign(db, cid, CAROL, notes="sig:e1@2")
    assert (res.outcome, res.commitment_id, res.version) == (OutcomeKind.UPDATED, cid, 2)
    assert counterparty(db, cid) == CAROL
    versions = get_all_versions(db, cid)
    assert [(v["version"], v["action"], v["contact_id"], v["actor_role"]) for v in versions] == [
        (1, "commit", ALICE, "business"), (2, REASSIGN_ACTION, CAROL, "provider")]
    # The schedule is the event's, unchanged; only the counterparty moved.
    after = get_current_state(db, cid)
    assert after["contact_id"] == CAROL and state_before["contact_id"] == ALICE
    assert {k: v for k, v in after.items() if k != "contact_id"} == {
        k: v for k, v in state_before.items() if k != "contact_id"}
    # Aliases are kept; the record is still found by its key and its alias.
    assert db.execute("SELECT alias FROM commitment_aliases WHERE commitment_id=?",
                      (cid,)).fetchall() == [("ical:e1@google.com",)]
    # A proposal built on version 1 no longer matches the ledger.
    assert ledger_basis(db, cid) != before


def test_events_for_the_new_counterparty_apply_to_the_same_record(db) -> None:
    cid = _record(db)
    _reassign(db, cid, CAROL)
    res = apply_event(db, _cal(CAROL, source_doc_id="gcal:e1@3", action="confirm_change",
                               confirmed_date="2027-01-17", prior_confirmed_date="2027-01-15",
                               occurred_at="2026-11-22T10:00:00+00:00"), recorded_at=T)
    assert (res.outcome, res.commitment_id) == (OutcomeKind.UPDATED, cid)
    assert get_current_state(db, cid)["scheduled_date"] == "2027-01-17"
    stale = apply_event(db, _cal(ALICE, source_doc_id="gcal:e1@4", action="cancel",
                                 confirmed_date=None, prior_confirmed_date="2027-01-17",
                                 occurred_at="2026-11-23T10:00:00+00:00"), recorded_at=T)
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


def test_only_a_provider_records_counterparty_is_reassigned(db) -> None:
    created = apply_event(db, LedgerEvent(
        event_type="delivery", contact_id=ALICE, business_key="ORD-1", source_doc_id="m1",
        source_kind="email.sent", occurred_at=T, actor_role="business", action="commit",
        confirmed_date="2027-01-15"), recorded_at=T)
    res = _reassign(db, created.commitment_id, CAROL)
    assert res.outcome == OutcomeKind.INVALID
    assert _reassign(db, "no-such-record", CAROL).outcome == OutcomeKind.INVALID


# ── migration of a ledger written before the rule ─────────────────────────────

_LEGACY_UNRESOLVED = """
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


def _legacy(db) -> None:
    """The shape of a ledger from before X0.5: no per-version counterparty, no unique index,
    and the retired unresolved table with a row in it."""
    db.execute("DROP INDEX uk_provider_record")
    db.execute("ALTER TABLE commitment_versions DROP COLUMN contact_id")
    db.executescript(_LEGACY_UNRESOLVED)


def test_migration_gives_every_version_its_records_counterparty(db) -> None:
    cid = _record(db)
    apply_event(db, _cal(source_doc_id="gcal:e1@2", action="confirm_change",
                         confirmed_date="2027-01-17", prior_confirmed_date="2027-01-15",
                         occurred_at="2026-11-21T10:00:00+00:00"), recorded_at=T)
    _legacy(db)
    migrate(db)
    assert [v["contact_id"] for v in get_all_versions(db, cid)] == [ALICE, ALICE]
    # The earlier design's rows are history: kept as they were, never read.
    assert db.execute("SELECT source_doc_id, resolved_at FROM unresolved_matches").fetchall() == [
        ("sig:4471", None)]
    migrate(db)                                             # idempotent
    assert [v["contact_id"] for v in get_all_versions(db, cid)] == [ALICE, ALICE]
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO commitments (id, contact_id, event_type, business_key, created_at)"
                   " VALUES ('x', ?, 'meeting', ?, ?)", (CAROL, KEY, T))


def test_migration_never_chooses_between_two_records_for_one_key(db) -> None:
    cid = _record(db)
    _legacy(db)
    db.execute("INSERT INTO commitments (id, contact_id, event_type, business_key, created_at)"
               " VALUES ('second', ?, 'meeting', ?, ?)", (CAROL, KEY, T))
    db.commit()
    with pytest.raises(LedgerIntegrityError, match=KEY) as exc:
        migrate(db)
    assert cid in str(exc.value) and "second" in str(exc.value)
    # Nothing was changed: both records, no new column, no index.
    assert db.execute("SELECT COUNT(*) FROM commitments").fetchone()[0] == 2
    assert "contact_id" not in {r[1] for r in db.execute("PRAGMA table_info(commitment_versions)")}
    assert db.execute("SELECT name FROM sqlite_master WHERE name='uk_provider_record'"
                      ).fetchall() == []
    # Once the duplicate is settled outside Olo, migration completes with the backfill.
    db.execute("DELETE FROM commitments WHERE id='second'")
    db.commit()
    migrate(db)
    assert [v["contact_id"] for v in get_all_versions(db, cid)] == [ALICE]
