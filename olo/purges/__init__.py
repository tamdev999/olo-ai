"""olo.purges — the owner's purge of content is a standing fact (Fable's A23–A35; specification
§6, Missing information).

* ``rule`` — what a purge covers: a message, or one revision of a calendar event.
* ``derived`` — the texts passes wrote, what each was shown, and which are withheld.
* ``provenance`` — which of them a purge reaches: those shown the message, or such a text.
* ``effects`` — what a purge records in its own transaction: those texts, the statements owed and
  the proposals superseded.
* ``reading`` — what a reader is given of a purged message's or event's stored records, and of
  what was written from them.
* ``reconcile`` — the removal of what an earlier build stored again, at every start.

Ingestion (olo.store) and the reconciliation ask the same rule, so what the first would withhold
is what the second removes.  Nothing lifts a purge: an owner-authorised restoration is not built.
"""
from olo.purges.derived import (
    DECISION,
    ITEM,
    PROMISES,
    Shown,
    Text,
    latest_purge,
    record,
    signals_shown,
    statement_of,
    withheld,
    wording_of,
)
from olo.purges.effects import record_effects, statement_owed, summary
from olo.purges.reading import (
    WITHHELD,
    WITHHELD_COMMITMENT,
    as_read,
    commitment_as_read,
    item_as_read,
    outcome_as_read,
    withheld_record,
)
from olo.purges.reconcile import copies_removed, reconcile
from olo.purges.rule import Copy, covered, message_of, purged

__all__ = [
    "DECISION",
    "ITEM",
    "PROMISES",
    "WITHHELD",
    "WITHHELD_COMMITMENT",
    "Copy",
    "Shown",
    "Text",
    "as_read",
    "commitment_as_read",
    "copies_removed",
    "covered",
    "item_as_read",
    "latest_purge",
    "message_of",
    "outcome_as_read",
    "purged",
    "reconcile",
    "record",
    "record_effects",
    "signals_shown",
    "statement_of",
    "statement_owed",
    "summary",
    "withheld",
    "withheld_record",
    "wording_of",
]
