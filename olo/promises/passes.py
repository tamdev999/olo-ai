"""olo/promises/passes.py — one signal's promises, extracted once and matched per counterparty,
turned into a plan (Fable's C2, C4, C5, C7, C9, C10, C15–C17, C19.1, C19.2).

``gather`` reads everything a run is judged on; ``judge`` asks and plans; nothing is written
here.

* **Extraction** sees the message as everyone it was visibly addressed to may see it.  Its
  promises go to the people it names, or to all of them when it cannot tell.  A promisee
  outside the audience is no answer.  One whose address is unsettled gets no commitment and is
  listed (C15).
* **Matching** runs per counterparty, on their own commitments only, each as it stood before
  the message (C19.1) with what this message was already recorded as making of it.  Every one
  shown must be answered, with an answer it allows; each promise belongs to at most one.  A
  promise no commitment claims is a new one.  With nothing to show, no request is made.
* **A replay** matches and writes for its own counterparties alone (C19.2).
* **By rule**, with no request: a message that is no longer the business's, or no longer
  addressed to someone, loses its versions (C9, C10).

**What an answer makes of a commitment.**  A message's effect is a state, applied to the
commitment as it stood before the message, so a kept promise keeps whatever terms an earlier
message gave it.  Nothing is written when the message already made it so, or when a replayed
effect is already the current state.  An effect the message no longer supports is set aside:
the commitment returns to its latest remaining version, or is retracted when none remains (C16).

**One promise, recorded twice.**  A message that repeats, changes or keeps a promise may be
processed before the message that made it arrives, and then records the promise itself.  On the
replay the promise belongs to the earlier commitment, and the message's own record is "not in
the message" (C7).  What later messages made of that record — kept it, took it back — then
has nothing to act on as of their time, and is set aside by rule.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from typing import Optional
from zoneinfo import ZoneInfo

from olo.canonical import Basis, basis
from olo.discovery.audience import SignalAudience, member_addresses, signal_audience
from olo.discovery.candidates import Context, business_zone, words, writer_context
from olo.memory.business_commitments import MAX_PROMISE, RETRACTED, CommitmentState
from olo.promises.chronology import Chronicle, Position, chronicles, position
from olo.promises.order import Due, addressed
from olo.promises.records import promisee_reference
from olo.promises.requests import (
    CANNOT_TELL,
    CHANGES,
    FULFILLED,
    NOT_IN_MESSAGE,
    REPEATS,
    UNCHANGED,
    WITHDRAWN,
    CommitmentView,
    ExtractedPromise,
    Extraction,
    ExtractRequest,
    Match,
    Matching,
    MatchRequest,
    Party,
    PromiseView,
    PromiseWriter,
)

__all__ = [
    "NoAnswer",
    "Plan",
    "SetAside",
    "Work",
    "Write",
    "gather",
    "judge",
]

_BY_RULE = "olo rule: its source no longer supports it"


class NoAnswer(Exception):
    """The writer failed, or answered outside its request: nothing is written, the outcome
    stays owed (C12)."""


@dataclass(frozen=True)
class Work:
    """Everything a run is judged on.  It is gathered again inside the writing transaction, and
    must be the same (C13)."""
    source: str
    canonical: str
    due: Due
    at: Position
    basis: Basis
    audience: SignalAudience
    #: The identified people the run judges, and everyone the message was addressed to.
    judged: tuple[str, ...]
    addresses: tuple[tuple[str, tuple[str, ...]], ...]
    commitments: tuple[tuple[str, tuple[tuple[str, Chronicle], ...]], ...]
    shared: Optional[Context]
    contexts: tuple[tuple[str, Context], ...]
    zone: str

    @property
    def handle(self) -> str:
        from olo.signals import signal_handle
        return signal_handle(self.source, self.basis.record_id)


@dataclass(frozen=True)
class Write:
    """One version to write.  ``commitment_id`` None: a new commitment."""
    contact_id: str
    commitment_id: Optional[str]
    state: CommitmentState
    source_handle: str
    derived_by: str
    restores: Optional[int] = None
    #: What the commitment says now differs: a replay of later messages is owed (C19).
    changed: bool = True


@dataclass(frozen=True)
class SetAside:
    contact_id: str
    commitment_id: str
    versions: tuple[int, ...]


@dataclass(frozen=True)
class Plan:
    writes: tuple[Write, ...] = ()
    aside: tuple[SetAside, ...] = ()
    unresolved: tuple[str, ...] = ()
    evidence: str = "{}"


def gather(conn: sqlite3.Connection, source: str, canonical: str, due: Due) -> Optional[Work]:
    judged_on = basis(conn, source, canonical)
    audience = signal_audience(conn, source, canonical)
    if not isinstance(judged_on, Basis) or audience is None:
        return None
    at = position(conn, source, canonical)
    people = () if due.by_rule else tuple(sorted(due.contacts & addressed(audience)))
    asks = not due.by_rule
    return Work(
        source, canonical, due, at, judged_on, audience, people,
        tuple(sorted(member_addresses(conn, source, canonical, audience).items())),
        tuple((c, tuple(sorted(chronicles(conn, c).items()))) for c in sorted(due.contacts)),
        writer_context(conn, source, canonical, audience.members, at.at) if asks else None,
        tuple((c, writer_context(conn, source, canonical, frozenset({f"contact:{c}"}), at.at))
              for c in people),
        str(business_zone(conn)))


# ── Asking ───────────────────────────────────────────────────────────────────

def _is_extraction(a: object) -> bool:
    return isinstance(a, Extraction) and isinstance(a.promises, tuple) and all(
        isinstance(p, ExtractedPromise) and isinstance(p.promise, str) and p.promise.strip()
        and len(p.promise) <= MAX_PROMISE and isinstance(p.due, str)
        and (p.promisees == CANNOT_TELL or (isinstance(p.promisees, frozenset) and all(
            isinstance(r, str) for r in p.promisees))) for p in a.promises)


def _is_matching(a: object) -> bool:
    return isinstance(a, Matching) and isinstance(a.matches, tuple) and all(
        isinstance(m, Match) and all(isinstance(v, str) for v in (
            m.commitment_id, m.answer, m.promise)) for m in a.matches)


def _ask(call: Callable, request: object, well_formed: Callable[[object], bool]) -> object:
    try:
        answer = call(request)
    except Exception as exc:                        # a failed model call is no answer
        raise NoAnswer(f"{type(exc).__name__}") from exc
    if not well_formed(answer):
        raise NoAnswer("malformed answer")
    return answer


def _due_at(value: str, zone: str) -> Optional[str]:
    """The instant a due time names in the business's time zone: a day is due by its end."""
    if not value.strip():
        return None
    try:
        if len(value) == len("2024-03-22"):
            moment = datetime.combine(date.fromisoformat(value), time(23, 59, 59))
        else:
            moment = datetime.fromisoformat(value)
    except ValueError:
        raise NoAnswer("a due time that is no date") from None
    return (moment if moment.utcoffset() is not None
            else moment.replace(tzinfo=ZoneInfo(zone))).isoformat()


# ── Extraction ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class _Promise:
    ref: str
    promise: str
    due_at: Optional[str]
    members: frozenset[str]
    derived_by: str


def _extract(work: Work, writer: PromiseWriter) -> tuple[list[_Promise], Extraction]:
    parties = {f"p{n}": member for n, (member, _) in enumerate(work.addresses, 1)}
    who = dict(work.addresses)
    answer = _ask(writer.extract, ExtractRequest(
        work.shared, tuple(Party(ref, ", ".join(who[m])) for ref, m in parties.items()),
        datetime.fromisoformat(work.at.at).astimezone(ZoneInfo(work.zone)).isoformat(
            timespec="minutes"), work.zone), _is_extraction)
    out = []
    for n, p in enumerate(answer.promises, 1):
        refs = frozenset(parties) if p.promisees == CANNOT_TELL else p.promisees
        if not refs or not refs <= parties.keys():
            raise NoAnswer("a promisee the message was not addressed to")      # C2
        out.append(_Promise(f"n{n}", p.promise.strip(), _due_at(p.due, work.zone),
                            frozenset(parties[r] for r in refs),
                            f"{answer.prompt} {answer.model}".strip() or "commitment writer"))
    return out, answer


# ── Matching ─────────────────────────────────────────────────────────────────

_OPEN = (REPEATS, CHANGES, FULFILLED, WITHDRAWN, UNCHANGED)
_MADE = (REPEATS, CHANGES, NOT_IN_MESSAGE)
_CHANGED = (REPEATS, CHANGES, FULFILLED, WITHDRAWN, NOT_IN_MESSAGE)


def _answers(c: Chronicle, at: Position) -> tuple[str, ...]:
    """The answers a commitment allows; () when it is not shown (C7, C16, C19.1)."""
    before, own = c.before(at), c.own(at)
    if c.retracted:
        return ()
    if _baseless(c, at):
        return ()                                    # settled by rule
    if own is not None:                              # sourced from this message, any status
        return _MADE if before is None else _CHANGED
    return _OPEN if before is not None and before.status == "open" else ()


def _baseless(c: Chronicle, at: Position) -> bool:
    """The message is recorded as keeping or taking back a commitment that, as of the message,
    nothing standing had made."""
    own = c.own(at)
    return (not c.retracted and own is not None and own.status != "open"
            and c.before(at) is None)


def _recorded(conn: sqlite3.Connection, own: Optional[CommitmentState],
              before: Optional[CommitmentState], now: str) -> str:
    if own is None:
        return ""
    if own.status == "open":
        due = f", due {words(conn, own.due_at, now)}" if own.due_at else ""
        return (f"made this promise{due}" if before is None
                else f"changed it to: {own.promise}{due}")
    return "kept it" if own.status == FULFILLED else "took it back"


def _view(conn: sqlite3.Connection, cid: str, c: Chronicle, at: Position) -> CommitmentView:
    before, own = c.before(at), c.own(at)
    terms = before or own
    return CommitmentView(cid, terms.promise, words(conn, terms.due_at, at.at),
                          before.status if before else "", _recorded(conn, own, before, at.at),
                          _answers(c, at))


def _match(conn: sqlite3.Connection, work: Work, contact: str, context: Context,
           shown: dict[str, Chronicle], mine: list[_Promise],
           writer: PromiseWriter) -> Matching:
    """One counterparty's matching pass, checked: every commitment shown is answered once,
    with an answer it allows, and no promise is claimed twice (C7)."""
    answer = _ask(writer.match, MatchRequest(
        context, tuple(PromiseView(p.ref, p.promise, words(conn, p.due_at, work.at.at))
                       for p in mine),
        tuple(_view(conn, cid, c, work.at) for cid, c in shown.items())), _is_matching)
    named = [m.commitment_id for m in answer.matches]
    if sorted(named) != sorted(shown):
        raise NoAnswer("not every commitment shown was answered, once")
    claimed = [m.promise for m in answer.matches if m.answer in (REPEATS, CHANGES)]
    if len(set(claimed)) != len(claimed) or not set(claimed) <= {p.ref for p in mine}:
        raise NoAnswer("a promise claimed twice, or not one shown")
    for m in answer.matches:
        if m.answer not in _answers(shown[m.commitment_id], work.at):
            raise NoAnswer("an answer the commitment does not allow")
        if m.promise and m.answer not in (REPEATS, CHANGES):
            raise NoAnswer("a promise named for an answer that takes none")
    return answer


# ── What an answer makes of a commitment ─────────────────────────────────────

def _set_aside(contact: str, cid: str, c: Chronicle, work: Work
               ) -> tuple[list[Write], list[SetAside]]:
    """C9, C10, C16: the message's versions stand for nothing; the commitment takes its latest
    remaining version's state, or is retracted."""
    aside = [SetAside(contact, cid, c.versions_of(work.at))]
    left, now = c.remaining(work.at), c.current.state
    if left is None:
        return [Write(contact, cid, replace(now, status=RETRACTED), work.handle,
                      _BY_RULE)], aside
    if left.state == now:
        return [], aside
    return [Write(contact, cid, left.state, left.source_handle, _BY_RULE, left.version)], aside


def _effect(m: Match, c: Chronicle, at: Position, promises: dict[str, _Promise]
            ) -> Optional[CommitmentState]:
    """The state the message gives the commitment; None when it gives none."""
    before, own = c.before(at), c.own(at)
    if m.answer in (UNCHANGED, NOT_IN_MESSAGE):
        return None
    if m.answer == CHANGES:
        p = promises[m.promise]
        return CommitmentState(p.promise, p.due_at, "open")
    if m.answer == REPEATS:
        return replace(own if own is not None and own.status == "open" else before or own,
                       status="open")
    return replace(before or own, status=m.answer)


def _apply_match(m: Match, contact: str, c: Chronicle, work: Work,
                 promises: dict[str, _Promise], derived_by: str
                 ) -> tuple[list[Write], list[SetAside]]:
    before, own, now = c.before(work.at), c.own(work.at), c.current.state
    made = _effect(m, c, work.at, promises)
    #: A later message's version, not this one's chain, is the current one.
    later = c.current_at > work.at
    if made is not None and own == made and (later or now == made):
        return [], []                                # already recorded, and in order
    if made is None or made == before:
        return _set_aside(contact, m.commitment_id, c, work) if own is not None else ([], [])
    if work.due.kind == "replay" and now == made:
        return [], []                                # C19.1: already the current state
    by = promises[m.promise].derived_by if m.answer == CHANGES else derived_by
    return [Write(contact, m.commitment_id, made, work.handle, by, changed=now != made)], []


def _for_contact(conn: sqlite3.Connection, work: Work, contact: str, promises: list[_Promise],
                 writer: PromiseWriter) -> tuple[list[Write], list[SetAside], dict]:
    mine = [p for p in promises if f"contact:{contact}" in p.members]
    found = dict(dict(work.commitments)[contact])
    shown = {cid: c for cid, c in found.items() if _answers(c, work.at)}
    writes: list[Write] = []
    aside: list[SetAside] = []
    matches: tuple[Match, ...] = ()
    said: dict = {}
    if shown:
        answer = _match(conn, work, contact, dict(work.contexts)[contact], shown, mine, writer)
        matches = answer.matches
        by = f"{answer.prompt} {answer.model}".strip() or "commitment writer"
        for m in matches:
            more, gone = _apply_match(m, contact, shown[m.commitment_id], work,
                                      {p.ref: p for p in mine}, by)
            writes += more
            aside += gone
        said = {"matches": [[m.commitment_id, m.answer, m.promise] for m in matches],
                "model": answer.model, "prompt": answer.prompt}
    for cid, c in found.items():
        if _baseless(c, work.at):
            more, gone = _set_aside(contact, cid, c, work)
            writes += more
            aside += gone
    claimed = {m.promise for m in matches if m.promise}
    writes += [Write(contact, None, CommitmentState(p.promise, p.due_at, "open"), work.handle,
                     p.derived_by) for p in mine if p.ref not in claimed]
    return writes, aside, said


def judge(conn: sqlite3.Connection, work: Work, writer: PromiseWriter) -> Plan:
    """The run's plan, or ``NoAnswer``."""
    writes: list[Write] = []
    aside: list[SetAside] = []
    evidence: dict = {"by_rule": work.due.by_rule}
    unresolved: tuple[str, ...] = ()
    if not work.due.by_rule:
        promises, said = _extract(work, writer)
        evidence["extraction"] = {
            "promises": [[p.ref, p.promise, p.due_at, sorted(
                m if m.startswith("contact:")
                else promisee_reference(work.source, work.canonical, m) for m in p.members)]
                for p in promises], "model": said.model, "prompt": said.prompt}
        if work.due.kind != "replay":                # a replay reaches its parties alone
            unresolved = tuple(sorted({
                promisee_reference(work.source, work.canonical, m)
                for p in promises for m in p.members if m.startswith("address:")}))
        evidence["matching"] = {}
        for contact in work.judged:
            more, gone, evidence["matching"][contact] = _for_contact(conn, work, contact,
                                                                     promises, writer)
            writes += more
            aside += gone
    for contact, found in work.commitments:
        if contact in work.judged:
            continue                                 # C9, C10: no longer addressed to them
        for cid, c in found:
            if not c.retracted and c.versions_of(work.at):
                more, gone = _set_aside(contact, cid, c, work)
                writes += more
                aside += gone
    return Plan(tuple(writes), tuple(aside), unresolved,
                json.dumps(evidence, sort_keys=True, ensure_ascii=False))
