"""`hermes olo actions` — the business agent's profile and its executor (olo.actions, olo.executor).

    connect --socket PATH          record this business's executor (it must answer)
    pending                        requests waiting for a decision or for execution
    status ID                      state, outcome and the executor's history

Run as the business agent's OS user.  Reviewing, approving, rejecting and
executing a draft are not here: they belong to an operator's OS identity,
through the root-owned ``olo-operator`` command installed with the executor
(``olo.executor.operator``; docs/olo/m4/ACTION_BOUNDARY.md).

Exit status: 0 done, 1 refused (the reason is printed), 3 executor unavailable.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import NoReturn

__all__ = ["register"]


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
            _fail("executor_unavailable", f"{exc}.", status=3)

    return run


@_guarded
def _cmd_connect(args: argparse.Namespace) -> None:
    from pathlib import Path

    from olo.actions import connect_executor, open_ledger

    open_requests = connect_executor(open_ledger(), Path(args.socket))
    from olo.actions import executor_operations

    print(f"Executor connected: {args.socket} ({len(open_requests)} open request(s))")
    print(f"  it makes: {', '.join(sorted(executor_operations()))}")


@_guarded
def _cmd_pending(args: argparse.Namespace) -> None:
    from olo.actions import open_ledger, pending

    rows = pending(open_ledger())
    print(f"Open requests: {len(rows)}")
    for r in rows:
        a = r["action"]
        if "to" in a:  # a Calendar move
            print(
                f"  {r['request_id']}  {r['state']:<8}  {r['created_at']}  move event"
                f" {a['event_id']}  commitment {a['commitment_id']}"
                f"  from {a['from']['start']} to {a['to']['start']}"
            )
            continue
        print(
            f"  {r['request_id']}  {r['state']:<8}  {r['created_at']}  to {a['recipient']}"
            f"  commitment {a['commitment_id']}  subject {json.dumps(a['subject'], ensure_ascii=False)}"
        )
    if rows:
        print("An operator reviews and decides with: olo-operator inspect <request id>")


@_guarded
def _cmd_status(args: argparse.Namespace) -> None:
    from olo.actions import open_ledger, status

    req = status(open_ledger(), args.request_id)
    print(f"{req['request_id']}  state {req['state']}")
    for key in ("approved_by", "approved_at", "expires_at", "result"):
        if req.get(key):
            print(f"  {key.replace('_', ' ')}: {req[key]}")
    print("History")
    for e in req["history"]:
        who = f" by {e['actor']}" if e["actor"] else ""
        detail = f": {e['detail']}" if e["detail"] else ""
        print(f"  {e['at']}  {e['event']}{who}{detail}")


def register(subs) -> None:
    """Add `hermes olo actions ...` to the `olo` sub-parsers."""
    p = subs.add_parser(
        "actions",
        help="Connect the business agent to its executor; list draft requests (decisions: olo-operator)",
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
    sp = a.add_parser("status", help="Show a request's state, outcome and history")
    sp.add_argument("request_id")
    sp.set_defaults(func=_cmd_status)
