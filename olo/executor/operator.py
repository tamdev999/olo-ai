"""``olo-operator``: the operator's review and decision on a draft or a Calendar move, run as an
operator's OS user.

Installed root-owned by ``install.provision`` as ``<root>/bin/olo-operator``,
which runs this module from the executor's root-owned code copy with
``python -I`` and fixes the operator socket and the business:

    olo-operator pending                         requests waiting for a decision or execution
    olo-operator inspect ID                      the complete draft, its ledger context, its hash
    olo-operator approve ID --operator NAME      approve exactly what is shown, then create it
    olo-operator reject ID --operator NAME --reason TEXT
    olo-operator execute ID                      retry an approved request: a draft already
                                                 created is checked and recorded, never
                                                 written twice
    olo-operator reconcile ID --operator NAME    for a request in reconciliation_required or
                                                 closed_unresolved: record what the writer now
                                                 verifies (the approved draft: executed; in the
                                                 local outbox, nothing: refused; in Gmail,
                                                 nothing found proves nothing)
    olo-operator reconcile-sent ID --operator NAME --message MSG --thread THREAD --reason TEXT
                                                 a confirming reply in reconciliation_required:
                                                 record it sent from what you saw in the
                                                 mailbox's Sent folder, which the executor
                                                 cannot read (only the message Gmail answered
                                                 its send with, in the customer's thread)
    olo-operator close ID --operator NAME --reason TEXT
                                                 end a request whose outcome cannot be settled
                                                 (closed_unresolved: a draft may exist)
    olo-operator status ID                       state, remote outcome and the history

Everything shown comes from the executor over the operator socket, which only
operator uids can reach: the action and its hash from the executor's store,
and the ledger context read by the executor from the ledger now.  Nothing
the business agent's identity can write is displayed or relied on, and no
code it can write runs here.  The action's hash is recomputed here from the
displayed bytes, and the approval names that hash.  Passphrases are read
from the terminal only (never arguments, environment or a pipe) and go to
the executor, which checks them against its own verifier.  An operator
enrolled to be authenticated by its OS user (``enroll ... --os-auth``) types
the decision's word on the terminal instead, with the same refusals; the
executor accepts it from that operator's uid only.  Every draft is created,
never sent; a Calendar move notifies no one (``MOVE_BANNER``).

Exit status: 0 done, 1 refused (the reason is printed), 3 executor unavailable.
Stdlib only.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import sys
import unicodedata
from pathlib import Path
from typing import Any, NoReturn, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from olo.executor.client import ExecutorUnavailable, request
from olo.executor.protocol import (
    MOVE_OPERATION,
    OPERATION,
    SEND_OPERATION,
    canonical_json,
    instant,
    pair_hash,
)

BANNER = "CREATE GMAIL DRAFT — DO NOT SEND"
MOVE_BANNER = "MOVE CALENDAR EVENT — NO EMAIL"
RESCHEDULE_BANNER = "RESCHEDULE — MOVE THE CALENDAR EVENT, THEN SEND THE REPLY BELOW"
SEND_BANNER = "SEND A REPLY TO THE CUSTOMER — APPROVED ONLY WITH ITS MOVE"
REPLY_BANNER = "SEND THIS REPLY TO THE CUSTOMER — OLO SENDS IT WHEN YOU APPROVE"
_INVISIBLE = {"Cc", "Cf", "Co", "Cn", "Zl", "Zp"}
_FINAL_STATES = (
    "rejected",
    "superseded",
    "executed",
    "reconciliation_required",
    "closed_unresolved",
)
_STATE_NOTES = {
    "claimed": "execution started and its outcome is not recorded: a draft may exist."
    " `olo-operator execute {}` checks the writer first and never writes a second draft",
    "reconciliation_required": "the writer holds something that is not this request's"
    " approved draft, or nothing it can show, or could not be read.  Look in the outbox"
    " or the mailbox's drafts, then `olo-operator reconcile {}` records only what it"
    " verifies; nothing is retried.  If it cannot be settled, `olo-operator close {}`"
    " ends the request without claiming no draft exists",
    "closed_unresolved": "closed without being settled (its outcome above says what is known"
    " of its draft): look in the mailbox's drafts.  No other draft for this commitment is"
    " made while the ledger stands as it is.  `olo-operator reconcile {}` still records the"
    " approved draft if it is found",
}


class Refused(RuntimeError):
    """The executor (or this command, before asking it) refused; ``code`` says why."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Session:
    """The operator socket of one business's executor."""

    def __init__(self, socket_path: Path, business_id: str) -> None:
        self.socket_path, self.business_id = socket_path, business_id

    def call(self, payload: dict[str, Any]) -> dict[str, Any]:
        reply = request(self.socket_path, {**payload, "business_id": self.business_id})
        if not reply.get("ok"):
            raise Refused(reply.get("code", "refused"), reply.get("error", "refused"))
        return reply

    def review(self, request_id: str) -> dict[str, Any]:
        """One request as the executor holds it, with the ledger context it read now."""
        reply = self.call({"op": "status", "request_id": request_id})
        linked = reply.get("confirmation")
        for part in (reply, linked) if linked else (reply,):
            digest = hashlib.sha256(
                canonical_json(part["action"]).encode("utf-8")
            ).hexdigest()
            if digest != part["action_hash"]:
                raise Refused(
                    "integrity",
                    "the executor's action does not match its own hash; do not approve",
                )
        if linked and reply.get("approval_hash") != pair_hash(
            reply["action_hash"], linked["action_hash"]
        ):
            raise Refused(
                "integrity",
                "the executor's approval hash does not bind both halves; do not approve",
            )
        return reply


def approvable(rv: dict[str, Any]) -> None:
    """Refuse, before any passphrase is used, what an approval could not stand on."""
    state = rv["state"]
    if state != "proposed":
        detail = f"; {rv['result']}" if rv.get("result") else ""
        raise Refused(
            state if state in _FINAL_STATES else "not_awaiting_approval",
            f"{rv['request_id']} is not awaiting approval (state {state}{detail})",
        )
    linked = rv.get("confirmation")
    if linked and linked["state"] != "proposed":
        raise Refused(
            "not_awaiting_approval",
            f"its reply {linked['request_id']} is not awaiting approval ({linked['state']})",
        )
    if rv["action"].get("operation") == SEND_OPERATION and rv["action"].get("after"):
        raise Refused(
            "approve_with_move",
            f"a confirming reply is approved only with its move: approve"
            f" {rv['action']['after']}",
        )
    if not rv["ledger_current"]:
        moved = f" ({rv['source_drift']})" if rv.get("source_drift") else ""
        raise Refused(
            "stale",
            f"the ledger changed since this {_noun(rv['action'])} was proposed{moved}; it"
            " cannot be approved. A new proposal is needed",
        )


def _is_move(action: dict[str, Any]) -> bool:
    return action.get("operation") == MOVE_OPERATION


def _noun(action: dict[str, Any]) -> str:
    if action.get("confirmation"):
        return "reschedule"
    if action.get("operation") == SEND_OPERATION:
        return "reply"
    return "move" if _is_move(action) else "draft"


def _local(value: str, zone: str) -> str:
    """An instant as the event's own wall-clock time, with its offset."""
    when = instant(value)
    if when is None:
        return value
    try:
        when = when.astimezone(ZoneInfo(zone)) if zone else when
    except ZoneInfoNotFoundError:
        pass
    return when.strftime("%a %Y-%m-%d %H:%M (UTC%z)")


def _slot(action: dict[str, Any], name: str) -> str:
    slot, zone = action[name], action.get("time_zone") or ""
    return f"{_local(slot['start'], zone)} to {_local(slot['end'], zone)}"


def visible(text: str, *, lines: bool = False) -> tuple[str, int]:
    """*text* with every control, invisible or formatting character escaped (ESC and the rest
    of C0/C1, bidirectional overrides and isolates, zero-width and line/paragraph separators,
    carriage returns, tabs), and how many there were.  With *lines* (a draft's body), newlines
    are its layout and stay."""
    out, hidden = [], 0
    keep = "\n" if lines else ""
    for ch in text:
        if ch not in keep and unicodedata.category(ch) in _INVISIBLE:
            out.append(f"\\u{{{ord(ch):04x}}}")
            hidden += 1
        elif (
            ch == "\\"
        ):  # so that a typed "\u{200b}" never reads as an escaped character
            out.append("\\\\")
        else:
            out.append(ch)
    return "".join(out), hidden


def _say(text: str = "", *, err: bool = False) -> None:
    """Every line this command prints goes through here (independent audit V8): what reaches
    the operator's terminal is visible text, whatever the executor, the ledger or a customer
    put in a field.  A line never carries a newline of its own, so nothing can forge one."""
    (sys.stderr if err else sys.stdout).write(visible(text)[0] + "\n")


def _show_asked(rv: dict[str, Any]) -> None:
    """A clarification's ledger view: the customer and each appointment it names, now."""
    ctx, action = rv["context"], rv["action"]
    _say(f"Customer    {action['contact_id']}  (verified address now:"
         f" {ctx['recipient'] or 'none single'})")
    _say(f"Answers     their email {action['email']}, recorded on NO appointment: it names"
         " none, and they have more than one")
    for a in ctx["appointments"]:
        mine = "" if a["owner_is_customer"] else "  NOT THIS CUSTOMER'S: cannot be approved"
        _say(f"Asks about  {a['type'] or '-'} {a['commitment_id']}  at {a['start'] or a['date']}"
             f"  ({a['status']}){mine}")
    current = ("unchanged since the proposal" if rv["ledger_current"] else
               f"CHANGED since the proposal ({rv.get('source_drift')}): cannot be approved")
    _say(f"Ledger      {current}")
    _say("            approving sends this question only; it records nothing on any"
         " appointment and moves nothing")


def _show_context(rv: dict[str, Any]) -> None:
    ctx, action = rv["context"], rv["action"]
    if ctx is not None and ctx.get("clarify"):
        return _show_asked(rv)
    if ctx is None:
        why = rv.get("ledger_error") or "the commitment is no longer in the ledger"
        _say(f"Ledger      {why}: cannot be approved")
        return
    move = f"{ctx['in_force'] or '-'} → {ctx['requested'] or '-'}"
    if ctx["requested_start"]:
        move += f" (start {ctx['requested_start']})"
    _say(f"Customer    {ctx['customer']}")
    _say(
        f"Commitment  {ctx['commitment']} ({ctx['type']})  id {action['commitment_id']}"
    )
    if ctx["pending_reschedule"]:
        _say(
            f"Reschedule  {ctx['requested_by']} asked to move {move}"
            f"  (asked {ctx['requested_at'] or '-'}; status {ctx['status']})"
        )
    elif ctx.get("completed"):
        done = ctx["completed"]
        _say(
            f"Reschedule  DONE: the customer asked for {done['requested']}"
            f" (asked {done['asked_at']}); the business moved it in Calendar,"
            f" ledger version {done['version']} ({done['made_at']}); status {ctx['status']}"
        )
    else:
        _say(f"Reschedule  NONE PENDING NOW (status {ctx['status']})")
    current = (
        "unchanged since the proposal"
        if rv["ledger_current"]
        else "CHANGED since the proposal: cannot be approved"
    )
    _say(
        f"Ledger      version {ctx['latest_version']}"
        f" (latest confirmed {ctx['confirmed_version']}); {current}"
    )
    if not _is_move(action) and ctx["recipient"] != action["recipient"]:
        now = ctx["recipient"] or "no single verified address"
        _say(
            f"Address     the customer's verified address is now {now}: cannot be approved"
        )
    if rv.get("source_drift"):
        _say(
            f"Source      the customer's email this answers: {rv['source_drift']}:"
            " cannot be approved"
        )


def _show_header(rv: dict[str, Any]) -> None:
    _say(
        f"Request     {rv['request_id']}  state {rv['state']}  proposed {rv['created_at']}"
    )
    if rv.get("result"):
        _say(f"Outcome     {rv['result']}")
    _show_remote(rv)
    _show_evidence(rv)
    _say(f"Business    {rv['action']['business_id']}")
    _show_context(rv)
    _say()


def _show_hash(rv: dict[str, Any]) -> None:
    _say()
    if rv.get("approval_hash"):
        _say(f"Approval    {rv['approval_hash']}")
        _say(
            "            one decision for the move and the reply, bound to both actions"
        )
        return
    _say(f"Action hash {rv['action_hash']}")
    _say(
        "            an approval binds to exactly these bytes; any other revision needs its own"
    )


def _show_reply(action: dict[str, Any]) -> None:
    recipient, subject, body = action["recipient"], action["subject"], action["body"]
    hidden = sum(
        visible(text, lines=lines)[1]
        for text, lines in ((recipient, False), (subject, False), (body, True))
    )
    _say(f"To          {recipient}")
    _say(f"Subject     {subject}")
    _say(f"Thread      {_thread(action)}")
    _say("Body        (every line, verbatim, between the bars)")
    for line in body.split("\n"):
        _say(f"  | {line}")
    if hidden:
        _say(
            f"WARNING     {hidden} invisible or formatting character(s), shown escaped above"
        )


def _show_confirmation(rv: dict[str, Any]) -> None:
    linked = rv["confirmation"]
    _say()
    _say(f"THEN, SENT TO THE CUSTOMER ({linked['request_id']}, {linked['state']}):")
    _say(
        f"  {SEND_OPERATION}: sent by Olo only once the move is made and the ledger shows it"
        f" (at {linked['action']['slot']['start']}); never if the move fails."
    )
    _show_reply(linked["action"])


def _show_move(rv: dict[str, Any]) -> None:
    action = rv["action"]
    _say(RESCHEDULE_BANNER if rv.get("confirmation") else MOVE_BANNER)
    _say(
        f"  {MOVE_OPERATION}: moves one event in the business's Calendar, start and end only."
        " Google emails no one about it; the customer hears from the reply you approve."
    )
    _say()
    _show_header(rv)
    zone = action.get("time_zone") or "none recorded (the offsets below are kept)"
    _say(f"Calendar    {action['calendar_id']}")
    _say(f"Event       {action['event_id']}")
    _say(f"Time zone   {zone}")
    _say(f"From        {_slot(action, 'from')}  (where the event must still be)")
    _say(f"To          {_slot(action, 'to')}")
    if action.get("clear"):
        _say(f"Kept clear  {_slot(action, 'clear')}  (Olo chose the slot in the period the"
             " customer asked for; this span must still be free when the move is made)")
    _show_availability(rv)
    if rv.get("confirmation"):
        _show_confirmation(rv)
    _show_agent(rv)
    _show_hash(rv)


def _show_verdict(critic: dict[str, Any]) -> None:
    if not critic.get("ran"):
        _say(f"  Second reading  DID NOT RUN: {critic.get('why') or 'unavailable'}")
    elif critic.get("contradiction"):
        _say(f"  Second reading  CONTRADICTS the customer's words"
             f" {visible(critic.get('customer_words') or '')[0]!r}:"
             f" {visible(critic.get('why') or '')[0]}  CHECK BEFORE APPROVING")
    else:
        _say(f"  Second reading  no contradiction found: {visible(critic.get('why') or '')[0]}")


def _show_basis(note: dict[str, Any]) -> None:
    for item in note.get("basis") or []:
        cited = (f"their words {visible(str(item.get('quote')))[0]!r}" if "quote" in item
                 else f"rule {item.get('key')}" if "key" in item
                 else f"memory {item.get('memory')}")
        _say(f"  Basis           {visible(str(item.get('claim')))[0]}  ({cited})")
    for line in visible(str(note.get("rationale") or ""), lines=True)[0].split("\n"):
        _say(f"  Rationale       {line}")
    for n, label in enumerate(note.get("offers") or [], 1):
        _say(f"  Offer {n}         {label}  (not held: Olo searches again when they answer)")


def _show_agent(rv: dict[str, Any]) -> None:
    """The agent's reading beside the proposal: the customer's email as the ledger holds it, the
    agent's basis and rationale, and the second reading.  None of it is approved."""
    agent = rv.get("agent")
    if not agent:
        return
    note, email = agent.get("note") or {}, agent.get("customer_email")
    _say()
    _say("WHY THE AGENT PROPOSES IT (not approved; the approval binds to the actions above):")
    if email:
        _say(f"  Customer wrote  (from the ledger, sent {email.get('sent_at') or '-'};"
             " their words, verbatim)")
        for line in visible(str(email.get("text") or ""), lines=True)[0].split("\n"):
            _say(f"    > {line}")
    else:
        _say("  Customer wrote  the ledger holds no readable email for this request now")
    if "unreadable" in note:
        _say("  Note            UNREADABLE (shown as recorded):")
        _say(f"    {visible(str(note['unreadable']))[0]}")
        return
    _show_basis(note)
    _show_verdict(note.get("critic") or {})


def _show_availability(rv: dict[str, Any]) -> None:
    seen = rv.get("availability") or {"found": "not checked", "checked_at": None}
    when = f" (Calendar, {seen['checked_at']})" if seen["checked_at"] else ""
    flag = "" if seen["found"] == "free" else "  CHECK BEFORE APPROVING"
    _say(f"Slot        {seen['found']}{when}{flag}")
    _say("            the move is refused at execution if the slot is not free then")


def show(rv: dict[str, Any]) -> None:
    action = rv["action"]
    if _is_move(action):
        return _show_move(rv)
    if action.get("operation") == SEND_OPERATION and not action.get("after"):
        _say(REPLY_BANNER)
        _say(
            f"  {SEND_OPERATION}: once approved, Olo sends exactly the bytes below, once, in"
            " the customer's own thread. Nothing is moved; nothing else is sent."
        )
    elif action.get("operation") == SEND_OPERATION:
        _say(SEND_BANNER)
        _say(
            f"  {SEND_OPERATION}: sent once its move {action['after']} is made and the ledger"
            " shows it."
        )
        if rv.get("waiting"):
            _say(f"  Waiting: {rv['waiting']}")
    else:
        _say(BANNER)
        _say(
            f"  {OPERATION}: an unsent draft in the business's mailbox. Nothing is sent to"
            " anyone."
        )
    _say()
    _show_header(rv)
    _show_reply(action)
    _show_agent(rv)
    _show_hash(rv)


def _thread(action: dict[str, Any]) -> str:
    reply = action.get("reply")
    if not reply:  # recorded before replies were bound to the customer's email
        return action["thread_id"] or "(new thread)"
    if reply["mode"] == "new_thread":
        return f"(new thread: {reply['why']})"
    return (
        f"Gmail thread {reply['thread_id']}, in reply to the customer's message"
        f" {reply['message_id']} {reply['in_reply_to']} (mailbox source {reply['source']})"
    )


def _show_remote(rv: dict[str, Any]) -> None:
    remote = rv.get("remote")
    if remote and remote["outcome"] not in ("none", "created"):
        _say(f"Remote      {remote['outcome'].upper()}: {remote['detail']}")
    elif remote and remote["outcome"] == "created" and not remote.get("verified"):
        _say(f"Remote      draft {remote['draft_id']} exists: {remote['detail']}")
    for d in rv.get("earlier_drafts") or ():
        _say(f"WARNING     {_earlier(d, _noun(rv['action']))}")
    if rv.get("earlier_unknown"):
        _say(
            "            check the mailbox's drafts before approving another: an earlier"
            f" request's outcome was unknown ({', '.join(rv['earlier_unknown'])})"
        )


def _earlier(d: dict[str, Any], noun: str = "draft") -> str:
    """One earlier request of the same operation for the same commitment, as the operator
    needs to weigh it."""
    if noun == "move":
        return _earlier_move(d)
    ledger = (
        "for the same ledger state"
        if d.get("same_ledger")
        else "for an earlier state of the ledger"
    )
    if d["outcome"] == "created" and d.get("verified"):
        what = f"made draft {d['draft_id']} (verified)"
    elif d["outcome"] == "created":
        what = f"made draft {d['draft_id']}, not verified as approved now"
    elif d["outcome"] == "unknown":
        what = "may have made a draft (not known)"
    else:
        what = "is approved or being executed"
    return f"{d['request_id']} ({d['state']}) {what}, {ledger}"


def _earlier_move(d: dict[str, Any]) -> str:
    ledger = (
        "for the same ledger state"
        if d.get("same_ledger")
        else "for an earlier state of the ledger"
    )
    what = {
        "created": "moved the event",
        "unknown": "may have moved the event (not known)",
    }.get(d["outcome"], "is approved or being executed")
    return f"{d['request_id']} ({d['state']}) {what}, {ledger}"


def _passphrase(prompt: str) -> str:
    """Read a passphrase from the controlling terminal only."""
    if not sys.stdin.isatty():
        raise Refused(
            "no_terminal",
            "operator passphrases are read from an interactive terminal only",
        )
    return getpass.getpass(prompt)


def _decide(rv: dict[str, Any], operator: str, question: str, word: str) -> str:
    """The operator's explicit decision, typed on the controlling terminal: the passphrase,
    or, for an operator authenticated by its OS user, *word* (sent as no passphrase)."""
    if rv.get("operator_auth", {}).get(operator) != "os":
        return _passphrase(f"{question} Passphrase for operator {operator}: ")
    if not sys.stdin.isatty():
        raise Refused(
            "no_terminal",
            "operator decisions are typed on an interactive terminal only",
        )
    if (
        input(f"{question} Type {word} to confirm as operator {operator}: ").strip()
        != word
    ):
        raise Refused("not_confirmed", f"{word} was not typed; nothing was decided")
    return ""


def _fail(code: str, message: str, status: int = 1) -> NoReturn:
    _say(f"olo-operator: {code.upper().replace('_', ' ')}: {message}", err=True)
    raise SystemExit(status)


def report_execution(reply: dict[str, Any]) -> None:
    if reply["draft_id"].startswith("gcal:"):  # the Calendar writer's result: the event
        again = " (already moved; nothing new was done)" if reply["duplicate"] else ""
        found = (
            " (found moved after an interrupted execution)"
            if reply.get("recovered")
            else ""
        )
        _say(f"Event moved, no email sent: {reply['draft_id']}{again}{found}")
        return
    if reply.get("operation") == SEND_OPERATION:
        how = (
            " (found sent after an interrupted send)" if reply.get("recovered") else ""
        )
        _say(f"Reply sent to the customer: {reply['draft_id']}{how}")
        return
    if reply["duplicate"]:
        _say(
            f"Already executed: draft {reply['draft_id']} exists; nothing new was written."
        )
    elif reply.get("recovered"):
        _say(
            f"Recovered: draft {reply['draft_id']} had been created (not sent) by an interrupted"
            " execution; it was checked and recorded, and nothing new was written."
        )
    else:
        _say(f"Draft created (not sent): {reply['draft_id']}")


def _pending(s: Session, args: argparse.Namespace) -> None:
    rows = s.call({"op": "pending"})["requests"]
    _say(f"Open requests for {s.business_id}: {len(rows)}")
    for r in rows:
        a = r["action"]
        ledger = "" if r["ledger_current"] else "  LEDGER CHANGED"
        if _is_move(a):
            _say(
                f"  {r['request_id']}  {r['state']:<8}  {r['created_at']}  MOVE event"
                f" {a['event_id']}  commitment {a['commitment_id']}"
                f"  to {_slot(a, 'to')}{ledger}{_slot_flag(r)}"
                + (f"  THEN SEND {a['confirmation']}" if a.get("confirmation") else "")
            )
            continue
        sends = (
            (f"SEND after {a['after']}  " if a.get("after") else "SEND  ")
            if a.get("operation") == SEND_OPERATION else ""
        )
        about = (f"commitment {a['commitment_id']}" if a.get("commitment_id")
                 else f"asks which appointment, email {a.get('email', '')}")
        _say(
            f"  {r['request_id']}  {r['state']:<8}  {r['created_at']}  {sends}to {a['recipient']}"
            f"  {about}"
            f"  subject “{a['subject']}”{ledger}"
        )
    if rows:
        _say("Inspect one with: olo-operator inspect <request id>")


def _slot_flag(r: dict[str, Any]) -> str:
    found = (r.get("availability") or {}).get("found", "not checked")
    if found == "free":
        return ""
    unread = ("unknown", "not checked")
    return f"  SLOT {next((w for w in unread if found.startswith(w)), 'busy').upper()}"


def _inspect(s: Session, args: argparse.Namespace) -> None:
    show(s.review(args.request_id))


def _status(s: Session, args: argparse.Namespace) -> None:
    rv = s.review(args.request_id)
    _say(f"{rv['request_id']}  state {rv['state']}")
    for key in ("approved_by", "approved_at", "expires_at", "result"):
        if rv.get(key):
            _say(f"  {key.replace('_', ' ')}: {rv[key]}")
    note = _STATE_NOTES.get(rv["state"])
    if note:
        _say(f"  {note.format(*[rv['request_id']] * 2)}")
    _show_remote(rv)
    _show_evidence(rv)
    _say("History")
    for e in rv["history"]:
        who = f" by {e['actor']}" if e["actor"] else ""
        detail = f": {e['detail']}" if e["detail"] else ""
        _say(f"  {e['at']}  {e['event']}{who}{detail}")


def _approve(s: Session, args: argparse.Namespace) -> None:
    rv = s.review(args.request_id)
    show(rv)
    _say()
    approvable(rv)
    passphrase = _decide(
        rv,
        args.operator,
        f"Approve this {_noun(rv['action'])} exactly as shown?",
        "approve",
    )
    approved = s.call(
        {
            "op": "approve",
            "request_id": rv["request_id"],
            "action_hash": rv.get("approval_hash") or rv["action_hash"],
            "operator": args.operator,
            "passphrase": passphrase,
        }
    )
    _say(f"Approved by {args.operator}; the approval expires {approved['expires_at']}.")
    if approved.get("confirmation"):
        _say(
            f"The reply {approved['confirmation']} is sent once the move is made and the"
            f" ledger shows it, until {approved['confirmation_expires_at']}."
        )
    try:
        reply = s.call({"op": "execute", "request_id": rv["request_id"]})
    except Refused as exc:
        _fail(exc.code, f"approved, but the draft is not recorded as created: {exc}")
    except ExecutorUnavailable as exc:
        _fail(
            "executor_unavailable",
            f"approved, but the executor's answer was not received: {exc}."
            f" `olo-operator status {rv['request_id']}` shows what it recorded;"
            f" `olo-operator execute {rv['request_id']}` first checks for a draft already"
            " created and never writes a second one.",
            status=3,
        )
    report_execution(reply)


def _execute(s: Session, args: argparse.Namespace) -> None:
    report_execution(s.call({"op": "execute", "request_id": args.request_id}))


_EVIDENCE = {
    "valid": "the approved draft, complete and exactly as approved",
    "absent": "no draft under this request",
    "invalid": "something that is not this request's approved draft",
    "gone": "the draft Gmail made for this request is no longer in Drafts (sent, deleted"
    " or replaced in Gmail)",
    "unknown": "could not be read",
}


_MOVE_EVIDENCE = {
    "valid": "the event is at the approved new slot (moved)",
    "absent": "the event is still at the approved from slot (not moved)",
    "invalid": "the event is neither where it was nor where it was to go, or cannot be moved",
    "gone": "the event no longer exists in Calendar",
    "unknown": "could not be read",
}
_WHERE = {"gmail": "Gmail", "gcal": "Calendar"}


def _show_evidence(rv: dict[str, Any]) -> None:
    ev = rv.get("evidence")
    if ev:
        why = f" ({ev['why']})" if ev.get("why") else ""
        where = _WHERE.get(ev.get("writer", ""), "Outbox")
        seen = f"; last looked at {ev['at']}" if ev.get("at") else ""
        known = _MOVE_EVIDENCE if ev.get("writer") == "gcal" else _EVIDENCE
        found = known.get(ev["outbox"], ev["outbox"])
        if ev.get("writer") == "gmail" and ev["outbox"] == "absent":
            found = (
                "no draft of this request found (which does not prove none was made)"
            )
        _say(f"{where:<12}{found}{why}{seen}")


def _reconcile(s: Session, args: argparse.Namespace) -> None:
    """Record what the writer verifies for a request whose outcome was undetermined."""
    rv = s.review(args.request_id)
    show(rv)
    _say()
    if rv["state"] not in ("reconciliation_required", "closed_unresolved"):
        raise Refused(
            "not_unresolved",
            f"{rv['request_id']} is not awaiting reconciliation (state {rv['state']})",
        )
    passphrase = _decide(
        rv, args.operator, "Record what the writer verifies?", "reconcile"
    )
    reply = s.call(
        {
            "op": "reconcile",
            "request_id": rv["request_id"],
            "operator": args.operator,
            "passphrase": passphrase,
        }
    )
    if reply["state"] == "executed":
        _say(
            f"Recorded executed: draft {reply['draft_id']} is the approved draft, verified."
        )
    else:
        _say(
            "Recorded refused: no draft exists for this request in the outbox. The approval"
            " does not carry over; a new proposal is needed."
        )


def _reconcile_sent(s: Session, args: argparse.Namespace) -> None:
    """Record a confirming reply as sent from the mailbox's Sent folder (never a send)."""
    rv = s.review(args.request_id)
    show(rv)
    _say()
    passphrase = _decide(
        rv,
        args.operator,
        f"Record it sent as message {args.message} in thread {args.thread}, as seen in Sent?",
        "reconcile",
    )
    reply = s.call(
        {
            "op": "reconcile_sent",
            "request_id": rv["request_id"],
            "operator": args.operator,
            "passphrase": passphrase,
            "message_id": args.message,
            "thread_id": args.thread,
            "reason": args.reason,
        }
    )
    _say(f"Recorded executed: {reply['draft_id']} is the reply sent for this request.")


def _close(s: Session, args: argparse.Namespace) -> None:
    """End a request whose outcome cannot be settled, recording that a draft may exist."""
    rv = s.review(args.request_id)
    show(rv)
    _say()
    if rv["state"] != "reconciliation_required":
        raise Refused(
            "not_unresolved",
            f"{rv['request_id']} is not awaiting reconciliation (state {rv['state']})",
        )
    passphrase = _decide(
        rv,
        args.operator,
        "Close this request without knowing whether its draft exists?",
        "close",
    )
    closed = s.call(
        {
            "op": "close",
            "request_id": rv["request_id"],
            "operator": args.operator,
            "passphrase": passphrase,
            "reason": args.reason,
        }
    )
    _say(
        f"Closed by {args.operator} as closed_unresolved: {closed['result']}. No new draft"
        " for this commitment is made while the ledger stands as it is; `olo-operator"
        " reconcile` still records the approved draft if it is found."
    )


def _reject(s: Session, args: argparse.Namespace) -> None:
    rv = s.review(args.request_id)
    show(rv)
    _say()
    passphrase = _decide(rv, args.operator, "Reject this draft?", "reject")
    s.call(
        {
            "op": "reject",
            "request_id": args.request_id,
            "operator": args.operator,
            "passphrase": passphrase,
            "reason": args.reason,
        }
    )
    _say(
        f"Rejected by {args.operator}: {args.request_id} can no longer be approved or executed."
    )


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="olo-operator",
        description="Review, approve or reject draft replies (created, never sent).",
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pending", help="List open draft requests").set_defaults(fn=_pending)
    for name, fn, text in (
        ("inspect", _inspect, "Show a request's complete draft and ledger context"),
        ("status", _status, "Show a request's state, outcome and history"),
        (
            "execute",
            _execute,
            "Retry an approved request (an existing draft is recorded)",
        ),
    ):
        sp = sub.add_parser(name, help=text)
        sp.add_argument("request_id")
        sp.set_defaults(fn=fn)
    ap = sub.add_parser(
        "approve", help="Approve a draft exactly as shown (passphrase prompted)"
    )
    ap.add_argument("request_id")
    ap.add_argument("--operator", required=True)
    ap.set_defaults(fn=_approve)
    rj = sub.add_parser("reject", help="Reject a draft (passphrase prompted)")
    rj.add_argument("request_id")
    rj.add_argument("--operator", required=True)
    rj.add_argument("--reason", required=True)
    rj.set_defaults(fn=_reject)
    rc = sub.add_parser(
        "reconcile",
        help="Record what the writer verifies for an undetermined request (passphrase prompted)",
    )
    rc.add_argument("request_id")
    rc.add_argument("--operator", required=True)
    rc.set_defaults(fn=_reconcile)
    rs = sub.add_parser(
        "reconcile-sent",
        help="Record a confirming reply sent, as seen in the mailbox's Sent folder",
    )
    rs.add_argument("request_id")
    rs.add_argument("--operator", required=True)
    rs.add_argument("--message", required=True, help="the Gmail message id in Sent")
    rs.add_argument("--thread", required=True, help="its Gmail thread id")
    rs.add_argument("--reason", required=True, help="how it was verified")
    rs.set_defaults(fn=_reconcile_sent)
    cl = sub.add_parser(
        "close",
        help="End an unsettled request without asserting its outcome (passphrase prompted)",
    )
    cl.add_argument("request_id")
    cl.add_argument("--operator", required=True)
    cl.add_argument("--reason", required=True)
    cl.set_defaults(fn=_close)
    return p


def main(argv: Optional[list[str]] = None) -> int:
    """``<operator socket> <business id> <command> ...`` (the first two fixed by the launcher)."""
    args = list(argv if argv is not None else sys.argv[1:])
    if len(args) < 2:
        _say("usage: olo-operator is installed by olo.executor.install", err=True)
        return 2
    session = Session(Path(args[0]), args[1])
    parsed = _parser().parse_args(args[2:])
    try:
        parsed.fn(session, parsed)
    except Refused as exc:
        _fail(exc.code, str(exc))
    except ExecutorUnavailable as exc:
        _fail(
            "executor_unavailable",
            f"{exc}. Nothing was decided or written by this command.",
            status=3,
        )
    return 0
