"""olo.purges — the owner's purge of content is a standing fact (Fable's A23–A27; specification
§6, Missing information).

* ``rule`` — what a purge covers: a message, or one revision of a calendar event.
* ``reading`` — what a reader is given of a purged message's or event's stored records.
* ``reconcile`` — the removal of what an earlier build stored again, at every start.

Ingestion (olo.store) and the reconciliation ask the same rule, so what the first would withhold
is what the second removes.  Nothing lifts a purge: an owner-authorised restoration is not built.
"""
from olo.purges.reading import as_read
from olo.purges.reconcile import copies_removed, reconcile
from olo.purges.rule import Copy, covered, message_of, purged

__all__ = [
    "Copy",
    "as_read",
    "copies_removed",
    "covered",
    "message_of",
    "purged",
    "reconcile",
]
