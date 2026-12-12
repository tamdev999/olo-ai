"""The X1 migration of the pre-X1 ledger into provider records and legacy storage (olo.ledger).

A database written before X1 holds ``commitments``, ``commitment_versions`` and
``commitment_aliases``: calendar events' records (provider keys) and the prose era's records
(order numbers), with versions from Calendar and from email.  ``migrate`` must, in one
transaction: keep every provider-sourced row under its id and version number, stated in provider
terms; move every other row, verbatim, into legacy storage; keep the columns it removes from
retained versions verbatim too; account for every row exactly once; refuse (changing nothing)
when two records hold one provider key; and change nothing when run again.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from olo.ledger import (
    LedgerIntegrityError,
    ProviderRevision,
    get_all_versions,
    get_current_state,
    migrate,
    record,
)

#: The pre-X1 schema, as olo/ledger.py created it at c24a7c713c (X0.5).
PRE_X1 = """
CREATE TABLE commitments (
    id TEXT NOT NULL PRIMARY KEY, contact_id TEXT NOT NULL, event_type TEXT NOT NULL,
    business_key TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE UNIQUE INDEX uk_named_commitment ON commitments (contact_id, event_type, business_key)
    WHERE business_key != '';
CREATE UNIQUE INDEX uk_provider_record ON commitments (business_key)
    WHERE substr(business_key, 1, 5) = 'gcal:';
CREATE TABLE commitment_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, commitment_id TEXT NOT NULL, version INTEGER NOT NULL,
    actor_role TEXT NOT NULL DEFAULT 'business', action TEXT NOT NULL DEFAULT 'commit',
    confirmed_date TEXT, prior_confirmed_date TEXT, proposed_date TEXT,
    is_confirmed INTEGER NOT NULL, thread_id TEXT NOT NULL DEFAULT '',
    source_doc_id TEXT NOT NULL, source_kind TEXT NOT NULL, occurred_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '',
    confirmed_start TEXT, proposed_start TEXT, contact_id TEXT,
    FOREIGN KEY (commitment_id) REFERENCES commitments (id));
CREATE UNIQUE INDEX uk_commitment_version ON commitment_versions (commitment_id, version);
CREATE UNIQUE INDEX uk_commitment_source ON commitment_versions (commitment_id, source_doc_id);
CREATE TABLE commitment_aliases (
    alias TEXT NOT NULL PRIMARY KEY, commitment_id TEXT NOT NULL, basis TEXT NOT NULL,
    source_doc_id TEXT NOT NULL, recorded_at TEXT NOT NULL,
    FOREIGN KEY (commitment_id) REFERENCES commitments (id));
"""

ALICE, CAROL = "cid_alice", "cid_carol"
EVENT = "gcal:owner@biz.example:e1"
SERIES = "gcal:owner@biz.example:s1"
OCCURRENCE = "gcal:owner@biz.example:s1_20261218T200000Z"
CAL, EMAIL = "calendar.event.changed", "email.content"
T = "2026-12-{:02d}T10:00:00+00:00"

#: (id, commitment, version, actor, action, confirmed, prior, proposed, is_confirmed,
#:  source_doc_id, source_kind, day, notes, confirmed_start, proposed_start, contact)
VERSIONS = (
    (1, "p1", 1, "business", "commit", "2027-01-15", None, None, 1, f"{EVENT}@1", CAL, 1,
     "sig:cal1", "2027-01-15T14:00:00+00:00", None, ALICE),
    (2, "p1", 2, "customer", "request_change", None, "2027-01-15", "2027-01-17", 0, f"{EVENT}@2",
     CAL, 2, "sig:cal2", None, "2027-01-17T14:00:00+00:00", ALICE),
    (3, "p1", 3, "business", "confirm_change", "2027-01-17", "2027-01-15", None, 1, f"{EVENT}@3",
     CAL, 3, "sig:cal3", "2027-01-17T14:00:00+00:00", None, ALICE),
    # Before M4 F1, the business's own confirmation email was appended to a calendar record.
    (4, "p1", 4, "business", "confirm_change", "2027-01-20", "2027-01-17", None, 1, "gmail:m9",
     EMAIL, 4, "sig:m9", None, None, ALICE),
    (5, "p1", 5, "provider", "reassign", None, None, None, 0, f"{EVENT}@5#counterparty", CAL, 5,
     "sig:cal5", None, None, CAROL),
    (6, "p1", 6, "customer", "cancel", None, "2027-01-17", None, 1, f"{EVENT}@6", CAL, 6,
     "sig:cal6", None, None, CAROL),
    (7, "p1", 7, "business", "commit", "2027-01-22", None, None, 1, f"{EVENT}@7", CAL, 7,
     "sig:cal7", None, None, CAROL),
    (8, "s1", 1, "business", "commit", "2026-12-11", None, None, 1, f"{SERIES}@1", CAL, 1,
     "sig:ser1", "2026-12-11T20:00:00+00:00", None, ALICE),
    (9, "o1", 1, "business", "commit", "2026-12-18", None, None, 1,
     f"{SERIES}@1#2026-12-18T20:00:00Z", CAL, 1, "sig:ser1", "2026-12-18T20:00:00+00:00", None,
     ALICE),
    (10, "o1", 2, "customer", "request_change", None, "2026-12-18", "2026-12-19", 0,
     f"{OCCURRENCE}@2", CAL, 2, "sig:occ2", None, None, ALICE),
    (11, "o1", 3, "business", "reaffirm", "2026-12-18", None, None, 1, f"{OCCURRENCE}@3", CAL, 3,
     "sig:occ3", "2026-12-18T20:00:00+00:00", None, ALICE),
    (12, "o1", 4, "business", "reaffirm", "2026-12-18", None, None, 1,
     f"{OCCURRENCE}@3#restored@2026-12-04T00:00:00Z", CAL, 4, "sig:occ3",
     "2026-12-18T20:00:00+00:00", None, ALICE),
    # The prose era: an order agreed by email, and the customer's request about it.
    (13, "l1", 1, "business", "commit", "2024-04-10", None, None, 1, "gmail:o1", EMAIL, 1,
     "sig:o1", None, None, ALICE),
    (14, "l1", 2, "customer", "request_change", None, "2024-04-10", "2024-04-15", 0,
     "gmail:o2", EMAIL, 2, "sig:o2", None, None, ALICE),
)
RECORDS = (("p1", CAROL, "meeting", EVENT), ("s1", ALICE, "meeting", SERIES),
           ("o1", ALICE, "meeting", OCCURRENCE), ("l1", ALICE, "delivery", "ORD-4471"))
ALIASES = (
    ("ical:uid-1@google.com", "p1", "ical_uid"), (f"recurring:{SERIES}", "s1", "recurring_series"),
    (f"series:{SERIES}@2026-12-18T20:00:00Z", "o1", "series_occurrence"),
    ("gcal:other:e1", "p1", "provider_key"),
    ("thread:t-ord-4471", "l1", "operator"),         # the prose era's operator link
    ("ORD-77", "p1", "operator"),                    # an operator link on a provider record
)


def pre_x1(path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.executescript(PRE_X1)
    for rid, contact, etype, key in RECORDS:
        conn.execute("INSERT INTO commitments VALUES (?,?,?,?,?)",
                     (rid, contact, etype, key, T.format(1)))
    for (vid, rid, n, actor, action, confirmed, prior, proposed, flag, doc, kind, day, notes,
         cstart, pstart, contact) in VERSIONS:
        conn.execute(
            "INSERT INTO commitment_versions (id, commitment_id, version, actor_role, action,"
            " confirmed_date, prior_confirmed_date, proposed_date, is_confirmed, thread_id,"
            " source_doc_id, source_kind, occurred_at, recorded_at, notes, confirmed_start,"
            " proposed_start, contact_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (vid, rid, n, actor, action, confirmed, prior, proposed, flag,
             dict((r[0], r[3]) for r in RECORDS)[rid], doc, kind, T.format(day), T.format(day),
             notes, cstart, pstart, contact))
    for alias, rid, basis in ALIASES:
        conn.execute("INSERT INTO commitment_aliases VALUES (?,?,?,?,?)",
                     (alias, rid, basis, "doc", T.format(1)))
    conn.commit()
    return conn


def rows(conn: sqlite3.Connection, table: str, key: str) -> dict:
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
    return {r[cols.index(key)]: dict(zip(cols, r))
            for r in conn.execute(f"SELECT * FROM {table}")}


def dump(conn: sqlite3.Connection) -> dict:
    """Every table's rows and the schema: what 'changes nothing' is measured against."""
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {"schema": sorted(r[0] or "" for r in conn.execute("SELECT sql FROM sqlite_master")),
            **{t: sorted(map(repr, conn.execute(f"SELECT * FROM {t}"))) for t in tables}}


@pytest.fixture
def old(tmp_path):
    conn = pre_x1(tmp_path / "olo.db")
    before = {t: rows(conn, t, k) for t, k in (("commitments", "id"),
                                               ("commitment_versions", "id"),
                                               ("commitment_aliases", "alias"))}
    yield conn, before
    conn.close()


class TestReconciliation:
    def test_every_row_is_in_exactly_one_place(self, old) -> None:
        conn, before = old
        report = migrate(conn, now="2026-12-12T00:00:00+00:00")
        assert report["migrated"] is True
        records, versions = rows(conn, "provider_records", "id"), rows(conn, "provider_record_versions", "id")
        aliases = rows(conn, "provider_record_aliases", "alias")
        legacy_r = rows(conn, "legacy_commitments", "id")
        legacy_v = rows(conn, "legacy_commitment_versions", "id")
        legacy_a = rows(conn, "legacy_commitment_aliases", "alias")
        # No loss, no duplication: each pre-X1 row is in one store, under its own id.
        assert set(records) | set(legacy_r) == set(before["commitments"])
        assert not set(records) & set(legacy_r)
        assert set(versions) | set(legacy_v) == set(before["commitment_versions"])
        assert not set(versions) & set(legacy_v)
        assert set(aliases) | set(legacy_a) == set(before["commitment_aliases"])
        assert not set(aliases) & set(legacy_a)
        assert (report["records_in"], report["versions_in"], report["aliases_in"]) == (4, 14, 6)
        assert (report["provider_records"], report["provider_versions"],
                report["provider_aliases"]) == (3, 11, 4)
        assert (report["legacy_records"], report["legacy_versions"],
                report["legacy_aliases"]) == (1, 3, 2)
        logged = conn.execute("SELECT records_in, versions_in, aliases_in, provider_records,"
                              " provider_versions, provider_aliases, legacy_records,"
                              " legacy_versions, legacy_aliases FROM provider_record_migrations"
                              ).fetchall()
        assert logged == [(4, 14, 6, 3, 11, 4, 1, 3, 2)]

    def test_what_moves_to_legacy_is_the_prose_era_and_other_sources(self, old) -> None:
        conn, _ = old
        migrate(conn)
        assert set(rows(conn, "legacy_commitments", "id")) == {"l1"}
        # The order's versions, and the email version appended to a calendar record.
        assert set(rows(conn, "legacy_commitment_versions", "id")) == {4, 13, 14}
        assert set(rows(conn, "legacy_commitment_aliases", "alias")) == {"thread:t-ord-4471", "ORD-77"}

    def test_legacy_rows_are_kept_verbatim(self, old) -> None:
        conn, before = old
        migrate(conn)
        for table, key, old_table in (("legacy_commitments", "id", "commitments"),
                                      ("legacy_commitment_versions", "id", "commitment_versions"),
                                      ("legacy_commitment_aliases", "alias", "commitment_aliases")):
            for k, row in rows(conn, table, key).items():
                kept = {c: v for c, v in row.items() if c != "migrated_at"}
                assert kept == before[old_table][k], (table, k)
        # The order the operator had left unresolved is unchanged, only stored apart.
        order = rows(conn, "legacy_commitments", "id")["l1"]
        assert (order["business_key"], order["event_type"], order["contact_id"]) == (
            "ORD-4471", "delivery", ALICE)

    def test_retained_versions_keep_their_identity_and_removed_columns(self, old) -> None:
        conn, before = old
        migrate(conn)
        removed = rows(conn, "legacy_provider_version_columns", "id")
        for vid, new in rows(conn, "provider_record_versions", "id").items():
            was = before["commitment_versions"][vid]
            assert (new["record_id"], new["version"], new["source_doc_id"], new["source_kind"],
                    new["occurred_at"], new["recorded_at"], new["notes"], new["contact_id"]) == (
                was["commitment_id"], was["version"], was["source_doc_id"], was["source_kind"],
                was["occurred_at"], was["recorded_at"], was["notes"], was["contact_id"])
            kept = {c: v for c, v in removed[vid].items() if c not in ("id", "migrated_at")}
            assert kept == {c: was[c] for c in kept}, vid
        assert set(removed) == set(rows(conn, "provider_record_versions", "id"))

    def test_the_pre_x1_tables_are_gone(self, old) -> None:
        conn, _ = old
        migrate(conn)
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not names & {"commitments", "commitment_versions", "commitment_aliases"}


class TestProviderTerms:
    def test_each_action_is_stated_as_the_provider_states_it(self, old) -> None:
        conn, _ = old
        migrate(conn)
        stated = {v["source_doc_id"]: (v["change"], v["slot_date"], v["slot_start"], v["in_force"])
                  for rid in ("p1", "s1", "o1") for v in get_all_versions(conn, rid)}
        assert stated == {
            f"{EVENT}@1": ("scheduled", "2027-01-15", "2027-01-15T14:00:00+00:00", True),
            f"{EVENT}@2": ("response_awaited", "2027-01-17", "2027-01-17T14:00:00+00:00", False),
            f"{EVENT}@3": ("rescheduled", "2027-01-17", "2027-01-17T14:00:00+00:00", True),
            f"{EVENT}@5#counterparty": ("counterparty_changed", None, None, None),
            f"{EVENT}@6": ("cancelled", "2027-01-17", None, False),
            f"{EVENT}@7": ("restored", "2027-01-22", None, True),
            f"{SERIES}@1": ("scheduled", "2026-12-11", "2026-12-11T20:00:00+00:00", True),
            f"{SERIES}@1#2026-12-18T20:00:00Z": ("occurrence_covered", "2026-12-18",
                                                 "2026-12-18T20:00:00+00:00", True),
            f"{OCCURRENCE}@2": ("response_awaited", "2026-12-19", None, False),
            f"{OCCURRENCE}@3": ("response_restored", "2026-12-18", "2026-12-18T20:00:00+00:00", True),
            f"{OCCURRENCE}@3#restored@2026-12-04T00:00:00Z": (
                "slot_restated", "2026-12-18", "2026-12-18T20:00:00+00:00", True),
        }
        # Who cancelled is the organiser the provider names, not an actor.
        assert [v["organizer"] for v in get_all_versions(conn, "p1")
                if v["change"] == "cancelled"] == ["counterparty"]

    def test_a_cited_revision_decides_declined_and_the_organizer(self, tmp_path) -> None:
        from olo.store import connect
        from olo.store import migrate as store_migrate
        pre_x1(tmp_path / "olo.db").close()
        conn = connect(tmp_path / "olo.db")
        store_migrate(conn)
        payload = {"event_id": "e1", "calendar_id": "owner@biz.example", "status": "confirmed",
                   "updated": "2026-12-06T10:00:00Z", "organizer_email": "alice@x.com",
                   "organizer_self": False, "start": "2027-01-17T14:00:00+00:00",
                   "attendees": [{"self": True, "response_status": "declined"}]}
        conn.execute("PRAGMA foreign_keys=OFF")        # no ingest run for a hand-made signal
        conn.execute("INSERT INTO signals (source, external_id, kind, occurred_at, payload,"
                     " content_sha256, schema_version, ingested_at, run_id)"
                     " VALUES (?,?,?,?,?,?,?,?,?)",
                     ("gcal_biz", "cal6", CAL, T.format(6), json.dumps(payload), "0" * 64, 1,
                      T.format(6), "run-1"))
        conn.execute("UPDATE commitment_versions SET actor_role='business' WHERE id=6")
        conn.commit()
        conn.execute("PRAGMA foreign_keys=ON")
        migrate(conn)
        v6 = next(v for v in get_all_versions(conn, "p1") if v["source_doc_id"] == f"{EVENT}@6")
        assert (v6["change"], v6["organizer"], v6["in_force"]) == ("declined", "counterparty", False)

    def test_the_records_state_is_the_providers_again(self, old) -> None:
        conn, _ = old
        migrate(conn)
        state = get_current_state(conn, "p1")
        # v4, the confirmation email that had replaced the slot, is history in legacy storage.
        assert (state["status"], state["scheduled_date"], state["contact_id"], state["version"]) == (
            "scheduled", "2027-01-22", CAROL, 7)
        assert (state["provider_key"], state["record_type"]) == (EVENT, "calendar.event")
        occ = get_current_state(conn, "o1")
        assert (occ["status"], occ["scheduled_start"]) == ("scheduled", "2026-12-18T20:00:00+00:00")

    def test_aliases_recurrence_and_reassignment_history_survive(self, old) -> None:
        conn, _ = old
        migrate(conn)
        from olo.ledger import alias_target, record_for_key
        from olo.series_state import occurrence_links, series_records
        assert record_for_key(conn, "gcal:other:e1") == "p1"
        assert alias_target(conn, "ical:uid-1@google.com") == "p1"
        assert series_records(conn) == {"s1"}
        assert occurrence_links(conn) == {"o1": (SERIES, "2026-12-18T20:00:00Z")}
        holders = [(v["change"], v["contact_id"]) for v in get_all_versions(conn, "p1")]
        assert holders[:3] == [("scheduled", ALICE), ("response_awaited", ALICE),
                               ("rescheduled", ALICE)]
        assert holders[3:] == [("counterparty_changed", CAROL), ("cancelled", CAROL),
                               ("restored", CAROL)]


class TestFreshness:
    def test_a_new_revision_after_migration_is_the_next_version_and_a_new_basis(self, old) -> None:
        from olo.executor.ledger_view import ledger_basis
        conn, _ = old
        migrate(conn)
        basis = ledger_basis(conn, "p1")
        res = record(conn, ProviderRevision(
            provider_key=EVENT, contact_id=CAROL, change="rescheduled",
            source_doc_id=f"{EVENT}@8", source_kind=CAL, occurred_at=T.format(8),
            slot_date="2027-01-23"), recorded_at=T.format(8))
        conn.commit()
        assert (res.outcome.value, res.version) == ("updated", 8)
        assert ledger_basis(conn, "p1") != basis
        # A new version's row id never repeats one moved to legacy storage.
        new_id = conn.execute("SELECT id FROM provider_record_versions WHERE version=8 AND"
                              " record_id='p1'").fetchone()[0]
        assert new_id > max(v[0] for v in VERSIONS)

    def test_one_record_per_provider_key_is_enforced_after_migration(self, old) -> None:
        """X0.5's index of the same name was on ``commitments``; the first migration, not only
        the next start, must leave the rule enforced on provider_records."""
        conn, _ = old
        migrate(conn)
        assert conn.execute("SELECT tbl_name FROM sqlite_master WHERE name='uk_provider_record'"
                            ).fetchone() == ("provider_records",)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO provider_records (id, provider_key, record_type, contact_id,"
                         " created_at) VALUES ('dup', ?, 'calendar.event', '', 'x')", (EVENT,))


class TestIdempotentAndFailClosed:
    def test_running_it_again_changes_nothing(self, old) -> None:
        conn, _ = old
        migrate(conn)
        once = dump(conn)
        assert migrate(conn) == {"migrated": False}
        assert dump(conn) == once

    def test_a_fresh_database_gets_the_tables_and_nothing_to_move(self, tmp_path) -> None:
        conn = sqlite3.connect(tmp_path / "new.db")
        assert migrate(conn) == {"migrated": False}
        assert conn.execute("SELECT COUNT(*) FROM provider_record_migrations").fetchone() == (0,)

    def test_two_records_holding_one_provider_key_change_nothing(self, old) -> None:
        conn, _ = old
        conn.execute("DROP INDEX uk_named_commitment")
        conn.execute("DROP INDEX uk_provider_record")
        conn.execute("INSERT INTO commitments VALUES ('p2', ?, 'meeting', ?, ?)",
                     (ALICE, EVENT, T.format(1)))
        conn.commit()
        before = dump(conn)
        with pytest.raises(LedgerIntegrityError, match="one provider key names several records"):
            migrate(conn)
        assert dump(conn) == before

    def test_an_orphan_version_changes_nothing(self, old) -> None:
        conn, _ = old
        conn.execute("UPDATE commitment_versions SET commitment_id='gone' WHERE id=14")
        conn.commit()
        before = dump(conn)
        with pytest.raises(LedgerIntegrityError, match="do not exist"):
            migrate(conn)
        assert dump(conn) == before

    def test_an_unknown_action_changes_nothing(self, old) -> None:
        conn, _ = old
        conn.execute("UPDATE commitment_versions SET action='forecast' WHERE id=3")
        conn.commit()
        before = dump(conn)
        with pytest.raises(LedgerIntegrityError, match="unknown action"):
            migrate(conn)
        assert dump(conn) == before

    def test_pre_x1_tables_recreated_after_migration_with_rows_are_refused(self, old) -> None:
        conn, _ = old
        migrate(conn)
        # The tables come back (the provider-key index's name is now provider_records').
        conn.executescript(PRE_X1.split("CREATE UNIQUE INDEX uk_provider_record")[0]
                           + PRE_X1.split("WHERE substr(business_key, 1, 5) = 'gcal:';")[1])
        conn.execute("INSERT INTO commitments VALUES ('late', ?, 'meeting', ?, ?)",
                     (ALICE, "gcal:x:late", T.format(9)))
        conn.commit()
        before = dump(conn)
        with pytest.raises(LedgerIntegrityError, match="recreated after migration"):
            migrate(conn)
        assert dump(conn) == before

    def test_a_database_older_than_the_counterparty_column_is_migrated(self, tmp_path) -> None:
        conn = pre_x1(tmp_path / "olo.db")
        conn.execute("ALTER TABLE commitment_versions DROP COLUMN contact_id")
        conn.execute("ALTER TABLE commitment_versions DROP COLUMN proposed_start")
        conn.commit()
        report = migrate(conn)
        assert (report["provider_versions"], report["legacy_versions"]) == (11, 3)
        # Each version takes its record's counterparty, the only one it could have had then.
        assert {v["contact_id"] for v in get_all_versions(conn, "s1")} == {ALICE}
