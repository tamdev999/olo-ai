"""olo/discovery/passes.py — judging one canonical signal in separate passes and turning the
typed answers into one atomic effect (Fable's W4–W6, M2, M3, M5, M7, S1–S3, E4, K3, K4).

The judge (Jev and generative triage, built later; deterministic doubles until then) answers
typed requests only.  Code decides nothing about meaning: it gathers by hard keys, keeps each
context to what its readers may see, and applies rules to the typed answers.

* **Participant passes** run first, one per outside party with candidates not every member may
  read: the signal as that party sees it, their own facts and candidates.  Only item IDs leave
  a participant pass (``ParticipantAnswer`` has no text); no two parties' private material is
  ever in one request.
* **The shared pass** sees only what every member of the signal's audience may see.  It says
  whether work exists, how urgent it is, and writes the statement and reason; it confirms its
  own candidates.  It is told only whether Jev may dismiss (M7) — never why.
* **Reach (M3)** is code's: each confirmed item is answered, informed or stopped safely by the
  rules of ``olo.discovery.audience.reach``.
* **Selection (S1–S3).**  Several eligible items: one request in the author's view (or the
  shared view when the author is the business or no outside party) may merge equal-audience
  items, then names the item the message responds to, or "equally applicable".  Only then
  does code break the tie: unfinished first, audience equal to the signal's, opened
  earliest, lowest ID.  A failed or invalid answer is no tie: nothing is written and the
  signal stays owed.
* **Reconsideration (W6, M5, R5, K3; Fable's T1–T6).**  A signal an item answers keeps it, at a
  new version: it never opens a second item, and its answering item changes only by a merge.
  The item's audience follows the parties settlement or an upgrade newly made visible.  The
  passes still run on the signal as it now is, the answering item not among the candidates:
  what they confirm is informed or stopped safely by the reach rules (M3, M4, K4), and an
  answering item of equal audience may merge with it — through selection (S1), and only
  while the answering item keeps its audience (one signal matching two items does not prove
  them the same; a newly expanded item is compared at a later signal).  An undetermined or
  hidden item whose signal now has a kind holds only that signal, so it is matched as the
  signal: an equal-audience answering item merges with it in this decision, before
  restatement (T1–T3).  "No work" never closes an unfinished item; a finished one stays
  finished with nothing merged into it, or is reopened when there is work.  With no
  candidate in any context an unfinished item keeps the signal without a request.
* **Owed (T6).**  ``decision_owed``: olo.canonical's triggers, and a change of audience kind on
  a signal an undetermined or hidden item answers.
* **Restatement (E4).**  An expanded item is restated from the signals its whole new audience
  may see; the writer never receives the old statement, reasons or proposals.  It is a step
  of its own, retried on failure, and matches nothing.
* **Answers are checked (S2, W7).**  A malformed answer, a field of the wrong type, a merge or
  choice outside what was shown, or a Jev dismissal where none is allowed is no answer: nothing
  is written and the signal stays owed.  Merges that chain into one survivor are written once.
* **Two deciders (Fable's U1–U7).**  Every "work" and "promise" conclusion is checked against
  its decider (olo.discovery.evidence.conclusive): Jev concludes only strictly beyond a
  threshold of the set in force for its version, and never "no" without a low threshold or
  where it may not dismiss (M7); triage dismisses only by its explicit typed "no work", with
  its reason.  A message the business wrote always has a promise answer, and no other
  message has one (U7).  Each candidate's same-matter conclusion is checked the same way and
  must agree with the items confirmed.  The decision's evidence — the decision, its decider,
  the set in force ("none" included), Jev's probabilities or why it gave none, triage's typed
  answers with model and prompt versions, each conclusion — is written with the decision
  (``decision_evidence``).
"""
from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Optional, Protocol

from olo.discovery.audience import (
    BUSINESS,
    Kind,
    Reach,
    SignalAudience,
    reach,
)
from olo.discovery.candidates import (
    Context,
    GatherConfig,
    Gathering,
    SignalView,
    gather,
    selection_view,
    shared_signals,
    view_context,
    words,
)
from olo.discovery.effects import Effect, NewItem, Restatement, apply
from olo.discovery.evidence import Inconclusive, PassEvidence, TriageEvidence, conclusive
from olo.discovery.items import (
    HANDOFF_ONLY,
    ItemVersion,
    answering_item,
    blocked,
    current,
    expands,
)

__all__ = [
    "EQUALLY_APPLICABLE",
    "Judge",
    "Outcome",
    "ParticipantAnswer",
    "ParticipantRequest",
    "RestateRequest",
    "SelectionAnswer",
    "SelectionRequest",
    "SharedAnswer",
    "SharedRequest",
    "Writer",
    "decision_owed",
    "discover",
    "restate",
]

EQUALLY_APPLICABLE = "equally applicable"
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SharedRequest:
    context: Context
    #: M7: whether Jev alone may dismiss this signal.  The reason is never given.
    jev_may_dismiss: bool
    #: The business wrote the message: the promise question is asked (U7).
    business_side: bool = False


@dataclass(frozen=True)
class SharedAnswer:
    work: bool
    urgency: float
    statement: str
    reason: str
    same_matter: frozenset[str]
    #: Who decided whether there is work: ``jev`` or ``triage``.
    by: str
    #: Business-side messages only (U7): whether the business makes a promise.
    promise: Optional[bool] = None
    #: What each decider was asked and said (U1–U6).
    evidence: Optional[PassEvidence] = None


@dataclass(frozen=True)
class ParticipantRequest:
    context: Context


@dataclass(frozen=True)
class ParticipantAnswer:
    """Item IDs only: no free text leaves a participant pass.  Its evidence goes to the record
    alone, never into another request (M2, U6)."""
    same_matter: frozenset[str]
    evidence: Optional[PassEvidence] = None


@dataclass(frozen=True)
class SelectionRequest:
    context: Context


@dataclass(frozen=True)
class SelectionAnswer:
    merges: tuple[tuple[str, str], ...]
    #: The item the message responds to, or ``EQUALLY_APPLICABLE``.
    answers: str
    evidence: Optional[TriageEvidence] = None


@dataclass(frozen=True)
class RestateRequest:
    now: str
    signals: tuple[SignalView, ...]


class Judge(Protocol):
    def shared(self, request: SharedRequest) -> SharedAnswer: ...

    def participant(self, request: ParticipantRequest) -> ParticipantAnswer: ...

    def select(self, request: SelectionRequest) -> SelectionAnswer: ...


class Writer(Protocol):
    def restate(self, request: RestateRequest) -> tuple[str, str]: ...


@dataclass(frozen=True)
class Outcome:
    """``decided``, ``stale`` (judge again), ``undecided`` (a failed or invalid answer: retried),
    ``waiting`` (a candidate is blocked, E3) or ``not_owed``."""
    status: str
    decision: str = ""
    item: Optional[str] = None
    why: str = ""


class _Invalid(Exception):
    """A judge's answer outside its request: the signal stays undecided."""


# ── Asking ───────────────────────────────────────────────────────────────────

def _names(value: object) -> bool:
    return isinstance(value, frozenset) and all(isinstance(v, str) for v in value)


def _pairs(value: object) -> bool:
    return isinstance(value, tuple) and all(
        isinstance(p, tuple) and len(p) == 2 and all(isinstance(v, str) for v in p)
        for p in value)


def _of(value: object, kind: type) -> bool:
    return value is None or isinstance(value, kind)


#: Each answer type's field shapes: an answer that does not have them is no answer.
_SHAPES: dict[type, Callable[[object], bool]] = {
    SharedAnswer: lambda a: (isinstance(a.work, bool) and isinstance(a.urgency, (int, float))
                             and not isinstance(a.urgency, bool)
                             and isinstance(a.statement, str) and isinstance(a.reason, str)
                             and _names(a.same_matter) and isinstance(a.by, str)
                             and _of(a.promise, bool) and _of(a.evidence, PassEvidence)),
    ParticipantAnswer: lambda a: _names(a.same_matter) and _of(a.evidence, PassEvidence),
    SelectionAnswer: lambda a: (_pairs(a.merges) and isinstance(a.answers, str)
                                and _of(a.evidence, TriageEvidence)),
}


def _ask(call: Callable, request: object, kind: type) -> object:
    try:
        answer = call(request)
    except Exception as exc:                        # a failed model call is no answer
        raise _Invalid(f"{type(exc).__name__}") from exc
    if not isinstance(answer, kind) or not _SHAPES[kind](answer):
        raise _Invalid("malformed answer")
    return answer


def _ids(context: Context) -> frozenset[str]:
    return frozenset(c.item_id for c in context.candidates)


def _same_matter(conn: sqlite3.Connection, confirmed: frozenset[str], shown: frozenset[str],
                 evidence: Optional[PassEvidence]) -> None:
    """Each recorded same-matter conclusion is one its decider may draw (a Jev conclusion
    beyond a threshold in force) on a candidate shown, and agrees with the answer."""
    for c in evidence.same_matter() if evidence else ():
        if c.item not in shown or (c.item in confirmed) != c.yes:
            raise _Invalid("a same-matter conclusion contradicts the answer")
        try:
            conclusive(conn, "same", c.yes, c.by, evidence, item=c.item)
        except Inconclusive as exc:
            raise _Invalid(str(exc)) from None


def _participants(conn: sqlite3.Connection, judge: Judge, g: Gathering) -> frozenset[str]:
    confirmed: set[str] = set()
    for _, context in sorted(g.private.items()):
        answer = _ask(judge.participant, ParticipantRequest(context), ParticipantAnswer)
        if not answer.same_matter <= _ids(context):
            raise _Invalid("participant pass named an item it was not shown")
        _same_matter(conn, answer.same_matter, _ids(context), answer.evidence)
        confirmed |= answer.same_matter
    return frozenset(confirmed)


def _shared(conn: sqlite3.Connection, judge: Judge, g: Gathering,
            may_dismiss: bool) -> SharedAnswer:
    business = g.audience.author == BUSINESS
    answer = _ask(judge.shared, SharedRequest(g.shared, may_dismiss, business), SharedAnswer)
    if (answer.promise is not None) != business:     # U7: asked on exactly these messages
        raise _Invalid("a business-side message without its promise answer" if business
                       else "a promise answer on a message the business did not write")
    if not answer.same_matter <= _ids(g.shared) or not 0.0 <= answer.urgency <= 1.0:
        raise _Invalid("shared pass answer out of range")
    if answer.work and not answer.statement.strip():
        raise _Invalid("work without a statement")
    if not answer.work and not answer.reason.strip():
        raise _Invalid("no work without its reason")
    _same_matter(conn, answer.same_matter, _ids(g.shared), answer.evidence)
    promise = answer.evidence.conclusion("promise") if answer.evidence else None
    try:                                              # U1–U3, U7, M7
        conclusive(conn, "work", answer.work, answer.by, answer.evidence, may_dismiss)
        if answer.promise is not None:
            conclusive(conn, "promise", answer.promise, promise.by if promise else "",
                       answer.evidence)
    except Inconclusive as exc:
        raise _Invalid(str(exc)) from None
    return answer


# ── Rules over typed answers ─────────────────────────────────────────────────

def _audience(conn: sqlite3.Connection, item: ItemVersion) -> frozenset[str]:
    from olo.discovery.items import _as_identified, _identified
    return _as_identified(item.audience, _identified(conn, item.item_id))


def _reach(conn: sqlite3.Connection, source: str, canonical: str, sig: SignalAudience,
           item: ItemVersion) -> Optional[Reach]:
    from olo.discovery.candidates import linked
    link = item.kind == Kind.NONE and linked(conn, source, canonical, item.item_id)
    return reach(sig, item.kind, _audience(conn, item), link)


def _tie_break(conn: sqlite3.Connection, sig: SignalAudience,
               items: list[ItemVersion]) -> ItemVersion:
    """S1 step 4, only on "equally applicable": unfinished before finished; audience equal to
    the signal's; opened earliest; lowest ID."""
    return min(items, key=lambda i: (i.finished, _audience(conn, i) != sig.members,
                                     i.opened_at, i.item_id))


def _merged(merges: tuple[tuple[str, str], ...], items: dict[str, ItemVersion]
            ) -> dict[str, str]:
    """Where each item ends after *merges* (W7: the earlier-opened survives)."""
    ends = {i: i for i in items}
    for a, b in merges:
        keep, gone = sorted((items[ends[a]], items[ends[b]]),
                            key=lambda v: (v.opened_at, v.item_id))
        for k, v in ends.items():
            if v == gone.item_id:
                ends[k] = keep.item_id
    return ends


def _mergeable(conn: sqlite3.Connection, a: ItemVersion, b: ItemVersion) -> bool:
    from olo.discovery.audience import equal_audiences
    from olo.discovery.candidates import items_linked
    return equal_audiences(a.kind, _audience(conn, a), b.kind, _audience(conn, b),
                           a.kind == Kind.NONE and items_linked(conn, a.item_id, b.item_id))


def _selection(conn: sqlite3.Connection, judge: Judge, source: str, canonical: str,
               sig: SignalAudience, shown: list[ItemVersion], now: str
               ) -> tuple[tuple[tuple[str, str], ...], dict[str, str], str]:
    """One S1 request over *shown*: ``(merges, where each item ends, the answer)``, checked."""
    context = view_context(conn, source, canonical, selection_view(sig), shown, now)
    answer = _ask(judge.select, SelectionRequest(context), SelectionAnswer)
    items = {i.item_id: i for i in shown}
    if any(a not in items or b not in items or a == b for a, b in answer.merges):
        raise _Invalid("selection merged an item it was not shown")
    if not all(_mergeable(conn, items[a], items[b]) for a, b in answer.merges):
        raise _Invalid("selection merged items of unequal audience")
    if answer.answers != EQUALLY_APPLICABLE and answer.answers not in items:
        raise _Invalid("selection named no shown item")
    return answer.merges, _merged(answer.merges, items), answer.answers


def _select(conn: sqlite3.Connection, judge: Judge, source: str, canonical: str,
            sig: SignalAudience, eligible: list[ItemVersion], now: str
            ) -> tuple[tuple[tuple[str, str], ...], str, list[str]]:
    """``(merges, answering item, items informed instead)``."""
    if len(eligible) == 1:
        return (), eligible[0].item_id, []
    merges, ends, said = _selection(conn, judge, source, canonical, sig, eligible, now)
    items = {i.item_id: i for i in eligible}
    standing = sorted(set(ends.values()))
    chosen = (_tie_break(conn, sig, [items[i] for i in standing]).item_id
              if said == EQUALLY_APPLICABLE else ends[said])
    return merges, chosen, [i for i in standing if i != chosen]


@dataclass
class _Plan:
    decision: str = "no_work"
    merges: tuple[tuple[str, str], ...] = ()
    opens: Optional[NewItem] = None
    answers: Optional[str] = None
    reopen: bool = False
    informs: tuple[str, ...] = ()
    stops: tuple[str, ...] = ()


def _classify(conn: sqlite3.Connection, source: str, canonical: str, sig: SignalAudience,
              confirmed: frozenset[str]) -> dict[Reach, list[ItemVersion]]:
    out: dict[Reach, list[ItemVersion]] = {r: [] for r in Reach}
    for item_id in sorted(confirmed):
        item = current(conn, item_id)
        found = _reach(conn, source, canonical, sig, item)
        if found is Reach.STOP and item.finished:
            continue                                   # M4: finished items unaffected
        if found is not None:
            out[found].append(item)
    return out


def _fresh(conn: sqlite3.Connection, judge: Judge, g: Gathering, source: str,
           canonical: str, now: str) -> tuple[_Plan, str]:
    """A signal no item answers: judged afresh (W4, M2, M3, M7, S1–S3)."""
    sig = g.audience
    private = _participants(conn, judge, g)
    shared = _shared(conn, judge, g, may_dismiss=not (g.open_work or private))
    sorted_ = _classify(conn, source, canonical, sig, shared.same_matter | private)
    plan = _Plan(stops=tuple(i.item_id for i in sorted_[Reach.STOP]))
    informs = [i.item_id for i in sorted_[Reach.INFORM]]
    eligible = sorted_[Reach.ANSWER]
    if not shared.work:
        plan.informs = tuple(sorted(informs + [i.item_id for i in eligible]))
        plan.decision = "informed" if plan.informs or plan.stops else "no_work"
        return plan, shared.reason
    if eligible:
        plan.merges, plan.answers, others = _select(conn, judge, source, canonical, sig,
                                                    eligible, now)
        plan.reopen = current(conn, plan.answers).finished
        plan.decision = "reopened" if plan.reopen else "answered"
        informs += others
    else:
        plan.opens = NewItem(sig.kind, sig.members, shared.statement, shared.reason)
        plan.decision = "opened"
    plan.informs = tuple(sorted(set(informs) - {plan.answers}))
    return plan, shared.reason


def _last_judged(conn: sqlite3.Connection, source: str, canonical: str
                 ) -> tuple[Optional[Kind], frozenset[str]]:
    row = conn.execute("SELECT audience_kind, audience FROM work_decisions WHERE source=? AND"
                       " canonical_id=? ORDER BY seq DESC LIMIT 1",
                       (source, canonical)).fetchone()
    return (Kind(row[0]), frozenset(json.loads(row[1]))) if row else (None, frozenset())


def _settled_addresses(conn: sqlite3.Connection, source: str, canonical: str
                       ) -> dict[str, str]:
    """``address:<email>`` → the contact it is now settled to, on this message's records."""
    from olo.canonical import records
    from olo.discovery.audience import address_member
    ids = [r[0] for r in records(conn, source, canonical).values()]
    marks = ",".join("?" * len(ids)) or "''"
    return {address_member(e): c for e, c in conn.execute(
        f"SELECT email, contact_id FROM signal_addresses WHERE source=? AND signal_id IN"
        f" ({marks}) AND disposition='participant' AND contact_id IS NOT NULL",
        (source, *ids))}


def _restatement(conn: sqlite3.Connection, item_id: str, source: str, canonical: str,
                 sig: SignalAudience) -> Optional[Restatement]:
    """M5, K3: the parties settlement or an upgrade made newly visible on this signal, against
    the audience it was last judged for (an address since settled is the same party)."""
    from olo.discovery.audience import contact_member
    last_kind, last = _last_judged(conn, source, canonical)
    known = _settled_addresses(conn, source, canonical)
    before = frozenset(contact_member(known[m]) if m in known else m for m in last)
    added = sig.members - before
    item = current(conn, item_id)
    kind = sig.kind if last_kind != sig.kind else item.kind
    if not added and kind == item.kind and not (known.keys() & item.audience):
        return None
    return Restatement(item_id, kind, added, known)


def _ids_of(items: list[ItemVersion]) -> list[str]:
    return [i.item_id for i in items]


def _equal_to_signal(conn: sqlite3.Connection, source: str, canonical: str,
                     sig: SignalAudience, item: ItemVersion) -> bool:
    """T3: *item*'s audience is the one a newly identified item takes from this signal."""
    from olo.discovery.audience import equal_audiences
    from olo.discovery.candidates import linked
    return equal_audiences(sig.kind, sig.members, item.kind, _audience(conn, item),
                           item.kind == Kind.NONE and linked(conn, source, canonical,
                                                             item.item_id))


def _merging(conn: sqlite3.Connection, judge: Judge, g: Gathering, item: ItemVersion,
             equal: list[ItemVersion], identified: bool, source: str, canonical: str,
             now: str) -> tuple[tuple[tuple[str, str], ...], list[str]]:
    """``(merges, equal items left apart — informed)``.  A newly identified item merges with
    the one S1 selects (T3); an item that keeps its audience is compared with them in one
    selection, which may merge it (S1, W7) — the signal stays its (W6)."""
    sig = g.audience
    if identified:
        merges, chosen, others = _select(conn, judge, source, canonical, sig, equal, now)
        return merges + ((item.item_id, chosen),), others
    merges, ends, _ = _selection(conn, judge, source, canonical, sig, [item, *equal], now)
    return merges, [i.item_id for i in equal if ends[i.item_id] != ends[item.item_id]]


def _joined(item_id: str, merges: tuple[tuple[str, str], ...]) -> frozenset[str]:
    """*item_id* and every item *merges* join with it, directly or through a chain — not the
    pairs merged only with each other."""
    joined = {item_id}
    grown = True
    while grown:
        grown = False
        for a, b in merges:
            if (a in joined) != (b in joined):
                joined |= {a, b}
                grown = True
    return frozenset(joined)


def _reconsider(conn: sqlite3.Connection, judge: Judge, g: Gathering, item: ItemVersion,
                change: Optional[Restatement], source: str, canonical: str, now: str
                ) -> tuple[_Plan, str]:
    """W6, R5, M3, M4, K3 (T1–T3): the answering item keeps the signal; the passes judge the
    signal as it now is against every other candidate."""
    sig = g.audience
    plan = _Plan(answers=item.item_id, decision="kept")
    if not item.finished and not (g.shared.candidates or g.private):
        return plan, "kept by its answering item"
    private = _participants(conn, judge, g)
    shared = _shared(conn, judge, g, may_dismiss=False)
    found = _classify(conn, source, canonical, sig, shared.same_matter | private)
    plan.stops = tuple(_ids_of(found[Reach.STOP]))
    informs = _ids_of(found[Reach.INFORM])
    identified = item.kind in HANDOFF_ONLY and sig.kind not in HANDOFF_ONLY
    widened = blocked(item) or (change is not None and expands(
        conn, change.item_id, change.kind, change.added, change.identified))
    equal = [] if (item.finished and not shared.work) or (widened and not identified) else [
        x for x in found[Reach.ANSWER]
        if (_equal_to_signal(conn, source, canonical, sig, x) if identified
            else _mergeable(conn, item, x))]
    informs += [x.item_id for x in found[Reach.ANSWER] if x not in equal]
    if equal:
        plan.merges, apart = _merging(conn, judge, g, item, equal, identified, source,
                                      canonical, now)
        informs += apart
    plan.reopen = shared.work
    if shared.work and item.finished and all(
            current(conn, i).finished for i in _joined(item.item_id, plan.merges)):
        plan.decision = "reopened"
    plan.informs = tuple(sorted(set(informs) - {item.item_id}))
    return plan, shared.reason


def decision_owed(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[str]:
    """Why a decision on this canonical signal is owed now, or None: olo.canonical.owed's
    triggers, and (T6) a change of audience kind on a signal an undetermined or hidden item
    answers — a Bcc recipient found to be the business's own adds no participant.  Like
    owed's, T6's trigger waits while the signal is not decidable (olo.canonical.decidable)."""
    from olo.canonical import decidable, owed
    from olo.discovery.audience import signal_audience
    why = owed(conn, source, canonical)
    if why:
        return why
    if decidable(conn, source, canonical) is None:
        return None
    prior = answering_item(conn, source, canonical)
    if prior is None or current(conn, prior).kind not in HANDOFF_ONLY:
        return None
    last_kind, _ = _last_judged(conn, source, canonical)
    sig = signal_audience(conn, source, canonical)
    if sig is not None and last_kind is not None and sig.kind != last_kind:
        return "audience kind changed"
    return None


# ── The record ───────────────────────────────────────────────────────────────

class _Recorder:
    """The judge, with each answer kept in the order asked, for the decision's evidence."""

    def __init__(self, judge: Judge) -> None:
        self._judge = judge
        self.shared_answers: list[SharedAnswer] = []
        self.participants: list[ParticipantAnswer] = []
        self.selections: list[SelectionAnswer] = []

    def shared(self, request: SharedRequest) -> SharedAnswer:
        answer = self._judge.shared(request)
        self.shared_answers.append(answer)
        return answer

    def participant(self, request: ParticipantRequest) -> ParticipantAnswer:
        answer = self._judge.participant(request)
        self.participants.append(answer)
        return answer

    def select(self, request: SelectionRequest) -> SelectionAnswer:
        answer = self._judge.select(request)
        self.selections.append(answer)
        return answer

    def record(self, g: Gathering) -> dict:
        """``decider``, ``thresholds``, ``jev_model`` and ``evidence`` for the Effect."""
        from olo.discovery.evidence import dumps
        shared = self.shared_answers[-1] if self.shared_answers else None
        ev = shared.evidence if shared else None
        # Participant passes run in party order (``_participants``).
        evidence = {
            "shared": None if shared is None else {
                "work": shared.work, "by": shared.by, "promise": shared.promise,
                "evidence": ev},
            "participants": {party: answer.evidence for party, answer
                             in zip(sorted(g.private), self.participants)},
            "selections": [answer.evidence for answer in self.selections],
        }
        return {"decider": shared.by if shared else "rule",
                "thresholds": ev.thresholds if ev else "",
                "jev_model": ev.jev.model if ev else "",
                "evidence": dumps(evidence)}


# ── Entry points ─────────────────────────────────────────────────────────────

def discover(conn: sqlite3.Connection, source: str, canonical: str, judge: Judge, now: str,
             cfg: GatherConfig = GatherConfig()) -> Outcome:
    """Judge one canonical signal whose decision is owed and write its effect atomically."""
    from olo.canonical import Basis, basis
    why = decision_owed(conn, source, canonical)
    judged = basis(conn, source, canonical)
    prior = answering_item(conn, source, canonical)
    item = current(conn, prior) if prior else None          # its version is checked (M1)
    g = gather(conn, source, canonical, now, cfg, prior) if why else None
    if g is None or not isinstance(judged, Basis):
        return Outcome("not_owed")
    if g.blocked:
        return Outcome("waiting", why="a candidate is being restated")
    change = _restatement(conn, prior, source, canonical, g.audience) if prior else None
    recorder = _Recorder(judge)
    try:
        if item is not None:
            plan, reason = _reconsider(conn, recorder, g, item, change, source, canonical,
                                       now)
        else:
            plan, reason = _fresh(conn, recorder, g, source, canonical, now)
    except _Invalid as exc:
        return Outcome("undecided", why=str(exc))
    effect = Effect(
        source, canonical, judged, g.snapshot, g.audience.kind, g.audience.members,
        g.scope, plan.decision, reason, plan.merges, change, plan.opens, plan.answers, plan.reopen,
        plan.informs, plan.stops, (item.item_id, item.version) if item else None,
        **recorder.record(g))
    written, item = apply(conn, effect, now, cfg)
    return Outcome("decided", plan.decision, item) if written else Outcome("stale")


def restate(conn: sqlite3.Connection, item_id: str, writer: Writer, now: str) -> bool:
    """E3/E4: write an expanded item's statement from the signals its whole audience may see.
    False — the item stays blocked — on a failed or empty answer, or if it moved on."""
    from olo.discovery.items import write_statement
    item = current(conn, item_id)
    if not blocked(item):
        return False
    request = RestateRequest(words(conn, now), shared_signals(conn, item_id, now))
    try:
        statement, reason = writer.restate(request)
    except Exception:                                 # the item stays blocked, retried
        logger.warning("restating work item %s failed; it stays blocked", item_id,
                     exc_info=True)
        return False
    conn.execute("BEGIN IMMEDIATE")
    try:
        done = write_statement(conn, item_id, item.version, str(statement), str(reason), now)
        conn.execute("COMMIT" if done else "ROLLBACK")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return done
