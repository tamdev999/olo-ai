"""``olo-operator``: the operator's review and decision on a draft, run as an operator's OS user.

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
    olo-operator status ID                       state, outcome and the executor's history

Everything shown comes from the executor over the operator socket, which only
operator uids can reach: the action and its hash from the executor's store,
and the ledger context read by the executor from the ledger now.  Nothing
the business agent's identity can write is displayed or relied on, and no
code it can write runs here.  The action's hash is recomputed here from the
displayed bytes, and the approval names that hash.  Passphrases are read
from the terminal only (never arguments, environment or a pipe) and go to
the executor, which checks them against its own verifier.  Every draft is
created, never sent.

Exit status: 0 done, 1 refused (the reason is printed), 3 executor unavailable.
Stdlib only.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import sys
import unicodedata
from pathlib import Path
from typing import Any, NoReturn, Optional

from olo.executor.client import ExecutorUnavailable, request
from olo.executor.protocol import OPERATION, canonical_json

BANNER = "CREATE GMAIL DRAFT — DO NOT SEND"
_INVISIBLE = {"Cc", "Cf", "Co", "Cn", "Zl", "Zp"}
_FINAL_STATES = ("rejected", "superseded", "executed", "reconciliation_required")
_STATE_NOTES = {
    "claimed": "execution started and its outcome is not recorded: a draft may exist."
    " `olo-operator execute {}` checks the outbox first and never writes a second draft",
    "reconciliation_required": "the outbox holds something that is not this request's"
    " approved draft, or could not be read: inspect the executor's outbox; the executor"
    " will neither write nor adopt a draft for this request",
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
        digest = hashlib.sha256(
            canonical_json(reply["action"]).encode("utf-8")
        ).hexdigest()
        if digest != reply["action_hash"]:
            raise Refused(
                "integrity",
                "the executor's action does not match its own hash; do not approve",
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
    if not rv["ledger_current"]:
        raise Refused(
            "stale",
            "the ledger changed since this draft was proposed; it cannot be approved."
            " A new proposal is needed",
        )


def visible(text: str) -> tuple[str, int]:
    """*text* with every invisible or formatting character escaped, and how many there were."""
    out, hidden = [], 0
    for ch in text:
        if ch not in "\n\t" and unicodedata.category(ch) in _INVISIBLE:
            out.append(f"\\u{{{ord(ch):04x}}}")
            hidden += 1
        else:
            out.append(ch)
    return "".join(out), hidden


def _show_context(rv: dict[str, Any]) -> None:
    ctx, action = rv["context"], rv["action"]
    if ctx is None:
        why = rv.get("ledger_error") or "the commitment is no longer in the ledger"
        print(f"Ledger      {why}: cannot be approved")
        return
    move = f"{ctx['in_force'] or '-'} → {ctx['requested'] or '-'}"
    if ctx["requested_start"]:
        move += f" (start {ctx['requested_start']})"
    print(f"Customer    {ctx['customer']}")
    print(
        f"Commitment  {ctx['commitment']} ({ctx['type']})  id {action['commitment_id']}"
    )
    if ctx["pending_reschedule"]:
        print(
            f"Reschedule  {ctx['requested_by']} asked to move {move}"
            f"  (asked {ctx['requested_at'] or '-'}; status {ctx['status']})"
        )
    else:
        print(f"Reschedule  NONE PENDING NOW (status {ctx['status']})")
    current = (
        "unchanged since the proposal"
        if ctx["basis"] == action["basis"]
        else "CHANGED since the proposal: cannot be approved"
    )
    print(
        f"Ledger      version {ctx['latest_version']}"
        f" (latest confirmed {ctx['confirmed_version']}); {current}"
    )
    if ctx["recipient"] != action["recipient"]:
        now, _ = visible(ctx["recipient"] or "no single verified address")
        print(
            f"Address     the customer's verified address is now {now}: cannot be approved"
        )


def show(rv: dict[str, Any]) -> None:
    action = rv["action"]
    print(BANNER)
    print(
        f"  {OPERATION}: an unsent draft in the business's mailbox. Nothing is sent to anyone."
    )
    print()
    print(
        f"Request     {rv['request_id']}  state {rv['state']}  proposed {rv['created_at']}"
    )
    if rv.get("result"):
        print(f"Outcome     {rv['result']}")
    print(f"Business    {action['business_id']}")
    _show_context(rv)
    print()
    recipient, r_hidden = visible(action["recipient"])
    subject, s_hidden = visible(action["subject"])
    body, b_hidden = visible(action["body"])
    print(f"To          {recipient}")
    print(f"Subject     {subject}")
    print(f"Thread      {action['thread_id'] or '(new thread)'}")
    print("Body        (every line, verbatim, between the bars)")
    for line in body.split("\n"):
        print(f"  | {line}")
    hidden = r_hidden + s_hidden + b_hidden
    if hidden:
        print(
            f"WARNING     {hidden} invisible or formatting character(s), shown escaped above"
        )
    print()
    print(f"Action hash {rv['action_hash']}")
    print(
        "            an approval binds to exactly these bytes; any other revision needs its own"
    )


def _passphrase(prompt: str) -> str:
    """Read a passphrase from the controlling terminal only."""
    if not sys.stdin.isatty():
        raise Refused(
            "no_terminal",
            "operator passphrases are read from an interactive terminal only",
        )
    return getpass.getpass(prompt)


def _fail(code: str, message: str, status: int = 1) -> NoReturn:
    print(f"olo-operator: {code.upper().replace('_', ' ')}: {message}", file=sys.stderr)
    raise SystemExit(status)


def _report_execution(reply: dict[str, Any]) -> None:
    if reply["duplicate"]:
        print(
            f"Already executed: draft {reply['draft_id']} exists; nothing new was written."
        )
    elif reply.get("recovered"):
        print(
            f"Recovered: draft {reply['draft_id']} had been created (not sent) by an interrupted"
            " execution; it was checked and recorded, and nothing new was written."
        )
    else:
        print(f"Draft created (not sent): {reply['draft_id']}")


def _pending(s: Session, args: argparse.Namespace) -> None:
    rows = s.call({"op": "pending"})["requests"]
    print(f"Open draft requests for {s.business_id}: {len(rows)}")
    for r in rows:
        a = r["action"]
        ledger = "" if r["ledger_current"] else "  LEDGER CHANGED"
        recipient, _ = visible(a["recipient"])
        subject, _ = visible(a["subject"])
        print(
            f"  {r['request_id']}  {r['state']:<8}  {r['created_at']}  to {recipient}"
            f"  commitment {a['commitment_id']}"
            f"  subject {json.dumps(subject, ensure_ascii=False)}{ledger}"
        )
    if rows:
        print("Inspect one with: olo-operator inspect <request id>")


def _inspect(s: Session, args: argparse.Namespace) -> None:
    show(s.review(args.request_id))


def _status(s: Session, args: argparse.Namespace) -> None:
    rv = s.review(args.request_id)
    print(f"{rv['request_id']}  state {rv['state']}")
    for key in ("approved_by", "approved_at", "expires_at", "result"):
        if rv.get(key):
            print(f"  {key.replace('_', ' ')}: {rv[key]}")
    note = _STATE_NOTES.get(rv["state"])
    if note:
        print(f"  {note.format(rv['request_id'])}")
    print("History")
    for e in rv["history"]:
        who = f" by {e['actor']}" if e["actor"] else ""
        detail = f": {e['detail']}" if e["detail"] else ""
        print(f"  {e['at']}  {e['event']}{who}{detail}")


def _approve(s: Session, args: argparse.Namespace) -> None:
    rv = s.review(args.request_id)
    show(rv)
    print()
    approvable(rv)
    passphrase = _passphrase(
        f"Approve this draft exactly as shown? Passphrase for operator {args.operator}: "
    )
    approved = s.call(
        {
            "op": "approve",
            "request_id": rv["request_id"],
            "action_hash": rv["action_hash"],
            "operator": args.operator,
            "passphrase": passphrase,
        }
    )
    print(
        f"Approved by {args.operator}; the approval expires {approved['expires_at']}."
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
    _report_execution(reply)


def _execute(s: Session, args: argparse.Namespace) -> None:
    _report_execution(s.call({"op": "execute", "request_id": args.request_id}))


def _reject(s: Session, args: argparse.Namespace) -> None:
    show(s.review(args.request_id))
    print()
    passphrase = _passphrase(
        f"Reject this draft? Passphrase for operator {args.operator}: "
    )
    s.call(
        {
            "op": "reject",
            "request_id": args.request_id,
            "operator": args.operator,
            "passphrase": passphrase,
            "reason": args.reason,
        }
    )
    print(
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
    return p


def main(argv: Optional[list[str]] = None) -> int:
    """``<operator socket> <business id> <command> ...`` (the first two fixed by the launcher)."""
    args = list(argv if argv is not None else sys.argv[1:])
    if len(args) < 2:
        print(
            "usage: olo-operator is installed by olo.executor.install", file=sys.stderr
        )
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
