"""olo/discovery/wording.py — the wordings discovery's own rules supply.

None is written by a model, and none depends on what a message says: every reader may be given
one, whatever the owner purges (Fable's A29), and one stands wherever a model's words may not.
"""
from __future__ import annotations

from olo.boundary import PRECEDES

__all__ = ["CHECK", "FIXED", "JEV_NO_WORK", "KEPT", "NOT_CONCLUDED", "STOPPED_REASON"]

#: A13, A17, A22, A31: work opened with no statement of the model's own, or one no longer
#: readable, is stated as this.  Everyone the item serves may read it.
CHECK = "Check whether this message needs a reply."
NOT_CONCLUDED = "A participant pass did not conclude that nothing is needed."
KEPT = "kept by its answering item"
JEV_NO_WORK = "Jev: no work, beyond the no-work threshold in force."
#: M4: the only reason a stopped shared item states.
STOPPED_REASON = "Related activity needs a person's review before this continues."

FIXED = frozenset({"", CHECK, NOT_CONCLUDED, KEPT, JEV_NO_WORK, STOPPED_REASON, PRECEDES})
