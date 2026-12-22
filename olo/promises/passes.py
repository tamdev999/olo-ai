"""olo/promises/passes.py — one signal's promises, extracted once and matched per counterparty,
turned into a plan (Fable's C2, C4, C5, C7, C9, C10, C15–C17, C19.1, C19.2, C19.6, C20.3).

``gather`` reads everything a run is judged on; ``judge`` asks and plans; ``take_back`` plans a
run settled by code alone; nothing is written here.

* **Extraction** sees the message as everyone it was visibly addressed to may see it.  Its
  promises go to the people it names, or to all of them when it cannot tell.  A promisee
  outside the audience is no answer.  One whose address is unsettled gets no commitment and is
  listed (C15).
* **Matching** runs per counterparty, on their own commitments only, each as it stood before
  the message (C19.1) with what this message was already recorded as making of it.  Every one
  shown must be answered, with an answer it allows; each promise belongs to at most one.  A
  promise no commitment claims is a new one.  With nothing to show and no gap, no request is made.
* **A gap (A12, A13)** in a counterparty's record before the message is told to their own matching
  pass, which then runs even with no commitment to show.  A reference to a promise Olo has no
  record of is matched to nothing and recorded as that (``unknown``): it retracts, keeps and
  withdraws nothing.  The extraction is shared, so it is told nothing (A17).
* **A validated answer is used again (A16)** while everything it was judged on is the same.
* **A replay** matches and writes for its own counterparties alone (C19.2).
* **By rule**, with no request and no writer: a message that is no longer the business's, or no
  longer addressed to someone, asserts nothing of their commitments (C9, C10, C20.3).

**What an answer records (C19.6).**  An answer becomes what the message asserts of the
commitment: it made it, changed it to these terms, kept it or took it back.  It is recorded
whether or not it changes anything, so each message's support is its own.  A repeat of an
earlier message's promise asserts nothing; an answer that the message does nothing to the
commitment leaves none.  The outcome's assertions for a counterparty replace the message's
earlier ones; the state of each commitment either touched is derived again, and a version is
written only when it differs from the current one.

**One promise, recorded twice.**  A message that repeats, changes or keeps a promise may be
processed before the message that made it arrives, and then records the promise itself.  On the
replay the promise belongs to the earlier commitment, and the message's own record is "not in
the message" (C7).  Nothing has then made that record, so it is retracted, whatever later
messages assert of it.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, astuple, dataclass, field, replace
from datetime import date, datetime, time
from typing import Optional
from zoneinfo import ZoneInfo

from olo.canonical import Basis, basis
from olo.discovery.audience import (
    SignalAudience,
    addressees,
    contact_member,
    member_addresses,
    signal_audience,
)
from olo.discovery.candidates import Context, business_zone, words, writer_context
from olo.memory.business_commitments import MAX_PROMISE, RETRACTED, CommitmentState
from olo.models.answers import Asked, digest
from olo.promises.chronology import (
    Chronicle,
    Position,
    chronicles,
    content_handle,
    position,
)
from olo.promises.order import REPLAY, Due
from olo.promises.records import (
    CREATE,
    FULFIL,
    UPDATE,
    WITHDRAW,
    Assertion,
    promisee_reference,
)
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
from olo.purges import latest_purge
from olo.waits.gaps import GapFact, gap_facts, gaps_of

__all__ = [
    "Asserted",
    "NoAnswer",
    "Plan",
    "Work",
    "Write",
    "gather",
    "judge",
    "take_back",
]

_BY_RULE = "olo rule: what its messages support, in order"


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
    commitments: tuple[tuple[str, tuple[tuple[str, Chronicle], ...]], ...]
    zone: str
    #: What a judged run reads besides; a run by rule reads none of it.
    basis: Optional[Basis] = None
    audience: Optional[SignalAudience] = None
    #: Everyone the message was addressed to.
    addresses: tuple[tuple[str, tuple[str, ...]], ...] = ()
    shared: Optional[Context] = None
    contexts: tuple[tuple[str, Context], ...] = ()
    #: Counterparty → the gaps in their record before the message (A12).
    gaps: tuple[tuple[str, tuple[GapFact, ...]], ...] = ()
    #: The latest purge recorded before any of it was read (olo.models.answers).
    purge: int = field(default=0, compare=False)

    @property
    def handle(self) -> str:
        return content_handle(self.at)


@dataclass(frozen=True)
class Write:
    """One version to write."""
    contact_id: str
    commitment_id: str
    state: CommitmentState
    source_handle: str
    derived_by: str


@dataclass(frozen=True)
class Asserted:
    """What the message asserts of one commitment."""
    contact_id: str
    commitment_id: str
    assertion: Assertion


@dataclass(frozen=True)
class Plan:
    writes: tuple[Write, ...] = ()
    asserted: tuple[Asserted, ...] = ()
    #: The counterparties for whom the message leaves a commitment in another state than
    #: before: their later messages are replayed (C19).
    changed: frozenset[str] = frozenset()
    unresolved: tuple[str, ...] = ()
    #: The counterparties to whom the message refers to a promise Olo has no record of (A13).
    unknown: tuple[str, ...] = ()
    evidence: str = "{}"


def gather(conn: sqlite3.Connection, source: str, canonical: str, due: Due) -> Optional[Work]:
    """What the run is judged on; None: the message cannot be judged now.  A run by rule needs
    neither its content nor its audience."""
    purge = latest_purge(conn)
    at = position(conn, source, canonical)
    work = Work(
        source, canonical, due, at,
        tuple((c, tuple(sorted(chronicles(conn, c, (source, canonical)).items())))
              for c in sorted(due.contacts)), str(business_zone(conn)), purge=purge)
    if due.by_rule:
        return work
    judged_on = basis(conn, source, canonical)
    audience = signal_audience(conn, source, canonical)
    if (not isinstance(judged_on, Basis) or audience is None
            or not due.contacts <= addressees(conn, source, canonical)):
        return None
    return replace(
        work, basis=judged_on, audience=audience,
        addresses=tuple(sorted(member_addresses(conn, source, canonical, audience).items())),
        shared=writer_context(conn, source, canonical, audience.members, at.at),
        contexts=tuple((c, writer_context(conn, source, canonical, frozenset(
            {contact_member(c)}), at.at)) for c in sorted(due.contacts)),
        gaps=tuple((c, _gaps_before(conn, c, at)) for c in sorted(due.contacts)))


def _gaps_before(conn: sqlite3.Connection, contact: str, at: Position) -> tuple[GapFact, ...]:
    """The gaps in *contact*'s record at earlier positions, as of the message (C19.1)."""
    earlier = tuple(g for g in gaps_of(conn, contact_member(contact)) if position(
        conn, g.missing.source, g.missing.canonical) < at)
    return gap_facts(conn, earlier, at.at)


# ── Asking ───────────────────────────────────────────────────────────────────

def _is_extraction(a: object) -> bool:
    return isinstance(a, Extraction) and isinstance(a.promises, tuple) and all(
        isinstance(p, ExtractedPromise) and isinstance(p.promise, str) and p.promise.strip()
        and len(p.promise) <= MAX_PROMISE and isinstance(p.due, str)
        and (p.promisees == CANNOT_TELL or (isinstance(p.promisees, frozenset) and all(
            isinstance(r, str) for r in p.promisees))) for p in a.promises)


def _is_matching(a: object) -> bool:
    return isinstance(a, Matching) and isinstance(a.matches, tuple) and isinstance(
        a.unknown_promise, bool) and all(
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
        moment = datetime.combine(date.fromisoformat(value), time(23, 59, 59))
    except ValueError:                               # no day alone: a day with a time, or neither
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            raise NoAnswer("a due time that is no date") from None
    moment = moment if moment.utcoffset() is not None else moment.replace(tzinfo=ZoneInfo(zone))
    if not 1 < moment.year < 9999:                   # no zone can state it: refused, never kept
        raise NoAnswer("a due time out of range")
    return moment.isoformat()


@contextmanager
def _checked(writer: PromiseWriter, request: ExtractRequest | MatchRequest) -> Iterator[None]:
    """A request and every check on its answer: kept when they all pass, dropped when one does
    not (A16).  A writer that keeps nothing has neither step."""
    try:
        yield
    except BaseException:
        if hasattr(writer, "reject"):
            writer.reject(request.basis)
        raise
    if hasattr(writer, "accept"):
        writer.accept(request.basis)


def _on(work: Work, question: str, request: ExtractRequest | MatchRequest
        ) -> ExtractRequest | MatchRequest:
    """*request* with what its answer is judged on: the message's evidence and all the request
    shows.  Its times are stated from the message's own time, so they do not change by the
    hour."""
    return replace(request, basis=Asked(work.source, work.canonical, question, digest(
        [astuple(work.basis), asdict(request)]), work.purge))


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
    request = _on(work, "extract", ExtractRequest(
        work.shared, tuple(Party(ref, ", ".join(who[m])) for ref, m in parties.items()),
        datetime.fromisoformat(work.at.at).astimezone(ZoneInfo(work.zone)).isoformat(
            timespec="minutes"), work.zone))
    out = []
    with _checked(writer, request):
        answer = _ask(writer.extract, request, _is_extraction)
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
    if own is not None:                              # this message asserts it: any status
        return _MADE if own.effect == CREATE else _CHANGED
    return _OPEN if before is not None and before.status == "open" else ()


def _recorded(conn: sqlite3.Connection, c: Chronicle, at: Position) -> str:
    own = c.own(at)
    if own is None:
        return ""
    due = f", due {words(conn, own.due_at, at.at)}" if own.due_at else ""
    said = c.wording(at, through=True) if own.effect == UPDATE else ""
    return {CREATE: f"made this promise{due}", UPDATE: f"changed it to: {said}{due}",
            FULFIL: "kept it", WITHDRAW: "took it back"}[own.effect]


def _view(conn: sqlite3.Connection, cid: str, c: Chronicle, at: Position) -> CommitmentView:
    before = c.before(at)
    terms = before or c.through(at)
    return CommitmentView(cid, c.wording(at, through=before is None),
                          words(conn, terms.due_at, at.at),
                          before.status if before else "", _recorded(conn, c, at),
                          _answers(c, at))


def _match(conn: sqlite3.Connection, work: Work, contact: str, context: Context,
           shown: dict[str, Chronicle], mine: list[_Promise],
           writer: PromiseWriter) -> Matching:
    """One counterparty's matching pass, checked: every commitment shown is answered once,
    with an answer it allows, and no promise is claimed twice (C7)."""
    request = _on(work, f"match:{contact}", MatchRequest(
        context, tuple(PromiseView(p.ref, p.promise, words(conn, p.due_at, work.at.at))
                       for p in mine),
        tuple(_view(conn, cid, c, work.at) for cid, c in shown.items()),
        dict(work.gaps)[contact]))
    with _checked(writer, request):
        answer = _ask(writer.match, request, _is_matching)
        _check_matching(answer, shown, mine, work.at)
    return answer


def _check_matching(answer: Matching, shown: dict[str, Chronicle], mine: list[_Promise],
                    at: Position) -> None:
    named = [m.commitment_id for m in answer.matches]
    if sorted(named) != sorted(shown):
        raise NoAnswer("not every commitment shown was answered, once")
    claimed = [m.promise for m in answer.matches if m.answer in (REPEATS, CHANGES)]
    if len(set(claimed)) != len(claimed) or not set(claimed) <= {p.ref for p in mine}:
        raise NoAnswer("a promise claimed twice, or not one shown")
    for m in answer.matches:
        if m.answer not in _answers(shown[m.commitment_id], at):
            raise NoAnswer("an answer the commitment does not allow")
        if m.promise and m.answer not in (REPEATS, CHANGES):
            raise NoAnswer("a promise named for an answer that takes none")


# ── What an answer records, and what follows from it ─────────────────────────

_KEPT_OR_TAKEN_BACK = {FULFILLED: FULFIL, WITHDRAWN: WITHDRAW}


def _assertion(m: Match, own: Optional[Assertion], promises: dict[str, _Promise],
               derived_by: str) -> Optional[Assertion]:
    """What the message asserts of the commitment by this answer; None when nothing (C19.6a)."""
    if m.answer == CHANGES:
        p = promises[m.promise]
        return Assertion(CREATE if own is not None and own.effect == CREATE else UPDATE,
                         p.promise, p.due_at, p.derived_by)
    if m.answer == REPEATS:                          # what it made or changed stands as it was
        return own if own is not None and own.effect in (CREATE, UPDATE) else None
    if m.answer in _KEPT_OR_TAKEN_BACK:
        return Assertion(_KEPT_OR_TAKEN_BACK[m.answer], None, None, derived_by)
    return None


def _for_contact(conn: sqlite3.Connection, work: Work, contact: str, promises: list[_Promise],
                 writer: PromiseWriter) -> tuple[list[Asserted], dict]:
    mine = {p.ref: p for p in promises if f"contact:{contact}" in p.members}
    found = dict(dict(work.commitments)[contact])
    shown = {cid: c for cid, c in found.items() if _answers(c, work.at)}
    out: list[Asserted] = []
    claimed: set[str] = set()
    said: dict = {}
    if shown or dict(work.gaps)[contact]:
        answer = _match(conn, work, contact, dict(work.contexts)[contact], shown,
                        list(mine.values()), writer)
        by = f"{answer.prompt} {answer.model}".strip() or "commitment writer"
        for m in answer.matches:
            a = _assertion(m, shown[m.commitment_id].own(work.at), mine, by)
            if a is not None:
                out.append(Asserted(contact, m.commitment_id, a))
        claimed = {m.promise for m in answer.matches if m.promise}
        said = {"matches": [[m.commitment_id, m.answer, m.promise] for m in answer.matches],
                "model": answer.model, "build": answer.build, "prompt": answer.prompt,
                "unknown_promise": answer.unknown_promise}
    out += [Asserted(contact, f"bc_{secrets.token_hex(10)}",
                     Assertion(CREATE, p.promise, p.due_at, p.derived_by))
            for p in mine.values() if p.ref not in claimed]
    return out, said


def _version(contact: str, cid: str, c: Chronicle, work: Work) -> Optional[Write]:
    """C19.6d: the version that brings the commitment to the state its messages now support;
    None when it is there.  It names the latest of them; a retraction, which no message
    supports, names the one that no longer makes the promise."""
    state, now = c.state, c.current.state
    if state is None:
        return Write(contact, cid, replace(now, status=RETRACTED), work.handle, _BY_RULE)
    if state == now:
        return None
    latest = c.standing[-1]
    return Write(contact, cid, state, content_handle(latest.at),
                 latest.assertion.derived_by if latest.at == work.at else _BY_RULE)


def _follow(work: Work, asserted: list[Asserted]) -> tuple[list[Write], frozenset[str]]:
    """The versions that follow from what the message now asserts in place of what it asserted
    before, for everyone the run covers, and the counterparties whose later messages find a
    commitment in another state than they did."""
    said = {a.commitment_id: a for a in asserted}
    writes: list[Write] = []
    changed: set[str] = set()
    for contact, found in work.commitments:
        for cid, c in found:
            mine = said.pop(cid, None)
            if c.retracted or (mine is None and c.own(work.at) is None):
                continue                             # not touched, or past changing (C16)
            after = c.asserting(work.at, mine.assertion if mine else None)
            if after.through(work.at) != c.through(work.at):
                changed.add(contact)
            version = _version(contact, cid, after, work)
            if version is not None:
                writes.append(version)
    for a in said.values():                          # a promise no commitment claimed
        changed.add(a.contact_id)
        writes.append(Write(a.contact_id, a.commitment_id, CommitmentState(
            a.assertion.promise, a.assertion.due_at, "open"), work.handle,
            a.assertion.derived_by))
    return writes, frozenset(changed)


def _plan(work: Work, asserted: list[Asserted], unresolved: tuple[str, ...],
          unknown: tuple[str, ...], evidence: dict) -> Plan:
    writes, changed = _follow(work, asserted)
    return Plan(tuple(writes), tuple(asserted), changed, unresolved, unknown, json.dumps(
        {"by_rule": work.due.by_rule, **evidence}, sort_keys=True, ensure_ascii=False))


def take_back(work: Work) -> Plan:
    """The plan of a run by rule: the message asserts nothing of the commitments of those it
    covers any more (C9, C10, C20.3, C20.6)."""
    return _plan(work, [], (), (), {"facts": work.due.facts} if work.due.facts else {})


def judge(conn: sqlite3.Connection, work: Work, writer: PromiseWriter) -> Plan:
    """A judged run's plan, or ``NoAnswer``."""
    promises, said = _extract(work, writer)
    unresolved: tuple[str, ...] = ()
    if work.due.kind != REPLAY:                      # a replay reaches its parties alone
        unresolved = tuple(sorted({
            promisee_reference(work.source, work.canonical, m)
            for p in promises for m in p.members if m.startswith("address:")}))
    asserted: list[Asserted] = []
    matching: dict = {}
    for contact in sorted(work.due.contacts):
        found, matching[contact] = _for_contact(conn, work, contact, promises, writer)
        asserted += found
    unknown = tuple(c for c, m in matching.items() if m.get("unknown_promise"))
    return _plan(work, asserted, unresolved, unknown, {"matching": matching, "extraction": {
        "promises": [[p.ref, p.promise, p.due_at, sorted(
            m if m.startswith("contact:")
            else promisee_reference(work.source, work.canonical, m) for m in p.members)]
            for p in promises], "model": said.model, "build": said.build, "prompt": said.prompt}})
