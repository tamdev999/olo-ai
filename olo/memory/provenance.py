"""The five provenance labels (specification §5, "Rules") and the label of a stored signal.

Provenance is recorded, not inferred: code sets it from where an item came from, never from
what it says.
"""
from __future__ import annotations

OWNER_STATED = "owner_stated"
COUNTERPARTY_STATED = "counterparty_stated"
PROVIDER_STATE = "provider_state"
DERIVED = "derived"
LEARNED = "learned"
LABELS = frozenset({OWNER_STATED, COUNTERPARTY_STATED, PROVIDER_STATE, DERIVED, LEARNED})

#: The kinds that are a provider's record of the business's own (a sent message, a mailbox
#: change, a calendar event or invitation, an invoice): every kind an adapter stores today that
#: no counterparty authored.  A kind not listed here — a received message, a call, or any kind a
#: future adapter adds — is ``counterparty_stated``: provenance fails closed (architectural
#: review, X1.1), so a new counterparty-authored kind can never pass as provider state.
_PROVIDER_STATE_KINDS = frozenset({
    "email.sent", "email.deleted", "email.labels_added", "email.labels_removed",
    "email.calendar", "calendar.event.changed", "calendar.event.cancelled", "invoice.created",
})


def signal_provenance(kind: str, payload: dict) -> str:
    """``provider_state`` for what a provider holds of the business's own (the listed kinds, and
    a full email the business sent); ``counterparty_stated`` for everything else: what a
    counterparty wrote or said, and any kind not listed."""
    if kind == "email.content":
        return (PROVIDER_STATE if payload.get("direction", "received") == "sent"
                else COUNTERPARTY_STATED)
    return PROVIDER_STATE if kind in _PROVIDER_STATE_KINDS else COUNTERPARTY_STATED
