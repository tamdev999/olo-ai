"""olo/discovery/deciders.py — Jev and generative triage behind the accepted judging and
statement-writing interfaces (olo.discovery.passes ``Judge`` and ``Writer``; specification
§6, Jev and Generative triage; Fable's U1–U7).

**Each pass asks Jev first.**  Jev answers the pass's questions (olo.discovery.questions) on
that pass's own context.  A probability strictly beyond a threshold of the set in force
concludes its question (olo.discovery.thresholds); everything else goes to one triage call
for the pass (olo.discovery.triage).  With no set in force — before calibration — Jev
concludes nothing and triage decides every question (U3); Jev's probabilities are still
recorded (U6).  Jev unavailable, over budget or refused: triage decides, and the record says
which (U6).  Triage failing gives no answer: the signal stays undecided and is retried (S2).

* **Shared pass.**  Work: Jev beyond the opening threshold opens; Jev beyond the dismissal
  threshold concludes "no work" only where Jev may dismiss (M7) — and then, if Jev also
  settled every candidate and the promise question, no triage call is made.  Otherwise triage answers what
  Jev left: work in three values (``cannot_tell`` opens work, U2), the candidates Jev did not
  settle, and the promise; it always writes the statement and reason, since Jev cannot
  write.  A ``cannot_tell`` it gives no statement opens work under the fixed ``CHECK``, marked as
  the rule's wording (A22); a ``work`` with none is no answer.  Urgency is Jev's when Jev
  answered, else triage's level.
* **Participant pass.**  Same-matter only, on the participant's context; triage is asked only
  about the candidates Jev did not settle, and answers with item IDs.  Its probabilities go to
  the record and into no other request (M2).
* **Every conclusion is recorded**, per question and, for same-matter, per candidate: who drew
  it and, for Jev, the threshold it passed.
* **Selection and restatement.**  Triage alone: Jev has no question for them.
* **Gaps (A13, A17, A21).**  A participant told of a gap in their own record is asked the work
  question by triage alone: Jev's probability never settles it.  Jev is never shown a gap fact, so
  its probabilities are exactly those of a pass with no gap, and are recorded where they always
  are (U6); the gap goes to that participant's triage request only.
* **A validated answer is used again (A16)** for an identical basis (olo.models.answers): each
  question to Jev or triage is looked up first, and an answer is kept once discovery has accepted the
  pass it belongs to.

Code compares probabilities only with thresholds, never with each other (S2).
"""
from __future__ import annotations

import sqlite3
from typing import Optional, Protocol

from olo.discovery import questions, triage
from olo.discovery.candidates import Context
from olo.discovery.evidence import (
    ANSWERED,
    NOT_ASKED,
    REFUSED,
    UNAVAILABLE,
    Conclusion,
    JevEvidence,
    PassEvidence,
    TriageEvidence,
)
from olo.discovery.passes import (
    CHECK,
    ParticipantAnswer,
    ParticipantRequest,
    RestateRequest,
    SelectionAnswer,
    SelectionRequest,
    SharedAnswer,
    SharedRequest,
)
from olo.discovery.thresholds import NONE, QUESTIONS, ThresholdSet, band, in_force
from olo.models.answers import AnswerBook, Asked, Kept
from olo.models.generative import Completion
from olo.models.jev import JevAnswer, Question
from olo.models.shapes import Shape
from olo.models.transport import ModelError, Refused

__all__ = [
    "ModelJudge",
    "ModelWriter",
    "model_judge",
]

#: The reason recorded when Jev's "no work" settles a pass without triage.  Whether the
#: signal was dismissed or only informed items is the decision's (decision_evidence).
JEV_NO_WORK = "Jev: no work, beyond the no-work threshold in force."


class Generative(Protocol):
    def complete(self, purpose: str, system: str, user: str, shape: Shape) -> Completion: ...


class Jev(Protocol):
    @property
    def model(self) -> str: ...

    def ask(self, purpose: str, state: object,
            questions: dict[str, Question]) -> JevAnswer: ...


def _ask_triage(client: Generative, request: triage.Request,
                asked: Optional[Asked] = None, book: Optional[AnswerBook] = None,
                detail: object = None) -> tuple[dict, str, str]:
    """``(the typed answer, the model, its build)``: kept for this basis, or asked for now."""
    configured = getattr(client, "model", "")
    kept = book.find(asked, request.prompt, configured, detail) if book else None
    if kept is not None:
        return request.shape.validate(kept.value), kept.model, kept.build
    done = client.complete(request.purpose, triage.SYSTEM, request.user, request.shape)
    if book is not None:
        book.offer(asked, request.prompt, configured, detail,
                   Kept(done.value, done.model, done.build))
    return done.value, done.model, done.build


def _triage_same(judge_ids: tuple[str, ...], named: object) -> list[Conclusion]:
    """Triage's per-candidate conclusions: each candidate it was asked about."""
    if not set(named) <= set(judge_ids):
        raise Refused("triage named an item it was not asked about")
    return [Conclusion("same", i in named, "triage", item=i) for i in judge_ids]


class ModelJudge:
    """``Judge`` over Jev (optional) and triage, under one threshold set (or none)."""

    def __init__(self, triage_client: Generative, jev: Optional[Jev] = None,
                 thresholds: Optional[ThresholdSet] = None,
                 answers: Optional[AnswerBook] = None) -> None:
        if thresholds is not None and (jev is None or thresholds.jev_model != jev.model):
            raise ValueError("a threshold set applies only to the Jev version it names")
        self.triage, self.jev, self.thresholds = triage_client, jev, thresholds
        self.answers = answers

    def accept(self, asked: Optional[Asked]) -> None:
        """Discovery's checks on this question's answer all passed: keep it."""
        if self.answers is not None:
            self.answers.accept(asked)

    def reject(self, asked: Optional[Asked]) -> None:
        if self.answers is not None:
            self.answers.reject(asked)

    @property
    def _version(self) -> str:
        return self.thresholds.version if self.thresholds else NONE

    def _jev(self, purpose: str, context: Context, asked: dict[str, Question],
             basis: Optional[Asked]) -> tuple[JevEvidence, Optional[dict[str, float]]]:
        """Jev on the request's context alone: never a gap fact (A21)."""
        if self.jev is None or not asked:
            return JevEvidence(NOT_ASKED, self.jev.model if self.jev else "",
                               questions.VERSION), None
        try:
            answer = self._jev_answer(purpose, questions.state(context), asked, basis)
        except Refused:
            return JevEvidence(REFUSED, self.jev.model, questions.VERSION), None
        except ModelError:
            return JevEvidence(UNAVAILABLE, self.jev.model, questions.VERSION), None
        return (JevEvidence(ANSWERED, answer.model, questions.VERSION,
                            tuple(sorted(answer.values.items()))), answer.values)

    def _jev_answer(self, purpose: str, state: dict, asked: dict[str, Question],
                    basis: Optional[Asked]) -> JevAnswer:
        """Jev's answer kept for this basis, or asked for now.  The client has checked all of it
        (olo.models.jev), so it is kept at once: triage failing afterwards voids nothing."""
        detail = sorted(asked)
        kept = self.answers.find(basis, questions.VERSION, self.jev.model, detail) \
            if self.answers else None
        if kept is not None:
            return JevAnswer(kept.model, kept.value)
        answer = self.jev.ask(purpose, state, asked)
        if self.answers is not None:
            self.answers.offer(basis, questions.VERSION, self.jev.model, detail,
                               Kept(answer.values, answer.model, ""))
            self.answers.accept(basis)
        return answer

    def _band(self, values: Optional[dict[str, float]], name: str, question: str) -> str:
        if values is None or self.thresholds is None:
            return "between"
        high, low = (getattr(self.thresholds, f) for f in QUESTIONS[question])
        return band(values[name], high, low)

    def _threshold(self, question: str, yes: bool) -> Optional[float]:
        return getattr(self.thresholds, QUESTIONS[question][0 if yes else 1])

    def _candidates(self, context: Context, values: Optional[dict[str, float]]
                    ) -> tuple[set[str], tuple[str, ...], list[Conclusion]]:
        """``(confirmed by Jev, left to triage, Jev's per-candidate conclusions)``; those
        below the low threshold are neither confirmed nor asked."""
        bands = {c.item_id: self._band(values, questions.same_name(c.item_id), "same")
                 for c in context.candidates}
        settled = [Conclusion("same", b == "high", "jev", self._threshold("same", b == "high"),
                              i) for i, b in bands.items() if b != "between"]
        return ({i for i, b in bands.items() if b == "high"},
                tuple(i for i, b in bands.items() if b == "between"), settled)

    def shared(self, request: SharedRequest) -> SharedAnswer:
        context = request.context
        jev, values = self._jev("jev shared", context,
                                questions.shared(context, request.business_side),
                                request.basis)
        conclusions: list[Conclusion] = []
        may_dismiss = (request.jev_may_dismiss and self.thresholds is not None
                       and self.thresholds.work_dismiss is not None)
        work: Optional[bool] = None
        settled = self._band(values, "work", "work")
        if settled == "high" or (settled == "low" and may_dismiss):
            work = settled == "high"
            conclusions.append(Conclusion("work", work, "jev", self._threshold("work", work)))
        confirmed, judge_ids, same = self._candidates(context, values)
        conclusions += same
        promise: Optional[bool] = None
        ask_promise = False
        if request.business_side:
            said = self._band(values, "promise", "promise")
            if said == "between":
                ask_promise = True
            else:
                promise = said == "high"
                conclusions.append(Conclusion("promise", promise, "jev",
                                              self._threshold("promise", promise)))
        if work is False and not judge_ids and not ask_promise:
            return SharedAnswer(False, values["urgency"], "", JEV_NO_WORK,
                                frozenset(confirmed), "jev", promise,
                                PassEvidence(jev, None, self._version, tuple(conclusions)))
        request_ = triage.shared(context, work=work, judge_ids=judge_ids,
                                 ask_promise=ask_promise, jev_may_dismiss=may_dismiss)
        value, model, build = _ask_triage(
            self.triage, request_, request.basis, self.answers,
            [work, judge_ids, ask_promise, may_dismiss])
        conclusions += _triage_same(judge_ids, value["same_matter"])
        by = "jev" if work is not None else "triage"
        if work is None:
            work = value["work"] != "no_work"                   # U2: cannot tell opens work
            conclusions.append(Conclusion("work", work, "triage"))
        if ask_promise:
            promise = value["promise"] != "no_promise"
            conclusions.append(Conclusion("promise", promise, "triage"))
        typed = tuple((k, value[k]) for k in ("work", "promise", "same_matter", "urgency")
                      if k in value)
        evidence = PassEvidence(jev, TriageEvidence(typed, value["reason"], model,
                                                    request_.prompt, build),
                                self._version, tuple(conclusions))
        urgency = values["urgency"] if values is not None else triage.URGENCY[value["urgency"]]
        statement = value["statement"] if work else ""
        unworded = value.get("work") == "cannot_tell" and not statement    # A22
        return SharedAnswer(work, urgency, CHECK if unworded else statement,
                            value["reason"], frozenset(confirmed | set(value["same_matter"])),
                            by, promise, evidence, unworded)

    def participant(self, request: ParticipantRequest) -> ParticipantAnswer:
        context = request.context
        jev, values = self._jev("jev participant", context, questions.participant(context),
                                request.basis)
        confirmed, judge_ids, conclusions = self._candidates(context, values)
        said: Optional[TriageEvidence] = None
        work: Optional[str] = None
        if judge_ids or request.gaps:
            request_ = triage.participant(context, judge_ids, request.gaps)
            value, model, build = _ask_triage(self.triage, request_, request.basis,
                                              self.answers, [judge_ids])
            conclusions += _triage_same(judge_ids, value["same_matter"])
            confirmed |= set(value["same_matter"])
            typed = (("same_matter", value["same_matter"]),)
            if request.gaps:                         # A13: asked of triage alone
                work = value["work"]
                typed += (("work", work),)
                conclusions.append(Conclusion("work", work != "no_work", "triage"))
            said = TriageEvidence(typed, value.get("reason", ""), model, request_.prompt, build)
        return ParticipantAnswer(frozenset(confirmed), PassEvidence(
            jev, said, self._version, tuple(conclusions)), work)

    def select(self, request: SelectionRequest) -> SelectionAnswer:
        request_ = triage.select(request.context)
        value, model, build = _ask_triage(
            self.triage, request_, request.basis, self.answers,
            sorted(c.item_id for c in request.context.candidates))
        return SelectionAnswer(value["merges"], value["answers"], TriageEvidence(
            (("merges", value["merges"]), ("answers", value["answers"])), "", model,
            request_.prompt, build))


class ModelWriter:
    """``Writer`` over triage: an expanded item's statement (E4)."""

    def __init__(self, triage_client: Generative) -> None:
        self.triage = triage_client

    def restate(self, request: RestateRequest) -> tuple[str, str]:
        value, *_ = _ask_triage(self.triage, triage.restate(request.now, request.signals))
        if not value["statement"]:
            raise Refused("triage wrote no statement")
        return value["statement"], value["reason"]


def model_judge(conn: sqlite3.Connection, triage_client: Generative,
                jev: Optional[Jev] = None) -> ModelJudge:
    """A judge under the threshold set in force for *jev*'s version, if any, which uses a
    validated answer again for an identical basis (A16)."""
    return ModelJudge(triage_client, jev, in_force(conn, jev.model) if jev else None,
                      AnswerBook(conn))
