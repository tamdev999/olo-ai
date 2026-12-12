"""What the executor reads from the ledger for a reply, on the business built by the real worker
(``tests.olo.live_agent.turn``): the ledger fingerprint an approval is bound to
(``olo.executor.ledger_view.ledger_basis``), the customer's one verified address and the reply in
the thread of the customer's own Gmail message (``olo.verified_reply``).  The executor side and
the OS boundary are in test_executor_isolation.py; the Gmail checks in test_reply_threading.py.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from olo.executor.ledger_view import ledger_basis
from olo.ledger import OutcomeKind, ProviderRevision, get_current_state, record
from olo.store import connect
from olo.verified_reply import DraftRefused, Mailbox, customer_email, reply_to_message
from tests.olo.live_agent import turn
from tests.olo.test_s5_pipeline import OWNER, SOURCE

REPLY = f"Re: {turn.ORD2_SUBJECT}"
#: The mailbox ``turn.business`` reads its mail from.
MAILBOX = Mailbox(OWNER, SOURCE)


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
        "SELECT id FROM provider_records WHERE provider_key=?", (key,)
    ).fetchone()[0]


def test_the_basis_changes_with_any_new_ledger_version(ledger) -> None:
    cid = _cid(ledger, turn.ORD2_KEY)
    before = ledger_basis(ledger, cid)
    assert ledger_basis(ledger, cid) == before
    s = get_current_state(ledger, cid)
    now = datetime.now(UTC).isoformat()
    # The business accepts the event at the slot it awaits a response at.
    applied = record(
        ledger,
        ProviderRevision(
            provider_key=turn.ORD2_KEY,
            contact_id=s["contact_id"],
            change="rescheduled",
            source_doc_id=f"{turn.ORD2_KEY}@{now}",
            source_kind="calendar.event.changed",
            occurred_at=now,
            slot_date=s["slot_date"],
            organizer="business",
        ),
        recorded_at=now,
    )
    assert (applied.outcome, applied.record_id) == (OutcomeKind.UPDATED, cid)
    assert ledger_basis(ledger, cid) != before


def test_a_revoked_address_is_not_a_recipient(ledger) -> None:
    cid = _cid(ledger, turn.ORD2_KEY)
    contact = get_current_state(ledger, cid)["contact_id"]
    assert customer_email(ledger, contact) == turn.ALICE
    ledger.execute(
        "UPDATE contact_identifiers SET revoked_at='2026-12-01T00:00:00Z'"
        " WHERE contact_id=? AND identifier_type='email'",
        (contact,),
    )
    ledger.commit()
    with pytest.raises(DraftRefused, match="has 0 email addresses"):
        customer_email(ledger, contact)


def test_the_reply_goes_in_the_thread_of_the_customers_message(ledger) -> None:
    contact = get_current_state(ledger, _cid(ledger, turn.ORD2_KEY))["contact_id"]
    doc = f"gmail:{turn.ORD2_REQUEST_ID}"
    reply = reply_to_message(
        ledger, contact, doc, recipient=turn.ALICE, subject=REPLY, mailbox=MAILBOX
    )
    request = f"<{turn.ORD2_REQUEST_ID}@m>"
    assert reply == {
        "mode": "thread",
        "source": "gmail_biz",
        "message_id": turn.ORD2_REQUEST_ID,
        "thread_id": turn.ORD2_THREAD,
        "in_reply_to": request,
        "references": [request],
    }
    # Gmail threads a reply by its subject too: one that drops it is refused, not misfiled.
    with pytest.raises(DraftRefused, match="keeps its subject"):
        reply_to_message(
            ledger, contact, doc, recipient=turn.ALICE, subject="x", mailbox=MAILBOX
        )
