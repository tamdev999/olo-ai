"""olo/discovery/questions.py — Jev's four generic questions and the state they are asked on
(specification §6, Jev: "The questions").

None names a capability, a topic or a kind of sender.  Each refers to the state by path, as
Jev's documentation advises, and is plain and positive:

| Name           | Primitive | Question                                                   |
| ``work``       | Noul      | The message requires the business to act or reply           |
| ``same:<id>``  | Noul      | The message concerns the same matter as candidate *i*'s work |
| ``urgency``    | Score     | How urgent the message is                                   |
| ``promise``    | Noul      | The business makes a promise in the message (business-side) |

The state is exactly one request's context (olo.discovery.candidates.Context): what that
request's readers may see and nothing else, so a participant's questions are asked on that
participant's context alone (M2).  Question names are not shown to Jev; an item ID in a name
reveals nothing the state does not already show.
"""
from __future__ import annotations

import dataclasses

from olo.discovery.candidates import Context
from olo.models.jev import Noul, Question, Score

__all__ = [
    "VERSION",
    "participant",
    "same_name",
    "shared",
    "state",
]

#: Recorded with every answer (U6): a change of wording is a new version.
VERSION = "olo-jev-questions/1"

WORK = Noul("The message in `signal` requires the business to act or reply.")
URGENCY = Score("How urgent the message in `signal` is for the business.",
                ("It can wait, or needs nothing from the business.",
                 "It should be handled within a few days.",
                 "It should be handled today.",
                 "It needs the business's attention now."))
PROMISE = Noul("The business makes a promise in the message in `signal`.")


def same_name(item_id: str) -> str:
    return f"same:{item_id}"


def _same(index: int) -> Noul:
    return Noul(f"The message in `signal` concerns the same matter as the work item stated in"
                f" `candidates[{index}]`.")


def state(context: Context, gaps: tuple = ()) -> dict:
    """The request's context as Jev's state, with the gaps in the party's record when their own
    pass has any (A12)."""
    told = {"gaps": [dataclasses.asdict(g) for g in gaps]} if gaps else {}
    return {**dataclasses.asdict(context), **told}


def _candidates(context: Context) -> dict[str, Question]:
    return {same_name(c.item_id): _same(i) for i, c in enumerate(context.candidates)}


def shared(context: Context, business_side: bool) -> dict[str, Question]:
    """The shared pass: work, urgency, one same-matter question per candidate, and the promise
    question on a message the business wrote."""
    questions: dict[str, Question] = {"work": WORK, "urgency": URGENCY, **_candidates(context)}
    if business_side:
        questions["promise"] = PROMISE
    return questions


def participant(context: Context) -> dict[str, Question]:
    """A participant pass: one same-matter question per candidate it may see."""
    return _candidates(context)
