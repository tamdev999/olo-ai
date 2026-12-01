"""The business side of the first action (olo.draft_action): which commitments a draft may answer,
and the ledger fingerprint the operator's approval is bound to.  The executor side and the OS
boundary are in test_executor_isolation.py."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from olo.draft_action import DraftRefused, draft_proposal, ledger_basis
from olo.executor import protocol
from olo.ledger import LedgerEvent, apply_to_commitment, get_current_state
from olo.store import connect
from tests.olo.live_agent import turn


@pytest.fixture()
def ledger(tmp_path, monkeypatch):
    from hermes_cli import plugins

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    plugins._reset_plugin_managers_for_tests()
    with turn.business(home):
        pass
    plugins._reset_plugin_managers_for_tests()
    conn = connect(home / "olo" / "olo.db")
    yield conn
    conn.close()


def _cid(conn, key: str) -> str:
    return conn.execute(
        "SELECT id FROM commitments WHERE business_key=?", (key,)
    ).fetchone()[0]


def test_only_a_pending_customer_reschedule_can_be_drafted(ledger) -> None:
    proposal = draft_proposal(
        ledger, _cid(ledger, "ORD-2"), subject="Re: ORD-2", body="Yes.", thread_id=""
    )
    assert proposal["recipient"] == turn.ALICE and proposal["business_id"] == turn.BIZ
    assert isinstance(
        protocol.parse(protocol.canonical_json(proposal).encode()), protocol.Propose
    )
    for key in (
        "ORD-1",
        "ORD-3",
        "ORD-4",
    ):  # confirmed after a change, cancelled, simply confirmed
        with pytest.raises(DraftRefused, match="no pending customer reschedule"):
            draft_proposal(
                ledger, _cid(ledger, key), subject="x", body="y", thread_id=""
            )


def test_the_basis_changes_with_any_new_ledger_version(ledger) -> None:
    cid = _cid(ledger, "ORD-2")
    before = ledger_basis(ledger, cid)
    assert ledger_basis(ledger, cid) == before
    s = get_current_state(ledger, cid)
    now = datetime.now(UTC).isoformat()
    apply_to_commitment(
        ledger,
        LedgerEvent(
            event_type=s["event_type"],
            contact_id=s["contact_id"],
            business_key="ORD-2",
            source_doc_id="sig:t",
            source_kind="email.sent",
            occurred_at=now,
            actor_role="business",
            action="confirm_change",
            confirmed_date=s["pending_proposed_date"],
            prior_confirmed_date=s["scheduled_date"],
        ),
        cid,
        recorded_at=now,
    )
    assert ledger_basis(ledger, cid) != before
    with pytest.raises(DraftRefused):
        draft_proposal(ledger, cid, subject="x", body="y", thread_id="")
