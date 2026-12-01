"""`hermes olo actions` — the operator's side of the approved draft (olo.actions, olo.executor).

    connect --socket PATH          record this business's executor (it must answer)
    pending                        requests waiting for a decision or for execution
    inspect ID                     the complete draft, its ledger context and its action hash
    approve ID --operator NAME     approve exactly what is shown, then create the draft
    reject ID --operator NAME --reason TEXT
    execute ID                     retry an approved request whose draft was not created
    status ID                      state, outcome and the executor's history

Passphrases are read from the terminal only (never arguments, environment or
a pipe) and go to the executor, which checks them against its own verifier.
What is displayed is what is approved: the action's hash is computed here
from the displayed bytes and the executor refuses any other.  Every draft is
created, never sent.

Exit status: 0 done, 1 refused (the reason is printed), 3 executor unavailable.
"""

from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from typing import Any, NoReturn

__all__ = ["register"]

BANNER = "CREATE GMAIL DRAFT — DO NOT SEND"
_INVISIBLE = {"Cc", "Cf", "Co", "Cn", "Zl", "Zp"}


def _visible(text: str) -> tuple[str, int]:
    """*text* with every invisible or formatting character escaped, and how many there were."""
    out, hidden = [], 0
    for ch in text:
        if ch not in "\n\t" and unicodedata.category(ch) in _INVISIBLE:
            out.append(f"\\u{{{ord(ch):04x}}}")
            hidden += 1
        else:
            out.append(ch)
    return "".join(out), hidden


def _fail(code: str, message: str, status: int = 1) -> NoReturn:
    print(f"olo actions: {code.upper().replace('_', ' ')}: {message}", file=sys.stderr)
    raise SystemExit(status)


def _guarded(fn):
    """Report refusals and an unreachable executor plainly, with their exit status."""

    def run(args: argparse.Namespace) -> None:
        from olo.actions import ActionRefused, ExecutorUnavailable

        try:
            fn(args)
        except ActionRefused as exc:
            _fail(exc.code, str(exc))
        except ExecutorUnavailable as exc:
            _fail(
                "executor_unavailable",
                f"{exc}. Nothing was decided or written by this command.",
                status=3,
            )

    return run


def _conn():
    from olo.hermes_plugin.cli_operator import _conn

    return _conn()


def _show_context(ctx: dict[str, Any] | None, action: dict[str, Any]) -> None:
    if ctx is None:
        print(
            "Ledger      the commitment is no longer in the ledger: cannot be approved"
        )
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


def _show(rv) -> None:
    from olo.executor.protocol import OPERATION

    req, action = rv.request, rv.action
    print(BANNER)
    print(
        f"  {OPERATION}: an unsent draft in the business's mailbox. Nothing is sent to anyone."
    )
    print()
    print(
        f"Request     {req['request_id']}  state {req['state']}  proposed {req['created_at']}"
    )
    if req.get("result"):
        print(f"Outcome     {req['result']}")
    print(f"Business    {action['business_id']}")
    _show_context(rv.context, action)
    print()
    recipient, r_hidden = _visible(action["recipient"])
    subject, s_hidden = _visible(action["subject"])
    body, b_hidden = _visible(action["body"])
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
    print(f"Action hash {rv.action_hash}")
    print(
        "            an approval binds to exactly these bytes; any other revision needs its own"
    )


@_guarded
def _cmd_connect(args: argparse.Namespace) -> None:
    from pathlib import Path

    from olo.actions import connect_executor

    open_requests = connect_executor(_conn(), Path(args.socket))
    print(f"Executor connected: {args.socket} ({len(open_requests)} open request(s))")


@_guarded
def _cmd_pending(args: argparse.Namespace) -> None:
    from olo.actions import pending

    rows = pending(_conn())
    print(f"Open draft requests: {len(rows)}")
    for r in rows:
        a = r["action"]
        print(
            f"  {r['request_id']}  {r['state']:<8}  {r['created_at']}  to {a['recipient']}"
            f"  commitment {a['commitment_id']}  subject {json.dumps(a['subject'], ensure_ascii=False)}"
        )
    if rows:
        print("Inspect one with: hermes olo actions inspect <request id>")


@_guarded
def _cmd_inspect(args: argparse.Namespace) -> None:
    from olo.actions import review

    _show(review(_conn(), args.request_id))


@_guarded
def _cmd_status(args: argparse.Namespace) -> None:
    from olo.actions import review

    rv = review(_conn(), args.request_id)
    req = rv.request
    print(f"{req['request_id']}  state {req['state']}")
    for key in ("approved_by", "approved_at", "expires_at", "result"):
        if req.get(key):
            print(f"  {key.replace('_', ' ')}: {req[key]}")
    print("History")
    for e in req["history"]:
        who = f" by {e['actor']}" if e["actor"] else ""
        detail = f": {e['detail']}" if e["detail"] else ""
        print(f"  {e['at']}  {e['event']}{who}{detail}")


def _report_execution(request_id: str, reply: dict[str, Any]) -> None:
    if reply["duplicate"]:
        print(
            f"Already executed: draft {reply['draft_id']} exists; nothing new was written."
        )
    else:
        print(f"Draft created (not sent): {reply['draft_id']}")


@_guarded
def _cmd_approve(args: argparse.Namespace) -> None:
    from olo.actions import (
        ActionRefused,
        ExecutorUnavailable,
        approvable,
        approve,
        execute,
        review,
    )
    from olo.hermes_plugin.cli_operator import _passphrase

    conn = _conn()
    rv = review(conn, args.request_id)
    _show(rv)
    print()
    approvable(rv)
    passphrase = _passphrase(
        f"Approve this draft exactly as shown? Passphrase for operator {args.operator}: "
    )
    approved = approve(conn, rv, args.operator, passphrase)
    print(
        f"Approved by {args.operator}; the approval expires {approved['expires_at']}."
    )
    try:
        reply = execute(conn, args.request_id)
    except ActionRefused as exc:
        _fail(exc.code, f"approved, but no draft was created: {exc}")
    except ExecutorUnavailable as exc:
        _fail(
            "executor_unavailable",
            f"approved, but no draft was created yet: {exc}. Retry with"
            f" `hermes olo actions execute {args.request_id}` before the approval expires.",
            status=3,
        )
    _report_execution(args.request_id, reply)


@_guarded
def _cmd_execute(args: argparse.Namespace) -> None:
    from olo.actions import execute

    _report_execution(args.request_id, execute(_conn(), args.request_id))


@_guarded
def _cmd_reject(args: argparse.Namespace) -> None:
    from olo.actions import reject, review
    from olo.hermes_plugin.cli_operator import _passphrase

    conn = _conn()
    _show(review(conn, args.request_id))
    print()
    passphrase = _passphrase(
        f"Reject this draft? Passphrase for operator {args.operator}: "
    )
    reject(conn, args.request_id, args.operator, passphrase, args.reason)
    print(
        f"Rejected by {args.operator}: {args.request_id} can no longer be approved or executed."
    )


def register(subs) -> None:
    """Add `hermes olo actions ...` to the `olo` sub-parsers."""
    p = subs.add_parser(
        "actions", help="Review, approve or reject draft replies (created, never sent)"
    )
    a = p.add_subparsers(dest="actions_cmd")
    c = a.add_parser("connect", help="Record this business's executor socket")
    c.add_argument(
        "--socket", required=True, help="absolute path of the executor's socket"
    )
    c.set_defaults(func=_cmd_connect)
    a.add_parser("pending", help="List open draft requests").set_defaults(
        func=_cmd_pending
    )
    for name, fn, text in (
        ("inspect", _cmd_inspect, "Show a request's complete draft and ledger context"),
        ("status", _cmd_status, "Show a request's state, outcome and history"),
        ("execute", _cmd_execute, "Retry creating the draft of an approved request"),
    ):
        sp = a.add_parser(name, help=text)
        sp.add_argument("request_id")
        sp.set_defaults(func=fn)
    ap = a.add_parser(
        "approve", help="Approve a draft exactly as shown (passphrase prompted)"
    )
    ap.add_argument("request_id")
    ap.add_argument("--operator", required=True)
    ap.set_defaults(func=_cmd_approve)
    rj = a.add_parser("reject", help="Reject a draft (passphrase prompted)")
    rj.add_argument("request_id")
    rj.add_argument("--operator", required=True)
    rj.add_argument("--reason", required=True)
    rj.set_defaults(func=_cmd_reject)
