"""The proposal envelope, and what code checks before an operator sees it.

The agent submits one envelope::

    {"actions": [{"type": "calendar.move_event", "args": {"appointment": "appt_h1",
                                                          "slot": "slot_h7"}},
                 {"type": "gmail.reply", "args": {"thread": "thread_h1", "subject": "...",
                                                  "body": "... {{new_time}} ..."}}],
     "basis": [{"claim": "...", "source": "message", "quote": "the day after"},
               {"claim": "...", "source": "config", "key": "scheduling.hours.wed"}],
     "rationale": "..."}

``actions`` is executed, so it is strict: facts by handle only (``olo.context_first.runs``),
the only free text a reply's subject and body, every time in it a placeholder Olo fills.
``basis`` ties each fact the agent relied on to the customer's own words (a verbatim quote),
a rule Olo enforces (its key) or a memory (its handle); code checks the quote is the
customer's and the key exists, never whether the claim follows.  ``rationale`` is prose for the
operator.  There is no intent label, date expression, preference or confidence field: what the
customer meant lives in their words, the quotes, and the agent's choice.

Shapes (``SHAPES``): a move with its confirming reply (one approval, ``propose_reschedule_to``),
a reply alone (a clarification offering real slots, or an answer, ``propose_reply_noted``), or
a handoff to the operator (nothing proposed).  A reply is sent by Olo once approved, exactly as
shown.  In a run for an email the ledger recorded on no appointment (its customer has several
and named none), the only reply is one asking which, naming two or more of their appointments
by handle (``propose_clarify_noted``, olo.clarify_action); nothing moves.  The operator sees
the agent's note beside each (``olo.executor.agent_slots.reading``).

A rejected submission comes back to the agent as facts to act on, within ``MAX_REJECTIONS``;
the critic's grounded objection comes back once (``MAX_OBJECTIONS``), then goes to the
operator with the proposal.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Optional
from zoneinfo import ZoneInfo

from olo.context_first import critic, render, runs

if TYPE_CHECKING:
    import sqlite3

    from olo.context_first.tools import Deps

__all__ = ["MAX_OBJECTIONS", "MAX_REJECTIONS", "SHAPES", "Envelope", "Rejected", "parse",
           "rules_facts", "submit"]

#: Rejected submissions a run may make before it must hand off.
MAX_REJECTIONS = 3
#: Critic objections returned to the agent before the next goes to the operator instead.
MAX_OBJECTIONS = 1

#: Each action type's arguments: (required, optional).
ARGS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "calendar.move_event": (frozenset({"appointment", "slot"}), frozenset()),
    "gmail.reply": (frozenset({"thread", "subject", "body"}), frozenset({"offers"})),
    "operator.handoff": (frozenset({"reason"}), frozenset()),
}
#: The action sets a proposal may be, and what carries each out.
SHAPES: dict[frozenset[str], str] = {
    frozenset({"calendar.move_event", "gmail.reply"}): "reschedule",
    frozenset({"gmail.reply"}): "reply",
    frozenset({"operator.handoff"}): "handoff",
}
#: Each basis source, and the field naming what it cites.
_FIELD = {"message": "quote", "config": "key", "memory": "memory"}
_SOURCES = tuple(_FIELD)
_MAX_BASIS = 12
_MAX_OFFERS = 3
_APPOINTMENT = re.compile(r"\{\{\s*(appt_h\d+)\s*\}\}")


class Rejected(Exception):
    """The submission fails code's checks: *problems* are facts for the agent to act on."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Action:
    type: str
    args: Mapping[str, Any]


@dataclass(frozen=True)
class Basis:
    claim: str
    source: str
    ref: str  # the quote, the configuration key, or the memory handle


@dataclass(frozen=True)
class Envelope:
    actions: tuple[Action, ...]
    basis: tuple[Basis, ...]
    rationale: str

    @property
    def shape(self) -> str:
        return SHAPES[frozenset(a.type for a in self.actions)]

    def action(self, kind: str) -> Optional[Action]:
        return next((a for a in self.actions if a.type == kind), None)


def _text(value: Any, what: str, most: int, problems: list[str]) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > most:
        problems.append(f"{what} must be text of 1 to {most} characters")
        return ""
    return value


def _action(raw: Any, problems: list[str]) -> Optional[Action]:
    if not isinstance(raw, dict) or set(raw) != {"type", "args"}:
        problems.append('each action is {"type": ..., "args": {...}}')
        return None
    kind, args = raw["type"], raw["args"]
    if kind not in ARGS or not isinstance(args, dict):
        problems.append(f"action type must be one of {', '.join(ARGS)}")
        return None
    required, optional = ARGS[kind]
    wrong = sorted(set(args) - required - optional) + sorted(required - set(args))
    if wrong:
        problems.append(f"{kind} takes exactly {', '.join(sorted(required))}"
                        + (f" (and optionally {', '.join(sorted(optional))})" if optional
                           else "") + f"; check {', '.join(wrong)}")
        return None
    return Action(kind, args)


def _basis(raw: Any, problems: list[str]) -> Optional[Basis]:
    if not isinstance(raw, dict) or raw.get("source") not in _SOURCES:
        problems.append('each basis item is {"claim": ..., "source": "message"|"config"|'
                        '"memory", and "quote", "key" or "memory"}')
        return None
    field = _FIELD[raw["source"]]
    claim = _text(raw.get("claim"), "a basis claim", 300, problems)
    ref = _text(raw.get(field), f"a {raw['source']} basis {field}", 300, problems)
    return Basis(claim, raw["source"], ref) if claim and ref else None


def parse(raw: Mapping[str, Any]) -> Envelope:
    """The envelope, or Rejected naming what is malformed."""
    problems: list[str] = []
    actions = raw.get("actions")
    basis = raw.get("basis", [])
    if not isinstance(actions, list) or not actions:
        raise Rejected(["actions must be a non-empty list"])
    if not isinstance(basis, list) or len(basis) > _MAX_BASIS:
        raise Rejected([f"basis must be a list of at most {_MAX_BASIS} items"])
    parsed = [_action(a, problems) for a in actions]
    items = [_basis(b, problems) for b in basis]
    rationale = raw.get("rationale", "")
    if not isinstance(rationale, str) or len(rationale) > 2000:
        problems.append("rationale must be text of at most 2000 characters")
    if problems:
        raise Rejected(problems)
    kinds = [a.type for a in parsed if a is not None]
    if len(set(kinds)) != len(kinds) or frozenset(kinds) not in SHAPES:
        raise Rejected(["a proposal is a move with its confirming reply, a reply alone, or a"
                        " handoff to the operator"])
    return Envelope(tuple(a for a in parsed if a is not None),
                    tuple(b for b in items if b is not None), str(rationale))


def rules_facts(rules: Mapping[str, Any]) -> dict[str, str]:
    """The scheduling rules the executor enforces, one citable key per fact."""
    out = {}
    for name, value in rules.items():
        if isinstance(value, dict):
            for sub, v in value.items():
                spans = v if isinstance(v, list) and v and isinstance(v[0], list) else [v]
                out[f"scheduling.{name}.{sub}"] = ", ".join("-".join(s) for s in spans)
        else:
            out[f"scheduling.{name}"] = str(value)
    return out


# ── the checks ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Checked:
    """A submission that passed code's checks, ready for the critic and the executor."""

    shape: str
    commitment_id: str
    start: str
    subject: str
    body: str
    offers: tuple[dict[str, str], ...]
    current: str
    outcome: str
    note: dict[str, Any]
    version: Optional[int] = None  # the appointment's ledger version the proposal was made at
    asked: tuple[str, ...] = ()  # the appointments a run on no appointment asks about


def _slot(store: sqlite3.Connection, run: runs.Run, handle: Any, problems: list[str],
          what: str) -> Optional[dict[str, Any]]:
    ref = runs.resolve(store, run.run_id, handle, "slot")
    if ref is None:
        problems.append(f"{what} {handle!r} is not a slot olo_find_slots listed in this run")
    elif ref["commitment_id"] != run.commitment_id:
        problems.append(f"{what} {handle!r} was listed for another appointment")
    return ref


def _appointment(deps: Deps, ledger: sqlite3.Connection, store: sqlite3.Connection,
                 run: runs.Run, env: Envelope, problems: list[str]) -> Optional[dict]:
    from olo.ledger import get_current_state

    move = env.action("calendar.move_event")
    if move is None:
        return get_current_state(ledger, run.commitment_id)
    ref = runs.resolve(store, run.run_id, move.args["appointment"], "appointment")
    if ref is None:
        problems.append(f"appointment {move.args['appointment']!r} is not one olo_context"
                        " returned in this run")
        return None
    if ref["commitment_id"] != run.commitment_id:
        problems.append("this run acts on the appointment the customer's request is recorded"
                        " on only; if they mean another one, ask them or hand off")
        return None
    state = get_current_state(ledger, run.commitment_id)
    if state is None or state["version"] != ref["version"]:
        problems.append("the appointment changed since you read it: call olo_context again")
        return None
    return state


def _grounding(deps: Deps, ledger: sqlite3.Connection, store: sqlite3.Connection,
               run: runs.Run, env: Envelope, problems: list[str]) -> None:
    facts: Optional[dict[str, str]] = None
    for item in env.basis:
        if item.source == "message" and not critic.verbatim(run.message, item.ref):
            problems.append(f"the quote {item.ref!r} is not in the customer's email: quote"
                            " their exact words, or drop the claim")
        elif item.source == "config":
            if facts is None:
                facts = rules_facts(deps.executor(ledger, {"op": "business_rules"})["rules"])
            if item.ref not in facts:
                problems.append(f"{item.ref!r} is not a rule key olo_business_rules lists")
        elif item.source == "memory" and runs.resolve(store, run.run_id, item.ref,
                                                      "memory") is None:
            problems.append(f"{item.ref!r} is not a memory olo_recall_memory returned")
    if env.shape == "reschedule" and not any(b.source == "message" for b in env.basis):
        problems.append("a move rests on what the customer asked: cite their words (a basis"
                        " item with source 'message' and their exact quote)")


def _appointments(ledger: sqlite3.Connection, store: sqlite3.Connection, run: runs.Run,
                  zone: Any) -> dict[str, str]:
    """``{{appt_h1}}``...: each appointment this run's tools issued, as Olo writes its time now,
    so a reply can name the customer's appointments (asking which one they mean) without the
    model writing a date."""
    from olo.executor.protocol import instant
    from olo.ledger import get_current_state

    if zone is None:
        return {}
    out = {}
    for row in store.execute("SELECT handle, ref FROM handles WHERE run_id=? AND kind=?",
                             (run.run_id, "appointment")):
        state = get_current_state(ledger, json.loads(row["ref"])["commitment_id"]) or {}
        starts = instant(state.get("scheduled_start"))
        if starts is not None:
            out[row["handle"]] = render.start_label(starts, zone)
    return out


def _labels(state: dict[str, Any], zone: Any) -> tuple[str, str]:
    from olo.executor.protocol import instant

    starts = instant(state.get("scheduled_start"))
    if starts is None or zone is None:  # no rules, no business clock: no date is written
        return "", ""
    local = starts.astimezone(zone)
    return render.start_label(starts, zone), f"{local:%A, %B} {local.day}, {local.year}"


def _offers(store: sqlite3.Connection, run: runs.Run, reply: Action, move: Optional[Action],
            values: dict[str, str], problems: list[str]) -> list[dict[str, str]]:
    """The slots a reply offers (``{{offer_1}}``...: their labels into *values*)."""
    offers = reply.args.get("offers", [])
    if not isinstance(offers, list) or len(offers) > _MAX_OFFERS or (offers and move):
        problems.append(f"offers is a list of at most {_MAX_OFFERS} slot handles, for a reply"
                        " that moves nothing")
        return []
    offered = []
    for n, handle in enumerate(offers, 1):
        slot = _slot(store, run, handle, problems, "offer")
        if slot is not None:
            values[f"offer_{n}"] = slot["label"]
            offered.append({"start": slot["start"], "end": slot["end"], "label": slot["label"]})
    return offered


def _asked(store: sqlite3.Connection, run: runs.Run, env: Envelope, body: str,
           problems: list[str]) -> tuple[str, ...]:
    """The appointments a reply in a run on no appointment names (``{{appt_hN}}``): it may
    only ask which one the customer means, naming two or more of those olo_context listed."""
    if run.commitment_id:
        return ()
    if env.action("calendar.move_event") is not None:
        problems.append("this run cannot move anything: the customer's email is recorded on"
                        " none of their appointments; ask which one they mean, or hand off")
        return ()
    asked = []
    for handle in dict.fromkeys(_APPOINTMENT.findall(body)):
        ref = runs.resolve(store, run.run_id, handle, "appointment")
        if ref is not None:
            asked.append(ref["commitment_id"])
    if len(asked) < 2:
        problems.append("ask which appointment they mean: name two or more of the"
                        " appointments olo_context listed, each as its handle in braces"
                        " ({{appt_h1}}, {{appt_h2}})")
    return tuple(asked)


def _moved(store: sqlite3.Connection, run: runs.Run, move: Optional[Action],
           state: Optional[dict[str, Any]], body: str, values: dict[str, str], current: str,
           problems: list[str]) -> tuple[str, str]:
    """(new start, outcome) of the proposal's move, if any; its slot's label becomes
    ``{{new_time}}``, which the confirming reply must name."""
    from olo.executor.protocol import instant

    if move is None:
        return "", ""
    start = outcome = ""
    slot = _slot(store, run, move.args["slot"], problems, "slot")
    if slot is not None and state is not None:
        if instant(slot["start"]) == instant(state.get("scheduled_start")):
            problems.append("that slot is where the appointment already is: a move there"
                            " changes nothing")
        start = slot["start"]
        values["new_time"] = slot["label"]
        outcome = f"move the appointment from {current} to {slot['label']}"
    if "{{new_time}}" not in body.replace(" ", ""):
        problems.append("the confirming reply must name the new slot as {{new_time}}")
    return start, outcome


def check(deps: Deps, ledger: sqlite3.Connection, store: sqlite3.Connection,
          run: runs.Run, env: Envelope, zone: Any) -> Checked:
    """What code checks of *env*, without reading what the customer meant; Rejected names
    every problem found."""
    problems: list[str] = []
    note = {"basis": [{"claim": b.claim, "source": b.source, _FIELD[b.source]: b.ref}
                      for b in env.basis], "rationale": env.rationale}
    if env.shape == "handoff":
        reason = _text(env.actions[0].args.get("reason"), "the handoff reason", 1000,
                       problems)
        if problems:
            raise Rejected(problems)
        return Checked("handoff", run.commitment_id, "", "", "", (), "", reason, note)
    state = _appointment(deps, ledger, store, run, env, problems)
    reply = env.action("gmail.reply")
    assert reply is not None  # every other shape has one
    if runs.resolve(store, run.run_id, reply.args["thread"], "thread") is None:
        problems.append(f"thread {reply.args['thread']!r} is not this run's thread (thread_h1)")
    subject = _text(reply.args["subject"], "the reply's subject", 200, problems)
    body = _text(reply.args["body"], "the reply's body", 10000, problems)
    _grounding(deps, ledger, store, run, env, problems)
    current, old_date = _labels(state or {}, zone)
    values = _appointments(ledger, store, run, zone) | (
        {"old_date": old_date} if old_date else {})
    move = env.action("calendar.move_event")
    start, outcome = _moved(store, run, move, state, body, values, current, problems)
    offered = _offers(store, run, reply, move, values, problems)
    asked = _asked(store, run, env, body, problems)
    if asked and offered:
        problems.append("a reply asking which appointment offers no slots")
    try:
        filled = render.fill(body, values)
    except render.Unfilled as exc:
        problems.append(f"the reply names {exc}, which this proposal gives no value for"
                        f" (it may use {', '.join('{{' + v + '}}' for v in sorted(values))})")
        filled = body
    if problems:
        raise Rejected(problems)
    if move is None:
        outcome = (f"move nothing; reply to the customer: {filled!r}")
    else:
        outcome = f"{outcome}, and reply to the customer: {filled!r}"
    note["outcome"] = outcome
    if offered:
        note["offers"] = [o["label"] for o in offered]
        note["offered"] = [{"start": o["start"], "end": o["end"]} for o in offered]
    if asked:
        note["asked"] = [values[h] for h in dict.fromkeys(_APPOINTMENT.findall(body))
                         if h in values]
    return Checked(env.shape, run.commitment_id, start, subject, filled, tuple(offered),
                   current, outcome, note, (state or {}).get("version"), asked)


# ── submitting ────────────────────────────────────────────────────────────────


def _rejected(store: sqlite3.Connection, run: runs.Run, raw: Any, problems: list[str],
              now: datetime) -> dict[str, Any]:
    count = runs.tally(store, run.run_id, "rejection")
    runs.record_submission(store, run.run_id, raw, {"accepted": False, "problems": problems},
                           None, now)
    left = max(MAX_REJECTIONS - count, 0)
    return {"status": "rejected", "problems": problems, "attempts_left": left,
            "note": ("Nothing was proposed. Fix these and submit again." if left else
                     "Nothing was proposed, and this run may not submit again except a"
                     " handoff to the operator.")}


def _critic(deps: Deps, store: sqlite3.Connection, run: runs.Run,
            checked: Checked) -> tuple[Optional[dict[str, Any]], critic.Verdict]:
    """The critic's verdict, and the agent's answer when its objection goes back to it."""
    verdict = critic.Verdict(False, False, "", "no critic is configured")
    if deps.critic is not None:
        try:
            model = deps.critic()
        # health: allow BLE001 -- a critic that cannot start did not run; the operator is told
        except Exception as exc:
            verdict = critic.Verdict(False, False, "",
                                     f"the critic could not start ({type(exc).__name__})")
        else:
            verdict = critic.review(model, message=run.message, sent=run.sent_at,
                                    current=checked.current, outcome=checked.outcome)
    if verdict.contradiction and run.objections < MAX_OBJECTIONS:
        runs.tally(store, run.run_id, "objection")
        return {"status": "rejected", "problems": [
            f"a second reading finds this contradicts the customer's words"
            f" {verdict.customer_words!r}: {verdict.why}"],
            "note": "Nothing was proposed. Reconsider; if you still think it right, submit"
                    " again and the operator will see both readings."}, verdict
    return None, verdict


def _zone(deps: Deps, ledger: sqlite3.Connection) -> Optional[ZoneInfo]:
    """The business's time zone; None when it has no scheduling rules (a reply that moves
    nothing and names no date can still be proposed then)."""
    from olo.actions import ActionRefused

    try:
        return ZoneInfo(deps.executor(ledger, {"op": "business_rules"})["rules"]["time_zone"])
    except ActionRefused as exc:
        if exc.code == "no_scheduling_rules":
            return None
        raise


def submit(deps: Deps, raw: Mapping[str, Any]) -> dict[str, Any]:
    """The agent's ``olo_submit_proposal``: checked, read again by the critic, and sent to the
    executor for the operator's approval; or the facts that stopped it."""
    from olo.actions import ActionRefused

    store, ledger, now = deps.store(), deps.ledger(), deps.clock()
    try:
        run = runs.get_run(store, deps.run_id())
        if run is None:
            return {"error": "olo_submit_proposal answers only a triggered run"}
        if run.outcome is not None:
            return {"error": f"this run already ended ({run.outcome}); nothing more is"
                             " proposed in it"}
        try:
            env = parse(raw)
            if run.rejections >= MAX_REJECTIONS and env.shape != "handoff":
                raise Rejected(["this run used its attempts: hand off to the operator"])
            checked = check(deps, ledger, store, run, env, _zone(deps, ledger))
        except Rejected as exc:
            return _rejected(store, run, raw, exc.problems, now)
        except ActionRefused as exc:
            return _rejected(store, run, raw, [f"Olo cannot check it now: {exc}"], now)
        if checked.shape == "handoff":
            runs.record_submission(store, run.run_id, raw, {"accepted": True,
                                                            "handoff": checked.outcome},
                                   None, now)
            runs.settle(store, run.run_id, "handoff", None)
            return {"status": "handed_off",
                    "note": "An operator answers the customer. Nothing was proposed."}
        back, verdict = _critic(deps, store, run, checked)
        if back is not None:
            runs.record_submission(store, run.run_id, raw, {"accepted": False,
                                   "critic": verdict.as_dict()}, None, now)
            return back
        note = checked.note | {"critic": verdict.as_dict()}
        try:
            if checked.shape == "reschedule":
                out = deps.executor(ledger, {
                    "op": "propose_reschedule_to", "commitment_id": checked.commitment_id,
                    "start": checked.start, "subject": checked.subject, "body": checked.body,
                    "note": json.dumps(note)[:8000]})
            elif checked.asked:
                out = deps.executor(ledger, {
                    "op": "propose_clarify_noted", "contact_id": run.contact_id,
                    "source_doc_id": run.source_doc_id, "appointments": list(checked.asked),
                    "subject": checked.subject, "body": checked.body,
                    "note": json.dumps(note)[:8000]})
            else:
                out = deps.executor(ledger, {
                    "op": "propose_reply_noted", "commitment_id": checked.commitment_id,
                    "subject": checked.subject, "body": checked.body,
                    "note": json.dumps(note)[:8000]})
        except ActionRefused as exc:
            return _rejected(store, run, raw, [str(exc)], now)
        rid = str(out["request_id"])
        if checked.offers or checked.asked:
            runs.index_offer(store, run, rid, checked.version, now)
        runs.record_submission(store, run.run_id, raw, {"accepted": True,
                               "critic": verdict.as_dict()}, rid, now)
        runs.settle(store, run.run_id, "proposed", rid)
        return {"status": "proposed", "request_id": rid, "outcome": checked.outcome,
                "critic": verdict.as_dict(),
                "note": "Waiting for the operator's approval. Nothing has moved or been sent."}
    finally:
        store.close()
        ledger.close()
