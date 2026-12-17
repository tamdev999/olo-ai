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
* **Reconsideration (W6, M5).**  A signal an item answers keeps it, at a new version; the
  item's audience follows the parties settlement or an upgrade newly made visible.  A finished
  item is judged again and may be reopened, only it.  Any other owed signal is judged afresh.
* **Restatement (E4).**  An expanded item is restated from the signals its whole new audience
  may see; the writer never receives the old statement, reasons or proposals.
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
    UNKNOWN_AUTHOR,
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
    shared_signals,
    view_context,
    words,
)
from olo.discovery.effects import Effect, NewItem, Restatement, apply
from olo.discovery.items import ItemVersion, answering_item, blocked, current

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


@dataclass(frozen=True)
class SharedAnswer:
    work: bool
    urgency: float
    statement: str
    reason: str
    same_matter: frozenset[str]
    #: Who decided: ``jev`` or ``triage``.
    by: str


@dataclass(frozen=True)
class ParticipantRequest:
    context: Context


@dataclass(frozen=True)
class ParticipantAnswer:
    """Item IDs only: no free text leaves a participant pass."""
    same_matter: frozenset[str]


@dataclass(frozen=True)
class SelectionRequest:
    context: Context


@dataclass(frozen=True)
class SelectionAnswer:
    merges: tuple[tuple[str, str], ...]
    #: The item the message responds to, or ``EQUALLY_APPLICABLE``.
    answers: str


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

def _ask(call: Callable, request: object, kind: type) -> object:
    try:
        answer = call(request)
    except Exception as exc:                        # a failed model call is no answer
        raise _Invalid(f"{type(exc).__name__}") from exc
    if not isinstance(answer, kind):
        raise _Invalid("malformed answer")
    return answer


def _ids(context: Context) -> frozenset[str]:
    return frozenset(c.item_id for c in context.candidates)


def _participants(judge: Judge, g: Gathering) -> frozenset[str]:
    confirmed: set[str] = set()
    for _, context in sorted(g.private.items()):
        answer = _ask(judge.participant, ParticipantRequest(context), ParticipantAnswer)
        if not answer.same_matter <= _ids(context):
            raise _Invalid("participant pass named an item it was not shown")
        confirmed |= answer.same_matter
    return frozenset(confirmed)


def _shared(judge: Judge, g: Gathering, may_dismiss: bool) -> SharedAnswer:
    answer = _ask(judge.shared, SharedRequest(g.shared, may_dismiss), SharedAnswer)
    if not answer.same_matter <= _ids(g.shared) or not 0.0 <= answer.urgency <= 1.0:
        raise _Invalid("shared pass answer out of range")
    if answer.by not in ("jev", "triage"):
        raise _Invalid("unknown decider")
    if answer.work and not answer.statement.strip():
        raise _Invalid("work without a statement")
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


def _selection_view(sig: SignalAudience) -> frozenset[str]:
    """S1/S3: the author's view; the shared view for a business or authorless message."""
    if sig.author in (BUSINESS, UNKNOWN_AUTHOR) or sig.single:
        return sig.everyone if sig.single else sig.members
    return frozenset({sig.author})


def _select(conn: sqlite3.Connection, judge: Judge, source: str, canonical: str,
            sig: SignalAudience, eligible: list[ItemVersion], now: str
            ) -> tuple[tuple[tuple[str, str], ...], str, list[str]]:
    """``(merges, answering item, items informed instead)``."""
    if len(eligible) == 1:
        return (), eligible[0].item_id, []
    context = view_context(conn, source, canonical, _selection_view(sig), eligible, now)
    answer = _ask(judge.select, SelectionRequest(context), SelectionAnswer)
    items = {i.item_id: i for i in eligible}
    if any(a not in items or b not in items or a == b for a, b in answer.merges):
        raise _Invalid("selection merged an item it was not shown")
    if not all(_mergeable(conn, items[a], items[b]) for a, b in answer.merges):
        raise _Invalid("selection merged items of unequal audience")
    ends = _merged(answer.merges, items)
    standing = sorted({ends[i] for i in items})
    if answer.answers == EQUALLY_APPLICABLE:
        chosen = _tie_break(conn, sig, [items[i] for i in standing]).item_id
    elif answer.answers in items:
        chosen = ends[answer.answers]
    else:
        raise _Invalid("selection named no shown item")
    return answer.merges, chosen, [i for i in standing if i != chosen]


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
    private = _participants(judge, g)
    shared = _shared(judge, g, may_dismiss=not (g.open_work or private))
    if shared.by == "jev" and not shared.work and (g.open_work or private):
        raise _Invalid("Jev may not dismiss this signal")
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


def _kept(conn: sqlite3.Connection, judge: Judge, g: Gathering, item_id: str,
          source: str, canonical: str) -> tuple[_Plan, str]:
    """W6: the answering item keeps the signal at a new version; a finished one is judged
    again and may be reopened — only it."""
    item = current(conn, item_id)
    plan = _Plan(answers=item_id, decision="kept")
    if not item.finished:
        return plan, "kept by its answering item"
    shared = _shared(judge, g, may_dismiss=False)
    plan.reopen = shared.work
    plan.decision = "reopened" if shared.work else "kept"
    return plan, shared.reason


# ── Entry points ─────────────────────────────────────────────────────────────

def discover(conn: sqlite3.Connection, source: str, canonical: str, judge: Judge, now: str,
             cfg: GatherConfig = GatherConfig()) -> Outcome:
    """Judge one canonical signal whose decision is owed and write its effect atomically."""
    from olo.canonical import Basis, basis, owed
    why = owed(conn, source, canonical)
    judged = basis(conn, source, canonical)
    g = gather(conn, source, canonical, now, cfg) if why else None
    if g is None or not isinstance(judged, Basis):
        return Outcome("not_owed")
    if g.blocked:
        return Outcome("waiting", why="a candidate is being restated")
    prior = answering_item(conn, source, canonical)
    try:
        if prior is not None:
            plan, reason = _kept(conn, judge, g, prior, source, canonical)
        else:
            plan, reason = _fresh(conn, judge, g, source, canonical, now)
    except _Invalid as exc:
        return Outcome("undecided", why=str(exc))
    effect = Effect(
        source, canonical, judged, g.snapshot, g.audience.kind, g.audience.members,
        plan.decision, reason, plan.merges,
        _restatement(conn, prior, source, canonical, g.audience) if prior else None,
        plan.opens, plan.answers, plan.reopen, plan.informs, plan.stops)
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
