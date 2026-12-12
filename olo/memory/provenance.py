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

#: Kinds whose text a counterparty wrote (or spoke) when it was received.
_COUNTERPARTY_AUTHORED = frozenset({"email.received", "call.transcript"})


def signal_provenance(kind: str, payload: dict) -> str:
    """``counterparty_stated`` for what a counterparty wrote or said (a received message, a
    call); ``provider_state`` for what a provider holds of the business's own (a sent
    message, a calendar event, an invoice)."""
    if kind == "email.content":
        return (PROVIDER_STATE if payload.get("direction", "received") == "sent"
                else COUNTERPARTY_STATED)
    return COUNTERPARTY_STATED if kind in _COUNTERPARTY_AUTHORED else PROVIDER_STATE
