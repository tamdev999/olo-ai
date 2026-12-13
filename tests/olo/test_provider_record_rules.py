"""Provider records: the rules every recorded provider revision obeys (X1, specification §5).

A provider record mirrors one provider object (a Google Calendar event).  ``olo.ledger.record``
writes what the provider says, deterministically: it refuses anything that is not a provider
revision, appends one version per revision and never rewrites one, finds a record by its
provider key (or an alias) only, refuses a revision for another counterparty until ``reassign``
records the change, and derives the record's state from its latest state version by UTC instant.
Any new version changes the executor's ledger basis, so a proposal built on an earlier version
is stale.

These replace the invariants of the retired actor/action ledger tests that still apply to
provider records.  UTC chronology with offset strings is in ``test_write_safety``; reassignment
and the one-key database rule in ``test_provider_records``; migration in
``test_provider_record_migration``.
"""
from __future__ import annotations

import sqlite3
from typing import Optional

import pytest

from olo.executor.ledger_view import ledger_basis
from olo.ledger import (
    CHANGES,
    COUNTERPARTY_CHANGED,
    CREATING_CHANGES,
    IN_FORCE_CHANGES,
    STATUS_AWAITING_RESPONSE,
    STATUS_CANCELLED,
    STATUS_SCHEDULED,
    OutcomeKind,
    ProviderRevision,
    add_alias,
    get_all_versions,
    get_current_state,
    is_valid_iso_date,
    migrate,
    reassign,
    record,
    record_for_key,
)
from olo.verified_reply import DraftRefused

pytestmark = pytest.mark.not_integration

KEY = "gcal:owner@biz.example:e1"
OTHER_KEY = "gcal:owner@biz.example:e2"
ALICE, BOB = "cid_alice", "cid_bob"
T = "2026-01-01T00:00:00+00:00"

# Slots (date, start): timed, timed, all-day.
A = ("2026-04-10", "2026-04-10T09:00:00-05:00")
B = ("2026-04-15", "2026-04-15T14:00:00-05:00")
C = ("2026-05-01", None)


@pytest.fixture()
def db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    yield conn
    conn.close()


def _at(i: int) -> str:
    return f"2026-04-01T{i:02d}:00:00+00:00"


def rev(change: str = "scheduled", doc: str = f"{KEY}@1", *, key: str = KEY,
        contact: str = ALICE, slot: tuple = A, at: str = _at(0), kind: Optional[str] = None,
        organizer: str = "business", notes: str = "") -> ProviderRevision:
    return ProviderRevision(
        provider_key=key, contact_id=contact, change=change, source_doc_id=doc,
        source_kind=kind or ("calendar.event.cancelled" if change == "cancelled"
                             else "calendar.event.changed"),
        occurred_at=at, slot_date=slot[0], slot_start=slot[1], organizer=organizer,
        notes=notes)


def play(db: sqlite3.Connection, steps: list[tuple[str, tuple]], *, key: str = KEY) -> str:
    """Record (change, slot) steps in order, one hour apart; the record's id."""
    rid = None
    for i, (change, slot) in enumerate(steps):
        res = record(db, rev(change, f"{key}@{i + 1}", key=key, slot=slot, at=_at(i)),
                     recorded_at=T)
        assert res.outcome in (OutcomeKind.CREATED, OutcomeKind.UPDATED), res.message
        rid = res.record_id
    return rid


def _count(db: sqlite3.Connection, table: str) -> int:
    return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def _reassign(db, rid: str, contact: str, doc: str = f"{KEY}@cp", at: str = _at(20)):
    return reassign(db, rid, contact, source_doc_id=doc, source_kind="calendar.event.changed",
                    occurred_at=at, recorded_at=T)


# ── Validation: anything that is not a provider revision is refused, nothing written ──

@pytest.mark.parametrize("override,field", [
    (dict(key="ORD-1"), "provider_key"),
    (dict(key="gcal:"), "provider_key"),
    (dict(kind="email.sent"), "source_kind"),
    (dict(kind="call.transcript"), "source_kind"),
    (dict(change="commit"), "change"),
    (dict(change="request_change"), "change"),
    (dict(change="counterparty_changed"), "change"),
    (dict(contact="ent_01ACME000000000000000000"), "contact_id"),
    (dict(organizer="customer"), "organizer"),
    (dict(doc=""), "source_doc_id"),
    (dict(at="2026-04-01T00:00:00"), "occurred_at"),
    (dict(at="2026-04-01"), "occurred_at"),
    (dict(at="yesterday"), "occurred_at"),
    (dict(slot=("2024-02-30", None)), "slot_date"),
    (dict(slot=("2026-13-01", None)), "slot_date"),
    (dict(slot=("April 10", None)), "slot_date"),
    (dict(slot=("2026/04/10", None)), "slot_date"),
    (dict(slot=(None, None)), "slot_date"),
    (dict(slot=("2026-04-10", "2026-04-10T09:00:00")), "slot_start"),
    (dict(slot=("2026-04-10", "2026-04-11T09:00:00+00:00")), "slot_start"),
    (dict(slot=("2026-04-10", "nine o'clock")), "slot_start"),
])
def test_a_revision_that_is_not_a_provider_revision_is_refused(db, override, field) -> None:
    res = record(db, rev(**override), recorded_at=T)
    assert res.outcome == OutcomeKind.INVALID
    assert res.record_id is None and res.version is None
    assert field in res.message
    assert _count(db, "provider_records") == 0
    assert _count(db, "provider_record_versions") == 0


def test_a_start_needs_the_date_it_falls_on(db) -> None:
    rid = play(db, [("scheduled", A)])
    res = record(db, rev("cancelled", f"{KEY}@2", slot=(None, A[1]), at=_at(1)), recorded_at=T)
    assert res.outcome == OutcomeKind.INVALID and "slot_start" in res.message
    assert len(get_all_versions(db, rid)) == 1


def test_a_record_type_other_than_a_calendar_event_is_refused(db) -> None:
    bad = ProviderRevision(KEY, ALICE, "scheduled", f"{KEY}@1", "calendar.event.changed",
                           _at(0), slot_date=A[0], record_type="delivery")
    res = record(db, bad, recorded_at=T)
    assert res.outcome == OutcomeKind.INVALID and "record_type" in res.message
    assert _count(db, "provider_records") == 0


def test_a_refused_revision_leaves_an_existing_record_as_it_was(db) -> None:
    rid = play(db, [("scheduled", A)])
    before = get_current_state(db, rid), get_all_versions(db, rid)
    for bad in (rev("rescheduled", f"{KEY}@2", slot=B, kind="email.sent", at=_at(1)),
                rev("rescheduled", f"{KEY}@3", slot=("2026-02-30", None), at=_at(2)),
                rev("commit", f"{KEY}@4", slot=B, at=_at(3))):
        assert record(db, bad, recorded_at=T).outcome == OutcomeKind.INVALID
    assert (get_current_state(db, rid), get_all_versions(db, rid)) == before


def test_shared_date_validator() -> None:
    assert is_valid_iso_date("2024-02-29")
    assert not is_valid_iso_date("2023-02-29")
    assert not is_valid_iso_date("20240229")
    assert not is_valid_iso_date(None)


# ── Creation: only a creating change makes a record ───────────────────────────

@pytest.mark.parametrize("change", sorted(CREATING_CHANGES))
def test_a_creating_change_creates_the_record_at_version_one(db, change: str) -> None:
    res = record(db, rev(change), recorded_at=T)
    assert res.outcome == OutcomeKind.CREATED and res.version == 1
    state = get_current_state(db, res.record_id)
    assert state["provider_key"] == KEY and state["record_type"] == "calendar.event"
    assert state["contact_id"] == ALICE and state["status"] == STATUS_SCHEDULED
    assert (state["scheduled_date"], state["scheduled_start"]) == A


@pytest.mark.parametrize("change", sorted(CHANGES - CREATING_CHANGES - {COUNTERPARTY_CHANGED}))
def test_a_non_creating_change_with_no_record_is_refused_and_forks_nothing(
        db, change: str) -> None:
    res = record(db, rev(change), recorded_at=T)
    assert res.outcome == OutcomeKind.INVALID and res.record_id is None
    assert _count(db, "provider_records") == 0
    assert _count(db, "provider_record_versions") == 0


def test_a_change_refused_before_its_record_existed_is_not_applied_later(db) -> None:
    early = record(db, rev("rescheduled", f"{KEY}@2", slot=B, at=_at(1)), recorded_at=T)
    assert early.outcome == OutcomeKind.INVALID
    created = record(db, rev("scheduled", f"{KEY}@1", slot=A, at=_at(0)), recorded_at=T)
    assert created.outcome == OutcomeKind.CREATED
    state = get_current_state(db, created.record_id)
    assert state["scheduled_date"] == A[0] and state["version"] == 1


# ── Append-only versions; idempotency by source document ──────────────────────

STEPS = [("scheduled", A), ("rescheduled", B), ("response_awaited", C),
         ("response_restored", C), ("cancelled", (C[0], None)), ("restored", A)]


def test_versions_are_append_only_and_numbered_in_order(db) -> None:
    snapshots = []
    rid = None
    for i, (change, slot) in enumerate(STEPS):
        res = record(db, rev(change, f"{KEY}@{i + 1}", slot=slot, at=_at(i)), recorded_at=T)
        rid = res.record_id
        versions = get_all_versions(db, rid)
        assert versions[:-1] == snapshots          # nothing earlier was rewritten
        assert res.version == len(versions) == i + 1
        snapshots = versions
    assert [v["version"] for v in snapshots] == list(range(1, len(STEPS) + 1))
    assert [v["source_doc_id"] for v in snapshots] == [f"{KEY}@{i}" for i in range(1, 7)]


def test_replaying_recorded_revisions_is_unchanged_and_duplicates_nothing(db) -> None:
    revs = [rev(c, f"{KEY}@{i + 1}", slot=s, at=_at(i)) for i, (c, s) in enumerate(STEPS)]
    first = [record(db, r, recorded_at=T) for r in revs]
    before = get_all_versions(db, first[0].record_id)
    again = [record(db, r, recorded_at="2027-01-01T00:00:00+00:00") for r in revs]
    assert [r.outcome for r in first] == [OutcomeKind.CREATED] + [OutcomeKind.UPDATED] * 5
    assert all(r.outcome == OutcomeKind.UNCHANGED for r in again)
    assert [(r.record_id, r.version) for r in again] == [(r.record_id, r.version) for r in first]
    assert get_all_versions(db, first[0].record_id) == before
    assert _count(db, "provider_records") == 1


def test_a_recorded_revision_is_never_restated_with_other_content(db) -> None:
    rid = play(db, [("scheduled", A)])
    res = record(db, rev("rescheduled", f"{KEY}@1", slot=B, notes="sig:gcal_biz:other", at=_at(5)),
                 recorded_at=T)
    assert (res.outcome, res.record_id, res.version) == (OutcomeKind.UNCHANGED, rid, 1)
    state = get_current_state(db, rid)
    assert state["scheduled_date"] == A[0] and state["change"] == "scheduled"
    assert state["notes"] == ""


def test_a_source_document_is_recorded_once_across_records(db) -> None:
    rid = play(db, [("scheduled", A)])
    res = record(db, rev("scheduled", f"{KEY}@1", key=OTHER_KEY, slot=B), recorded_at=T)
    assert (res.outcome, res.record_id) == (OutcomeKind.UNCHANGED, rid)
    assert record_for_key(db, OTHER_KEY) is None
    assert _count(db, "provider_records") == 1
    assert _count(db, "provider_record_versions") == 1


# ── Deterministic replay ──────────────────────────────────────────────────────

def _replay(revisions: list[ProviderRevision], recorded_at: str = T) -> tuple[dict, list]:
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    rid = None
    for r in revisions:
        rid = record(conn, r, recorded_at=recorded_at).record_id or rid
    state = get_current_state(conn, rid)
    versions = get_all_versions(conn, rid)
    conn.close()
    state.pop("id")
    return state, versions


def test_the_same_revisions_give_identical_state_and_history() -> None:
    revs = [rev(c, f"{KEY}@{i + 1}", slot=s, at=_at(i)) for i, (c, s) in enumerate(STEPS)]
    runs = [_replay(revs) for _ in range(3)]
    assert runs[1] == runs[0] and runs[2] == runs[0]


def test_recorded_at_does_not_change_the_state() -> None:
    revs = [rev("scheduled", f"{KEY}@1", slot=A, at=_at(0)),
            rev("rescheduled", f"{KEY}@2", slot=B, at=_at(1))]
    s1, _ = _replay(revs, "2026-01-01T00:00:00+00:00")
    s2, _ = _replay(revs, "2027-12-31T23:59:59+00:00")
    s1.pop("created_at"), s2.pop("created_at")
    assert s1 == s2 and s1["scheduled_date"] == B[0]


def test_arrival_order_does_not_change_the_state() -> None:
    early = rev("scheduled", f"{KEY}@1", slot=A, at=_at(1))
    late = rev("scheduled", f"{KEY}@2", slot=B, at=_at(3))
    in_order, _ = _replay([early, late])
    reversed_, versions = _replay([late, early])
    assert in_order["scheduled_date"] == reversed_["scheduled_date"] == B[0]
    assert {v["source_doc_id"] for v in versions} == {f"{KEY}@1", f"{KEY}@2"}


def test_an_older_revision_arriving_late_does_not_replace_the_current_one(db) -> None:
    rid = play(db, [("scheduled", A)])
    record(db, rev("rescheduled", f"{KEY}@2", slot=B, at=_at(9)), recorded_at=T)
    late = record(db, rev("cancelled", f"{KEY}@3", slot=(A[0], None), at=_at(5)), recorded_at=T)
    assert late.outcome == OutcomeKind.UPDATED and late.version == 3
    state = get_current_state(db, rid)
    assert state["status"] == STATUS_SCHEDULED and state["scheduled_date"] == B[0]
    assert state["version"] == 2


# ── Identity: one record per provider key, found by key or alias only ────────

def test_one_record_per_provider_key_and_keys_never_cross(db) -> None:
    e1 = play(db, [("scheduled", A), ("rescheduled", B)])
    e2 = play(db, [("scheduled", A)], key=OTHER_KEY)    # same counterparty, same slot
    assert e1 != e2
    assert record_for_key(db, KEY) == e1 and record_for_key(db, OTHER_KEY) == e2
    assert get_current_state(db, e2)["version"] == 1
    assert get_current_state(db, e2)["scheduled_date"] == A[0]
    again = record(db, rev("scheduled", f"{KEY}@9", slot=C, at=_at(9)), recorded_at=T)
    assert (again.outcome, again.record_id) == (OutcomeKind.UPDATED, e1)   # never a second
    assert _count(db, "provider_records") == 2
    row = db.execute("SELECT id, provider_key, record_type, contact_id, created_at"
                     " FROM provider_records WHERE id=?", (e1,)).fetchone()
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO provider_records VALUES (?,?,?,?,?)", ("other", *row[1:]))


def test_a_provider_key_held_as_an_alias_names_its_record(db) -> None:
    rid = play(db, [("scheduled", A)])
    alias = "gcal:owner@biz.example:e1-moved"
    assert add_alias(db, alias, rid, "provider_key", f"{KEY}@1", T)
    res = record(db, rev("scheduled", f"{alias}@1", key=alias, slot=B, at=_at(1)),
                 recorded_at=T)
    assert (res.outcome, res.record_id, res.version) == (OutcomeKind.UPDATED, rid, 2)
    assert record_for_key(db, alias) == rid
    assert _count(db, "provider_records") == 1
    other = play(db, [("scheduled", A)], key=OTHER_KEY)
    assert not add_alias(db, alias, other, "provider_key", f"{OTHER_KEY}@1", T)
    assert record_for_key(db, alias) == rid


# ── Counterparty: a revision for another counterparty is refused until reassign ──

@pytest.mark.parametrize("other", [BOB, ""])
def test_a_revision_for_another_counterparty_is_refused_until_reassigned(db, other) -> None:
    rid = play(db, [("scheduled", A)])
    refused = record(db, rev("rescheduled", f"{KEY}@2", contact=other, slot=B, at=_at(1)),
                     recorded_at=T)
    assert refused.outcome == OutcomeKind.INVALID and "reassign" in refused.message
    assert len(get_all_versions(db, rid)) == 1
    assert get_current_state(db, rid)["contact_id"] == ALICE

    assert _reassign(db, rid, other).outcome == OutcomeKind.UPDATED
    applied = record(db, rev("rescheduled", f"{KEY}@3", contact=other, slot=B, at=_at(21)),
                     recorded_at=T)
    assert (applied.outcome, applied.record_id) == (OutcomeKind.UPDATED, rid)
    stale = record(db, rev("rescheduled", f"{KEY}@4", contact=ALICE, slot=C, at=_at(22)),
                   recorded_at=T)
    assert stale.outcome == OutcomeKind.INVALID
    assert [v["contact_id"] for v in get_all_versions(db, rid)] == [
        ALICE, other or None, other or None]


def test_a_change_of_counterparty_changes_no_state(db) -> None:
    """The change of counterparty states nothing, and the earlier counterparty's state is not
    the new one's (Fable, X1 remediation F2): until a version of the new counterparty's own,
    the record has no current state."""
    rid = play(db, [("scheduled", A), ("response_awaited", B)])
    before = get_current_state(db, rid)
    assert _reassign(db, rid, BOB).outcome == OutcomeKind.UPDATED
    after = get_current_state(db, rid)
    assert after.pop("contact_id") == BOB and before["change"] == "response_awaited"
    assert (after["change"], after["status"], after["slot_date"]) == (None, None, None)
    assert [v["change"] for v in get_all_versions(db, rid)][:2] == [
        "scheduled", "response_awaited"]
    cp = get_all_versions(db, rid)[-1]
    assert (cp["change"], cp["in_force"], cp["slot_date"], cp["slot_start"]) == (
        "counterparty_changed", None, None, None)


# ── State: derived from the latest state version, in provider terms ──────────

_SCHEDULED, _AWAITING, _CANCELLED = STATUS_SCHEDULED, STATUS_AWAITING_RESPONSE, STATUS_CANCELLED
_NONE = (None, None)


@pytest.mark.parametrize("steps,status,scheduled,slot,held", [
    pytest.param([("scheduled", A)], _SCHEDULED, A, A, _NONE, id="scheduled"),
    pytest.param([("occurrence_covered", A)], _SCHEDULED, A, A, _NONE, id="occurrence_covered"),
    pytest.param([("scheduled", A), ("rescheduled", B)], _SCHEDULED, B, B, _NONE,
                 id="rescheduled"),
    pytest.param([("scheduled", A), ("recurrence_changed", A)], _SCHEDULED, A, A, _NONE,
                 id="recurrence_changed"),
    pytest.param([("scheduled", A), ("response_awaited", B)], _AWAITING, _NONE, B, A,
                 id="response_awaited_new_slot"),
    pytest.param([("scheduled", A), ("response_awaited", A)], _AWAITING, _NONE, A, A,
                 id="response_awaited_same_slot"),
    pytest.param([("scheduled", A), ("rescheduled", B), ("response_awaited", C)], _AWAITING,
                 _NONE, C, B, id="held_is_the_last_slot_held"),
    pytest.param([("scheduled", A), ("response_awaited", B), ("response_restored", B)],
                 _SCHEDULED, B, B, _NONE, id="response_restored"),
    pytest.param([("scheduled", A), ("cancelled", (A[0], None))], _CANCELLED, _NONE,
                 (A[0], None), _NONE, id="cancelled"),
    pytest.param([("scheduled", A), ("cancelled", _NONE)], _CANCELLED, _NONE, _NONE, _NONE,
                 id="cancelled_without_a_slot"),
    pytest.param([("scheduled", A), ("declined", A)], _CANCELLED, _NONE, A, _NONE,
                 id="declined"),
    pytest.param([("scheduled", A), ("response_awaited", B), ("cancelled", (B[0], None))],
                 _CANCELLED, _NONE, (B[0], None), _NONE, id="cancelled_while_awaiting"),
    pytest.param([("scheduled", A), ("cancelled", (A[0], None)), ("restored", C)],
                 _SCHEDULED, C, C, _NONE, id="restored"),
])
def test_state_follows_the_latest_provider_change(db, steps, status, scheduled, slot,
                                                  held) -> None:
    rid = play(db, steps)
    state = get_current_state(db, rid)
    assert state["status"] == status
    assert (state["scheduled_date"], state["scheduled_start"]) == scheduled
    assert (state["slot_date"], state["slot_start"]) == slot
    assert (state["held_date"], state["held_start"]) == held
    assert state["change"] == steps[-1][0] and state["version"] == len(steps)
    versions = get_all_versions(db, rid)
    assert [v["in_force"] for v in versions] == [c in IN_FORCE_CHANGES for c, _ in steps]
    assert [(v["slot_date"], v["slot_start"]) for v in versions] == [s for _, s in steps]


def test_a_version_states_the_provider_only(db) -> None:
    rid = play(db, [("scheduled", A)])
    record(db, rev("cancelled", f"{KEY}@2", slot=(A[0], None), at=_at(1),
                   organizer="counterparty", notes="sig:gcal_biz:s2"), recorded_at=T)
    v = get_all_versions(db, rid)[-1]
    assert (v["change"], v["organizer"], v["contact_id"], v["source_kind"], v["notes"]) == (
        "cancelled", "counterparty", ALICE, "calendar.event.cancelled", "sig:gcal_biz:s2")
    retired = {"actor_role", "action", "is_confirmed", "confirmed_date", "proposed_date",
               "prior_confirmed_date", "thread_id"}
    assert not retired & set(v)
    assert not retired & set(get_current_state(db, rid))


def test_an_unknown_record_has_no_state(db) -> None:
    assert get_current_state(db, "no-such-record") is None


# ── Freshness: every new version changes the executor's ledger basis ─────────

def test_every_new_version_changes_the_ledger_basis(db) -> None:
    seen: list[str] = []
    rid = None
    for i, (change, slot) in enumerate(STEPS):
        rid = record(db, rev(change, f"{KEY}@{i + 1}", slot=slot, at=_at(i)),
                     recorded_at=T).record_id
        seen.append(ledger_basis(db, rid))
    assert _reassign(db, rid, BOB).outcome == OutcomeKind.UPDATED
    seen.append(ledger_basis(db, rid))
    assert len(set(seen)) == len(seen) == len(STEPS) + 1


def test_a_version_ordered_before_the_current_state_still_changes_the_basis(db) -> None:
    rid = play(db, [("scheduled", A), ("rescheduled", B)])
    before = ledger_basis(db, rid)
    late = record(db, rev("cancelled", f"{KEY}@3", slot=(A[0], None), at="2026-03-01T00:00:00Z"),
                  recorded_at=T)
    assert late.outcome == OutcomeKind.UPDATED
    assert get_current_state(db, rid)["scheduled_date"] == B[0]
    assert ledger_basis(db, rid) != before


def test_refused_and_replayed_revisions_leave_the_basis_unchanged(db) -> None:
    rid = play(db, [("scheduled", A)])
    before = ledger_basis(db, rid)
    record(db, rev("scheduled", f"{KEY}@1", slot=B, at=_at(4)), recorded_at=T)       # replay
    record(db, rev("rescheduled", f"{KEY}@2", contact=BOB, slot=B, at=_at(5)), recorded_at=T)
    record(db, rev("rescheduled", f"{KEY}@3", kind="email.sent", slot=B, at=_at(6)),
           recorded_at=T)
    assert _reassign(db, rid, ALICE).outcome == OutcomeKind.UNCHANGED
    assert ledger_basis(db, rid) == before


def test_the_ledger_basis_of_no_record_is_refused(db) -> None:
    with pytest.raises(DraftRefused):
        ledger_basis(db, "no-such-record")
