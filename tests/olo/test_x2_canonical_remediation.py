"""X2 Stage 2, increment 1 remediation: the defects both independent reviews of 75e2033069
reported, each reproduced through Olo's own paths (olo.canonical; Fable's R8–R13, R15).

* B1 — a message's records settle together: an operator's decision through either handle, a
  CRM or identifier resolution, and automatic re-settlement settle every record of the message
  in one transaction; a message no record of which was settled is checked across all its
  records before any is resolved (N2); no record is left ambiguous beside a settled one, and
  review asks once per message.
* B2 — a failed representation switch is recorded in pipeline health and degrades the run;
  nothing downstream acts on a switch not durably recorded.
* Basis — withheld while switched content is unreadable or a record's identity is pending.
* Conflicts — counted per message and address.

Synthetic data and in-process doubles only.
"""
from __future__ import annotations

import json

import pytest

from olo.canonical import Waiting, ambiguous_signals, basis, participant_conflicts, summary
from olo.memory.timeline import read_scoped
from tests.olo.test_x2_canonical import (A_ID, AT, B_ID, C_ID, held, lose_blob, message,
                                         people, sig)
from tests.olo.test_x2_participants import (ALICE, BOB, CAROL, DAVE, OWNER, SOURCE, crm,
                                            decide, dispute, pipeline, resolve, with_conn)

pytestmark = pytest.mark.not_integration

D_ID = "cid_da7e0000000000000004"


def statuses(p) -> dict:
    return dict(with_conn(p, lambda c: c.execute(
        "SELECT signal_id, identity_status FROM signal_resolution WHERE signal_id IN"
        " ('m1','c:m1')").fetchall()))


def ambiguous_count(p) -> int:
    from olo.health import backlog
    return with_conn(p, backlog)["operator"]["identity_ambiguous"]


def bcc_contested(tmp_path):
    """Alice in To, Carol in Bcc (content only), Carol in dispute: both records ambiguous."""
    p = pipeline(tmp_path)
    people(p)
    dispute(p, CAROL, B_ID)
    md, ct = message("m1", sent=True, to=(ALICE,), bcc=(CAROL,))
    p.run(md, ct)
    assert statuses(p) == {"m1": "ambiguous", "c:m1": "ambiguous"}
    return p


def carol_sees_own_bcc(p) -> bool:
    view = with_conn(p, lambda c: read_scoped(c, C_ID, sig("m1", content=True)))
    return CAROL in json.dumps(view["record"]["payload"].get("bcc") or [])


class TestOperatorDecisionSettlesTheWholeMessage:
    @pytest.mark.parametrize("handle", ["m1", "c:m1"])
    def test_a_decision_through_either_handle_settles_both_records_at_once(
            self, tmp_path, handle) -> None:
        from olo.participants import participants_of
        p = bcc_contested(tmp_path)
        decide(p.db, SOURCE, handle, C_ID)
        # Immediately: both records settled, Carol a Bcc participant who sees her own entry.
        assert statuses(p) == {"m1": "resolved", "c:m1": "resolved"}
        assert with_conn(p, lambda c: participants_of(c, SOURCE, "m1")) == {A_ID: "to",
                                                                             C_ID: "bcc"}
        assert carol_sees_own_bcc(p)
        assert with_conn(p, ambiguous_signals) == [] and ambiguous_count(p) == 0
        alice = with_conn(p, lambda c: read_scoped(c, A_ID, sig("m1", content=True)))
        assert CAROL not in json.dumps(alice)
        for _ in range(2):
            p.run()
        assert statuses(p) == {"m1": "resolved", "c:m1": "resolved"}
        assert with_conn(p, ambiguous_signals) == [] and ambiguous_count(p) == 0

    def test_an_address_contested_since_on_the_other_record_keeps_the_message_ambiguous(
            self, tmp_path) -> None:
        """N2 across records: Alice contested on both; Dave, unknown on the content at ingest,
        contested since; deciding Alice through the metadata settles nothing."""
        p = pipeline(tmp_path)
        people(p)
        dispute(p, ALICE, B_ID)
        md, ct = message("m1", sent=True, to=(ALICE,), bcc=(DAVE,))
        p.run(md, ct)
        crm(p.db, "crm1", AT, (D_ID, "Dave Dunn", (DAVE,)))
        dispute(p, DAVE, B_ID)
        decide(p.db, SOURCE, "m1", A_ID)
        assert statuses(p) == {"m1": "ambiguous", "c:m1": "ambiguous"}
        review = with_conn(p, ambiguous_signals)
        assert len(review) == 1 and review[0]["addresses"].get(DAVE, "x") is None
        p.run()
        assert statuses(p) == {"m1": "ambiguous", "c:m1": "ambiguous"}   # still asked

    def test_a_failure_while_settling_the_other_record_rolls_the_decision_back(
            self, tmp_path, monkeypatch) -> None:
        from olo import participants
        p = bcc_contested(tmp_path)
        real = participants.settle

        def failing(conn, **kw):
            if kw.get("signal_id") == "c:m1":
                raise RuntimeError("disk full")
            return real(conn, **kw)
        monkeypatch.setattr(participants, "settle", failing)
        with pytest.raises(RuntimeError):
            decide(p.db, SOURCE, "m1", C_ID)
        monkeypatch.undo()
        assert statuses(p) == {"m1": "ambiguous", "c:m1": "ambiguous"}
        assert with_conn(p, lambda c: c.execute(
            "SELECT COUNT(*) FROM signal_addresses WHERE decided_contact_id IS NOT NULL"
        ).fetchone()[0]) == 0
        decide(p.db, SOURCE, "m1", C_ID)                            # and then it can be made
        assert statuses(p) == {"m1": "resolved", "c:m1": "resolved"}


def test_a_resolved_dispute_settles_both_records_on_the_next_run(tmp_path) -> None:
    p = bcc_contested(tmp_path)
    resolve(p.db, CAROL, C_ID)
    p.run()
    assert statuses(p) == {"m1": "resolved", "c:m1": "resolved"}
    assert with_conn(p, ambiguous_signals) == [] and ambiguous_count(p) == 0
    p.run()
    assert statuses(p) == {"m1": "resolved", "c:m1": "resolved"}


def test_ambiguity_orphaned_beside_a_settled_record_is_settled(tmp_path) -> None:
    """A record left ambiguous beside a settled one (as 75e2033069 could leave it) is
    re-settled on the next run: a settled message is never ambiguous."""
    from olo.participants import record_participants
    p = bcc_contested(tmp_path)

    def as_left(c) -> None:
        c.execute("UPDATE signal_addresses SET disposition='participant', contact_id=?"
                  " WHERE signal_id='c:m1' AND email=?", (C_ID, CAROL))
        c.execute("UPDATE signal_resolution SET identity_status='resolved' WHERE"
                  " signal_id='c:m1'")
        record_participants(c, SOURCE, "c:m1", {A_ID: "to", C_ID: "bcc"})
        c.commit()
    with_conn(p, as_left)
    assert statuses(p) == {"m1": "ambiguous", "c:m1": "resolved"}
    p.run()
    assert statuses(p) == {"m1": "resolved", "c:m1": "resolved"}
    assert with_conn(p, ambiguous_signals) == [] and ambiguous_count(p) == 0


# ── B2: a failed representation switch ───────────────────────────────────────

def _health(p) -> dict:
    return {r[0]: r[1] for r in with_conn(p, lambda c: c.execute(
        "SELECT stage, status FROM pipeline_health WHERE source=?", (SOURCE,)).fetchall())}


@pytest.mark.parametrize("then_unreadable", [False, True])
def test_a_failed_switch_degrades_the_run_and_nothing_acts_on_it(
        tmp_path, monkeypatch, then_unreadable) -> None:
    p = pipeline(tmp_path)
    people(p)
    md, ct = message("m1", sent=True, to=(ALICE,))
    monkeypatch.setattr("olo.canonical.record_switches", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("disk full")))
    r = p.run(md, ct)
    monkeypatch.undo()
    assert r.degraded and any("canonical" in d for d in r.degraded)
    assert _health(p)["canonical"] == "failed"
    assert with_conn(p, lambda c: c.execute(
        "SELECT COUNT(*) FROM canonical_representation").fetchone()[0]) == 0
    # Fail closed: the content is not projected, and the metadata waits for the switch as it
    # would for its content (projecting it now would only retire it next run).
    assert sig("m1", content=True) not in held(p) and sig("m1") not in held(p)
    assert with_conn(p, summary)["unreadable_content"] == 0                  # no false report
    if then_unreadable:
        lose_blob(p, "m1")
    r = p.run()
    assert _health(p)["canonical"] == "ok"
    if then_unreadable:            # never switched: the metadata stays the basis
        assert sig("m1") in held(p) and sig("m1", content=True) not in held(p)
        assert with_conn(p, lambda c: basis(c, SOURCE, "m1")).representation == "metadata"
        assert with_conn(p, summary)["unreadable_content"] == 1
    else:                          # recorded now: content projected, metadata retired
        assert sig("m1", content=True) in held(p) and sig("m1") not in held(p)


# ── The discovery basis ───────────────────────────────────────────────────────

def test_the_basis_is_withheld_while_switched_content_is_unreadable(tmp_path) -> None:
    p = pipeline(tmp_path)
    people(p)
    p.run(*message("m1", sent=True, to=(ALICE,)))
    lose_blob(p, "m1")
    p.run()
    assert isinstance(with_conn(p, lambda c: basis(c, SOURCE, "m1")), Waiting)
    assert sig("m1") not in held(p)                                 # metadata never returns
    assert with_conn(p, summary)["unreadable_content"] == 1


def test_the_basis_is_withheld_while_a_records_identity_is_pending(tmp_path) -> None:
    p = pipeline(tmp_path)
    people(p)
    md, ct = message("m1", sent=True, to=(ALICE,), bcc=(BOB,))
    p.run(md)

    def crash(name: str) -> None:
        if name == "after_ingest":
            raise RuntimeError("power cut")
    with pytest.raises(RuntimeError):
        p.run(ct, _fault=crash)
    assert isinstance(with_conn(p, lambda c: basis(c, SOURCE, "m1")), Waiting)
    p.run()
    b = with_conn(p, lambda c: basis(c, SOURCE, "m1"))
    assert set(b.participants) == {A_ID, B_ID}


# ── Conflict counting ─────────────────────────────────────────────────────────

def test_historical_conflicts_are_counted_per_message_and_address(tmp_path) -> None:
    p = pipeline(tmp_path)
    people(p)
    for m in ("m1", "m2", "m3"):
        p.run(*message(m, sent=True, to=(ALICE, CAROL)))

    def as_before(c) -> None:
        for m in ("m1", "m2", "m3"):
            c.execute("UPDATE signal_addresses SET contact_id=? WHERE signal_id=? AND email=?",
                      (B_ID, f"c:{m}", ALICE))
        c.execute("UPDATE signal_addresses SET disposition='own', contact_id=NULL"
                  " WHERE signal_id='c:m1' AND email=?", (CAROL,))
        c.commit()
    with_conn(p, as_before)
    assert with_conn(p, participant_conflicts) == {"participant_vs_participant": 3,
                                                   "own_vs_participant": 1}


# ── Disposition-only re-settlement (architectural review of cfdde9a04d, R1) ─────

def _recorded(p, *msg_ids: str) -> dict:
    """Everything re-settlement writes for the messages' records: resolution (status, reason,
    updated), dispositions and participants."""
    ids = [h for m in msg_ids for h in (m, f"c:{m}")]
    marks = ",".join("?" * len(ids))

    def read(c) -> dict:
        return {
            "resolution": sorted(tuple(r) for r in c.execute(
                "SELECT signal_id, identity_status, identity_reason, updated_at FROM"
                f" signal_resolution WHERE signal_id IN ({marks})", ids)),
            "addresses": sorted(tuple(r) for r in c.execute(
                "SELECT signal_id, role, email, disposition, contact_id, decided_contact_id"
                f" FROM signal_addresses WHERE signal_id IN ({marks})", ids)),
            "participants": sorted(tuple(r) for r in c.execute(
                "SELECT signal_id, contact_id, role FROM signal_participants"
                f" WHERE signal_id IN ({marks})", ids)),
        }
    return with_conn(p, read)


def _disposition(p, signal_id: str, email: str) -> str:
    return with_conn(p, lambda c: c.execute(
        "SELECT disposition FROM signal_addresses WHERE signal_id=? AND email=?",
        (signal_id, email)).fetchone()[0])


def test_an_alias_learned_later_becomes_own_on_both_records_and_nothing_else_moves(
        tmp_path) -> None:
    """unknown → own on a settled two-record message: neither status nor participants change,
    yet the dispositions are committed (§6: settled again by the same rules), once.  Another
    message the change does not touch is not written at all."""
    from tests.olo.test_x2_participants import received_without_business
    alias = "desk@biz.example"
    p = pipeline(tmp_path)
    people(p)
    p.run(*message("m0", sent=True, to=(CAROL,), day=1),
          *message("m1", sent=False, frm=ALICE, to=(alias,), day=2),
          *message("m2", sent=False, frm=BOB, to=(OWNER,), day=3))
    assert statuses(p) == {"m1": "resolved", "c:m1": "resolved"}
    assert {_disposition(p, h, alias) for h in ("m1", "c:m1")} == {"unknown"}
    assert received_without_business(p) == 1
    m1_people, m2_before = _recorded(p, "m1")["participants"], _recorded(p, "m2")

    # The business sends from the alias: it is the business's from now on.
    p.run(*message("m3", sent=True, frm=alias, to=(CAROL,), day=4))
    assert {_disposition(p, h, alias) for h in ("m1", "c:m1")} == {"own"}
    assert statuses(p) == {"m1": "resolved", "c:m1": "resolved"}
    assert _recorded(p, "m1")["participants"] == m1_people          # A: from, unchanged
    assert received_without_business(p) == 0
    assert _recorded(p, "m2") == m2_before                          # untouched, not rewritten

    settled = _recorded(p, "m1", "m2")
    for _ in range(2):
        p.run()
    assert _recorded(p, "m1", "m2") == settled                      # committed once, not churned


def test_an_address_contested_since_is_recorded_on_an_ambiguous_message_by_the_run(
        tmp_path) -> None:
    """unknown → contested on a two-record message still ambiguous on another address: the
    run records it contested on both records (N2), so review asks about it before the operator
    decides the first; status and participants do not change."""
    p = pipeline(tmp_path)
    people(p)
    dispute(p, ALICE, B_ID)
    p.run(*message("m1", sent=True, to=(ALICE, DAVE)),
          *message("m2", sent=False, frm=BOB, to=(OWNER,), day=3))
    assert statuses(p) == {"m1": "ambiguous", "c:m1": "ambiguous"}
    assert {_disposition(p, h, DAVE) for h in ("m1", "c:m1")} == {"unknown"}
    m2_before = _recorded(p, "m2")

    crm(p.db, "crm1", AT, (D_ID, "Dave Dunn", (DAVE,)))
    dispute(p, DAVE, B_ID)
    p.run()
    assert {_disposition(p, h, DAVE) for h in ("m1", "c:m1")} == {"contested"}
    assert statuses(p) == {"m1": "ambiguous", "c:m1": "ambiguous"}
    assert _recorded(p, "m1")["participants"] == []
    assert DAVE not in json.dumps(with_conn(p, lambda c: c.execute(
        "SELECT contact_id FROM signal_participants WHERE signal_id IN ('m1','c:m1')"
    ).fetchall()))
    review = with_conn(p, ambiguous_signals)
    assert len(review) == 1 and set(review[0]["addresses"]) == {ALICE, DAVE}
    assert _recorded(p, "m2") == m2_before

    settled = _recorded(p, "m1", "m2")
    p.run()
    assert _recorded(p, "m1", "m2") == settled
