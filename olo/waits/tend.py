"""olo/waits/tend.py — the one code step that moves waits on (A7–A9, A14, A15, A18, A19).

``tend`` reads what every signal lacks now and brings the record to it:

* **Opens** a wait for anything newly missing.  Recorded evidence that the source no longer has
  a message's content is its first definite absence.
* **Closes** (A9) a wait, unresolved or not, whose information arrived, and notes when what it
  changed has been decided, written and replayed: the gap then ends.
* **Retries content (A14, A15, A19)** by asking its source, when the approved schedule allows.  A
  definite absence counts and lengthens the schedule; the last one, if the wait has lasted the
  least time, ends it unresolved.  A source that could not answer counts for nothing: it is not
  asked again in the same step, and the wait stays due.
* **Ends event-driven waits (A18)** after the quiet period, with one last reading of the
  records in the transaction that writes it.  They are never polled: what they depend on is
  read, and a change that does not settle them starts the period again.
* **A source the owner declared lost (A15)** ends its content waits at once; declared back, they
  wait again.
* **A message whose content the owner purged (A23, A24)** is not asked for: its wait ends at once,
  as the owner's doing, and its gap stands.  So it does when the purge is recorded while its
  source is being asked, whatever the answer: that is neither an absence nor an outage.

It takes no model, budget or judge, so a wait can neither cost anything nor be held up by an
outage of one, and an outage of one can never end a wait (A7).
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Optional

from olo import attempts
from olo.memory.schema import write_transaction
from olo.purges import purged
from olo.waits.gaps import finished
from olo.waits.missing import (
    Missing,
    content_missing,
    evidence,
    facts,
    missing,
    stopped,
)
from olo.waits.policy import RetryPolicy, policy_in_force
from olo.waits.records import (
    ABSENT,
    ARRIVED,
    CHANGED,
    CONTENT,
    REOPENED,
    RESUMED,
    SETTLED,
    SUSPENDED,
    UNANSWERED,
    UNRESOLVED,
    WAITING,
    Wait,
    instant,
    lost,
    note,
    open_wait,
    waits,
)
from olo.waits.retrieval import Absent, Found, Retriever, Unanswered, ask, store

__all__ = ["CEILING", "LOST", "PURGED", "QUIET", "end_purged", "tend"]

#: Why a wait ended unresolved.
CEILING, QUIET, LOST = "its source no longer has it", "nothing relevant arrived", "source lost"
PURGED = "purged by the owner"


def _what(w: Wait) -> Missing:
    return Missing(w.source, w.canonical, w.missing, w.subject)


def _fresh(conn: sqlite3.Connection, wait_id: int, source: str, canonical: str) -> Wait:
    return next(w for w in waits(conn, source, canonical) if w.id == wait_id)


def _later(at: str, seconds: timedelta) -> str:
    return (instant(at) + seconds).isoformat()


# ── A definite absence (A15, A19) ────────────────────────────────────────────

def _absence(conn: sqlite3.Connection, w: Wait, at: str, why: str,
             policy: Optional[RetryPolicy]) -> None:
    """Count it: the next attempt's earliest time, or the end of the wait."""
    if policy is None:
        note(conn, w.id, ABSENT, at, detail=why)
        return
    count = len(w.absences) + 1
    first = w.absences[0].at if w.absences else at
    enough = instant(at) - instant(first) >= policy.least
    if count >= policy.ceiling and enough:
        note(conn, w.id, ABSENT, at, detail=why, policy=policy.version)
        note(conn, w.id, UNRESOLVED, at, detail=CEILING, policy=policy.version)
        return
    due = (_later(at, timedelta(seconds=policy.steps[count - 1])) if count < policy.ceiling
           else _later(first, policy.least))
    note(conn, w.id, ABSENT, at, detail=why, next_at=due, policy=policy.version)


def _attempt_due(w: Wait, policy: RetryPolicy, now: str) -> bool:
    """Whether the next counted attempt may be made.  An absence counted while no policy was in
    force has no next time of its own: the policy's step runs from it."""
    if not w.absences:
        return True
    last = w.absences[-1]
    step = timedelta(seconds=policy.steps[min(len(w.absences), len(policy.steps)) - 1])
    return instant(now) >= instant(last.next_at or _later(last.at, step))


# ── The record brought to what is missing now ────────────────────────────────

def _end(conn: sqlite3.Connection, w: Wait, now: str, why: str,
         policy: Optional[RetryPolicy]) -> None:
    """At once: by the owner's doing, not by any count."""
    note(conn, w.id, UNRESOLVED, now, detail=why, policy=policy.version if policy else None)


def end_purged(conn: sqlite3.Connection, source: str, canonical: str, now: str) -> None:
    """Record, in the caller's transaction, that the message's content is not waited for because
    the owner purged it: its wait, open or ended otherwise, or a new one."""
    if not content_missing(conn, source, canonical):
        return                                         # no mail whose content is waited for
    last = next((w for w in reversed(waits(conn, source, canonical)) if w.missing == CONTENT
                 and not w.closed), None)
    if last is None:
        open_wait(conn, source, canonical, CONTENT, "", "", now)
        last = waits(conn, source, canonical)[-1]
    if last.ended_by != PURGED:
        _end(conn, last, now, PURGED, policy_in_force(conn))


def _open_new(conn: sqlite3.Connection, m: Missing, now: str,
              policy: Optional[RetryPolicy]) -> None:
    wait_id = open_wait(conn, m.source, m.canonical, m.what, m.subject, facts(conn, m), now)
    if m.what == CONTENT:
        _seen_absent(conn, _fresh(conn, wait_id, m.source, m.canonical), policy)


def _seen_absent(conn: sqlite3.Connection, w: Wait, policy: Optional[RetryPolicy]) -> None:
    """The collection's own "not there" is the first attempt's answer.  Evidence from before
    the content last arrived, or before the wait was reopened, is about an earlier wait."""
    found = evidence(conn, w.source, w.canonical)
    if found is None or w.absences:
        return
    before = [w.reopened_at] + [o.arrived_at for o in waits(conn, w.source, w.canonical)
                                if o.id < w.id and o.missing == CONTENT]
    if all(b is None or instant(found[0]) > instant(b) for b in before):
        _absence(conn, w, found[0], found[1], policy)


def _reopen(conn: sqlite3.Connection, w: Wait, now: str) -> None:
    """A9, A18: a relevant record arrived for an unresolved wait, and did not settle it."""
    if w.missing == CONTENT:
        if w.ended_by == LOST and not lost(conn, w.source):
            note(conn, w.id, REOPENED, now, detail="source back")
        return
    found = facts(conn, _what(w))
    if found != w.facts:
        note(conn, w.id, REOPENED, now, detail=found)


def _quiet(conn: sqlite3.Connection, w: Wait, now: str, policy: Optional[RetryPolicy]) -> None:
    """One reading of an event-driven wait, and — once its quiet period has passed — its end:
    this reading is the final evaluation (A18)."""
    m = _what(w)
    why = stopped(conn, m)
    if why is not None:
        if not w.suspended:
            since = max(instant(why[1]), instant(w.opened_at))
            note(conn, w.id, SUSPENDED, min(since, instant(now)).isoformat(), detail=why[0])
        return
    if w.suspended:
        note(conn, w.id, RESUMED, now)
        w = _fresh(conn, w.id, w.source, w.canonical)
    found = facts(conn, m)
    if found != w.facts:
        note(conn, w.id, CHANGED, now, detail=found)
        return
    if policy is not None and w.quiet_for(instant(now)) >= policy.quiet:
        note(conn, w.id, UNRESOLVED, now, detail=QUIET, policy=policy.version)


def _bring_up_to_date(conn: sqlite3.Connection, source: str, canonical: str, now: str) -> None:
    """Everything but retrieval, for one signal, in one transaction; none is opened for a signal
    that lacks nothing and waits for nothing."""
    if not missing(conn, source, canonical) and all(
            w.state == SETTLED for w in waits(conn, source, canonical)):
        return
    with write_transaction(conn, "information_waits"):
        policy = policy_in_force(conn)
        now_missing = {(m.what, m.subject): m for m in missing(conn, source, canonical)}
        for w in waits(conn, source, canonical):
            if not w.closed and (w.missing, w.subject) not in now_missing:
                note(conn, w.id, ARRIVED, now)
                w = _fresh(conn, w.id, source, canonical)
            if w.state == ARRIVED and finished(conn, source, canonical):
                note(conn, w.id, SETTLED, now)
            if w.closed:
                continue
            now_missing.pop((w.missing, w.subject))
            if w.state == UNRESOLVED:
                _reopen(conn, w, now)
            elif w.missing != CONTENT:
                _quiet(conn, w, now, policy)
            else:
                _seen_absent(conn, w, policy)
        for m in now_missing.values():
            _open_new(conn, m, now, policy)
        for w in waits(conn, source, canonical):
            if w.missing != CONTENT or w.state != WAITING:
                continue
            why = LOST if lost(conn, source) else PURGED if purged(conn, source, canonical) else ""
            if why:
                _end(conn, w, now, why, policy)


# ── Retrieval ────────────────────────────────────────────────────────────────

def _retry(conn: sqlite3.Connection, w: Wait, retriever: Retriever, now: str,
           clock: Callable[[], datetime]) -> bool:
    """Ask the source once for this message.  False: it could not answer."""
    from olo.store import SourceBusy
    answer = ask(retriever, w.canonical)               # outside any transaction
    if isinstance(answer, Found):
        try:
            store(conn, w.source, answer.signals, clock)
        except SourceBusy:                             # another run holds the source: next time
            return True
        _bring_up_to_date(conn, w.source, w.canonical, now)
        if not content_missing(conn, w.source, w.canonical):
            return True
        answer = Unanswered("what it returned cannot be read")
    with write_transaction(conn, "information_attempt"):
        current = _fresh(conn, w.id, w.source, w.canonical)
        if current.state != WAITING or len(current.events) != len(w.events):
            return True                                # another step moved it meanwhile
        if purged(conn, w.source, w.canonical):        # recorded while its source was asked
            _end(conn, current, now, PURGED, policy_in_force(conn))
            return True
        if isinstance(answer, Absent):
            conn.execute("INSERT OR IGNORE INTO content_unavailable (source, message_id, reason,"
                         " noted_at) VALUES (?,?,?,?)",
                         (w.source, w.canonical, answer.reason[:200], now))
            _absence(conn, current, now, answer.reason, policy_in_force(conn))
            return True
        if current.unanswered_since is None:
            note(conn, w.id, UNANSWERED, now, detail=answer.reason)
    return False


def _retrieve(conn: sqlite3.Connection, retrievers: Mapping[str, Retriever], now: str,
              clock: Callable[[], datetime], hold: Callable[[], None]) -> None:
    policy = policy_in_force(conn)
    if policy is None:
        return
    silent: set[str] = set()
    # Least recently asked first, by the order of the attempts' records (A57.2): a message its
    # source always fails on holds up no other.
    for w in sorted(waits(conn), key=lambda w: attempts.last(
            conn, attempts.CONTENT, w.source, w.canonical)):
        retriever = retrievers.get(w.source)
        if (retriever is None or w.missing != CONTENT or w.state != WAITING
                or w.source in silent or not _attempt_due(w, policy, now)):
            continue
        hold()
        attempt = attempts.begin(conn, attempts.Work(attempts.CONTENT, w.source, w.canonical),
                                 attempts.RETRIEVAL, now)
        answered = _retry(conn, w, retriever, now, clock)
        attempts.end(conn, attempt, attempts.ANSWERED if answered else attempts.UNANSWERED, "", now)
        if not answered:
            silent.add(w.source)                       # not asked again in this step


def tend(conn: sqlite3.Connection, now: str, retrievers: Optional[Mapping[str, Retriever]] = None,
         *, clock: Optional[Callable[[], datetime]] = None,
         hold: Callable[[], None] = lambda: None) -> None:
    """Bring every wait to what is missing now, and ask each available source (*retrievers*, by
    source) for what is due.  *clock* times the run that stores what was found; *hold* is called
    before each source is asked, and stops the step by raising."""
    from olo.canonical import canonical_signals
    from olo.store import utc_now
    for source, canonical in canonical_signals(conn):
        _bring_up_to_date(conn, source, canonical, now)
    if retrievers:
        _retrieve(conn, retrievers, now, clock or utc_now, hold)
