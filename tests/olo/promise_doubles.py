"""Doubles and helpers for the commitment writer's tests (olo.promises): a typed writer that
answers by script and records every request, and a business whose synthetic messages are
ingested and settled by the real worker and decided through discovery."""
from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Optional

from olo.canonical import owed
from olo.discovery import discover
from olo.discovery.evidence import (
    NOT_ASKED,
    Conclusion,
    JevEvidence,
    PassEvidence,
    TriageEvidence,
)
from olo.discovery.passes import ParticipantAnswer, SharedAnswer
from olo.memory.business_commitments import commitment_history, unsettled_counterparties
from olo.promises import settle_owed, write_commitments
from olo.promises.requests import (
    CANNOT_TELL,
    NOT_IN_MESSAGE,
    REPEATS,
    UNCHANGED,
    CommitmentView,
    ExtractedPromise,
    Extraction,
    ExtractRequest,
    Match,
    Matching,
    MatchRequest,
    PromiseView,
)
from tests.olo.test_x2_canonical import message
from tests.olo.test_x2_discovery import SOURCE, at, content, email, people, run
from tests.olo.test_x2_participants import ALICE, CAROL, pipeline, with_conn


def dumped(obj: object) -> str:
    return json.dumps(dataclasses.asdict(obj), sort_keys=True,
                      default=lambda o: sorted(o) if isinstance(o, frozenset) else str(o))


@dataclass(frozen=True)
class Says:
    """One promise a scripted message makes, to the addresses in *to* (None: cannot tell)."""
    promise: str
    to: Optional[tuple[str, ...]] = None
    due: str = ""


class PromiseDouble:
    """A typed ``PromiseWriter``.  *says*: message id → its promises.  *does*: message id → a
    callable (or one word) giving the answer for a commitment the message's text concerns;
    ``(answer, words)`` names the promise of those words.  Otherwise a commitment is repeated
    by a promise of the same words, not in the message when it was recorded from it, and
    unchanged.  As the request asks, a promise goes first to a commitment open before the
    message."""

    def __init__(self, says: Optional[dict] = None, does: Optional[dict] = None) -> None:
        self.says, self.does = dict(says or {}), dict(does or {})
        self.extracts: list[ExtractRequest] = []
        self.matchings: list[MatchRequest] = []
        self.fail: Optional[Callable[[str, object], bool]] = None
        self.during: Optional[Callable[[], object]] = None

    @staticmethod
    def message(request) -> str:
        return request.context.signal.handle.rsplit(":", 1)[1]

    def _enter(self, kind: str, request: object) -> None:
        if self.during:
            hook, self.during = self.during, None
            hook()
        if self.fail and self.fail(kind, request):
            raise TimeoutError("the writer timed out")

    def extract(self, request: ExtractRequest) -> Extraction:
        self.extracts.append(request)
        self._enter("extract", request)
        refs = {email: p.ref for p in request.parties for email in p.who.split(", ")}
        return Extraction(tuple(
            ExtractedPromise(s.promise, s.due, CANNOT_TELL if s.to is None
                             else frozenset(refs.get(e, e) for e in s.to))
            for s in self.says.get(self.message(request), ())), "typed double", "extract/double")

    def _answer(self, msg: str, c: CommitmentView, left: list[PromiseView]) -> Match:
        rule = self.does.get(msg)
        said = rule(c) if callable(rule) else rule
        if isinstance(said, tuple):
            named = next((p for p in left if p.promise == said[1]), None)
            if named is not None:
                left.remove(named)
                return Match(c.commitment_id, said[0], named.ref)
        if said in c.answers:
            return Match(c.commitment_id, said)
        same = next((p for p in left if p.promise == c.promise), None)
        if same is not None:
            left.remove(same)
            return Match(c.commitment_id, REPEATS, same.ref)
        return Match(c.commitment_id,
                     NOT_IN_MESSAGE if NOT_IN_MESSAGE in c.answers else UNCHANGED)

    def match(self, request: MatchRequest) -> Matching:
        self.matchings.append(request)
        self._enter("match", request)
        left, msg = list(request.promises), self.message(request)
        earlier_first = sorted(request.commitments, key=lambda c: c.status != "open")
        return Matching(tuple(self._answer(msg, c, left) for c in earlier_first),
                        "typed double", "match/double")

    def asked(self, msg: str) -> tuple[int, int]:
        """(extractions, matching passes) asked about *msg*."""
        return (sum(self.message(r) == msg for r in self.extracts),
                sum(self.message(r) == msg for r in self.matchings))

    def forget(self) -> None:
        self.extracts, self.matchings = [], []


class NoWriter:
    """A writer that must not be asked."""

    def extract(self, request):
        raise AssertionError("the writer was asked to extract")

    def match(self, request):
        raise AssertionError("the writer was asked to match")


def told_of_gaps(request, work: str) -> dict:
    """What a typed double adds to a participant answer when its request tells of a gap (A13):
    *work*, as triage's explicit answer with its reason."""
    if not request.gaps:
        return {}
    said = TriageEvidence((("same_matter", ()), ("work", work)), "typed double", "double", "double")
    return {"work": work, "evidence": PassEvidence(JevEvidence(NOT_ASKED), said, "none", (
        Conclusion("work", work != "no_work", "triage"),))}


class Decider:
    """Discovery's typed judge: no work, and *promise* ("promise", "no_promise" or
    "cannot_tell") for a message the business wrote."""

    def __init__(self, promise: str = "promise") -> None:
        self.promise = promise
        self.requests: list = []

    def shared(self, request) -> SharedAnswer:
        self.requests.append(request)
        business = request.business_side
        typed = (("work", "no_work"),) + ((("promise", self.promise),) if business else ())
        makes = self.promise != "no_promise"
        return SharedAnswer(
            False, 0.5, "", "typed double", frozenset(), "triage", makes if business else None,
            PassEvidence(JevEvidence(NOT_ASKED),
                         TriageEvidence(typed, "typed double", "double", "double"), "none",
                         (Conclusion("promise", makes, "triage"),) if business else ()))

    def participant(self, request) -> ParticipantAnswer:
        self.requests.append(request)
        return ParticipantAnswer(frozenset(), **told_of_gaps(request, "no_work"))


class Business:
    """A synthetic business: its messages go through the worker, discovery and the writer."""

    def __init__(self, tmp_path) -> None:
        self.p = pipeline(tmp_path)
        people(self.p)
        self.writer = PromiseDouble()
        self.minute = 0

    def now(self) -> str:
        self.minute += 1
        return at(self.minute % 60)

    def ask(self, fn, *args):
        return with_conn(self.p, fn, *args)

    def sql(self, query: str, params: tuple = ()) -> list[tuple]:
        return self.ask(lambda c: [tuple(r) for r in c.execute(query, params)])

    def receive(self, *signals) -> None:
        run(self.p, *signals)

    def sends(self, msg: str, to, day: int, *, says=None, does=None, promise=None, cc=(),
              bcc=(), body: str = "A message.", decide: bool = True) -> None:
        """The business sends *msg*: scripted, stored with its content, and decided."""
        if says is not None:
            self.writer.says[msg] = tuple(says)
        if does is not None:
            self.writer.does[msg] = does
        self.receive(content(msg, sent=True, to=to, cc=cc, bcc=bcc, day=day, body=body))
        if decide:
            self.decide(msg, promise or ("promise" if says else "no_promise"))

    def decide(self, msg: str, promise: str = "promise", judge=None) -> None:
        out = self.ask(lambda c: discover(c, SOURCE, msg, judge or Decider(promise), self.now()))
        assert out.status == "decided", out

    def write(self, msg: str, writer=None):
        return self.ask(lambda c: write_commitments(c, SOURCE, msg, writer or self.writer,
                                                    self.now()))

    def settle(self) -> list[tuple[str, str]]:
        done = self.ask(lambda c: settle_owed(c, self.writer, self.now()))
        return [(msg, outcome.status) for _, msg, outcome in done]

    def history(self, contact: str) -> dict[str, list[tuple]]:
        """Commitment id → (promise, due, status, source message) of each version."""
        def read(c):
            return {cid: [(v.promise, v.due_at, v.status, v.source_handle.rsplit(":", 1)[1])
                          for v in commitment_history(c, cid)]
                    for (cid,) in c.execute("SELECT id FROM business_commitments WHERE"
                                            " contact_id=? ORDER BY created_at, id",
                                            (contact,)).fetchall()}
        return self.ask(read)

    def states(self, contact: str) -> list[tuple[str, str]]:
        """(promise, status) of each of the contact's commitments now."""
        return sorted((vs[-1][0], vs[-1][2]) for vs in self.history(contact).values())

    def versions(self) -> int:
        return self.sql("SELECT COUNT(*) FROM business_commitment_versions")[0][0]

    def outcomes(self, msg: str) -> list[tuple[str, str]]:
        return self.sql("SELECT cause, result FROM commitment_outcomes WHERE canonical_id=?"
                        " ORDER BY id", (msg,))

    def recomputed(self) -> set[tuple]:
        """Every commitment's (contact, promise, due, status), worked out here from the outcomes
        and their assertions alone, checked against its current version (C19.6).  One that a
        message asserts something of and no longer supports, by the stored records read here
        directly, awaits its invalidation: it must be withheld (C20.2), and is left out."""
        def supported(c, source: str, msg: str, contact: str) -> bool:
            ids = (source, msg, f"c:{msg}")
            said = [kind == "email.sent" or (kind == "email.content" and json.loads(
                payload)["direction"] == "sent") for kind, payload in c.execute(
                "SELECT kind, payload FROM signals WHERE source=? AND external_id IN (?,?)", ids)]
            named = [(r[0] == "bcc", r[1]) for r in c.execute(
                "SELECT DISTINCT role, COALESCE(contact_id, email) FROM signal_addresses WHERE"
                " source=? AND signal_id IN (?,?) AND disposition<>'own'", ids)]
            visible = {who for blind, who in named if not blind} or (
                {who for _, who in named} if len(named) == 1 else set())
            return all(said) and contact in visible

        def read(c):
            withheld = unsettled_counterparties(c)
            covers = [(r[0], (r[1], r[2]), set(json.loads(r[3]))) for r in c.execute(
                "SELECT id, source, canonical_id, contacts FROM commitment_outcomes ORDER BY id")]
            sent = {(r[0], r[1][len("c:"):]): r[2] for r in c.execute(
                "SELECT source, external_id, occurred_at FROM signals")}
            out = set()
            for cid, contact in c.execute("SELECT id, contact_id FROM business_commitments"):
                last = {signal: oid for oid, signal, people in covers if contact in people}
                stands = [(sent[signal], *signal, *c.execute(
                    "SELECT effect, promise, due_at FROM commitment_assertions WHERE"
                    " outcome_id=? AND commitment_id=?", (oid, cid)).fetchone())
                    for signal, oid in last.items() if c.execute(
                        "SELECT 1 FROM commitment_assertions WHERE outcome_id=? AND"
                        " commitment_id=?", (oid, cid)).fetchone()]
                if not all(supported(c, *a[1:3], contact) for a in stands):
                    assert contact in withheld, cid
                    continue
                state = None
                for *_, effect, promise, due in sorted(stands, key=lambda a: a[:3]):
                    if effect in ("create", "update"):
                        state = (promise, due, "open") if state or effect == "create" else None
                    elif state:
                        state = (*state[:2], {"fulfil": "fulfilled", "withdraw": "withdrawn"}[effect])
                now = commitment_history(c, cid)[-1]
                if now.outcome_id is None:
                    continue                         # recorded directly, not by the writer
                assert (state or (now.promise, now.due_at, "retracted")) == (
                    now.promise, now.due_at, now.status), cid
                out.add((contact, now.promise, now.due_at, now.status))
            return out
        return self.ask(read)


# ── What may happen to a message after it was judged ─────────────────────────

def redecided(b: Business, msg: str = "m1", day: int = 1, promise: str = "promise",
              to=(ALICE,)) -> None:
    """*msg* judged again on the same content: its metadata record arrived and names Carol too,
    so a participant was added."""
    md, _ = email(msg, sent=True, to=to, day=day, metadata_cc=(CAROL,))
    b.receive(md)
    b.decide(msg, promise)


def disagreeing(msg: str, to, day: int):
    """The message's metadata record, saying it was received: with it stored, the message's
    records disagree and it reads as the counterparty's (R12)."""
    md, _ = message(msg, sent=True, to=to, day=day, metadata_labels=["INBOX"])
    assert md.kind == "email.received"
    return md


def found_received(b: Business, msg: str, to, day: int) -> None:
    """The disagreeing record arrives, and the message is decided again (C10)."""
    b.receive(disagreeing(msg, to, day))
    assert b.ask(owed, SOURCE, msg) == "direction changed"
    b.decide(msg)


def leaves(b: Business, msg: str, email_: str, contact: str) -> None:
    """*contact* is no longer among *msg*'s recorded participants.  Edited: a settled
    association is permanent, so no present path does this."""
    def leave(c):
        c.execute("DELETE FROM signal_addresses WHERE signal_id=? AND email=?",
                  (f"c:{msg}", email_))
        c.execute("DELETE FROM signal_participants WHERE signal_id=? AND contact_id=?",
                  (f"c:{msg}", contact))
    b.ask(leave)
