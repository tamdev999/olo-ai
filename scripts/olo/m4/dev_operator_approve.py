"""Approve one action as the delegated development operator ``dev-operator``.

Development only, on the ``accept`` test executor (EXTRACTION_ACTIVATION.md §7.8, §7.11).
``dev_operator_approve.sh`` runs this as root-installed code under ``olo-dev-op``,
the OS user ``dev-operator`` is enrolled for (``enroll ... --os-auth --delegated
--may=gmail.draft --may=calendar.move --may=gmail.send``), after checking that the
executor is configured as a test executor.  With the Gmail writer a draft is created
in the business's mailbox and never sent; with the Calendar writer an event is moved
and no one is emailed; a reschedule (ACTION_BOUNDARY.md §11) is approved in one
decision over both halves, the move is made, and the executor itself sends the
confirming reply once the ledger shows the move.  The executor refuses each unless
dev-operator holds its grant (``gmail.draft``, ``calendar.move``, ``gmail.send``)
there, which a delegated operator does on a test executor only.

It is an operator client like ``olo-operator`` and uses its code, from the
executor's root-owned release.  The executor decides as it does for any
operator: the peer uid and the operator's binding to it, the exact action
hash, the ledger now, conflicts, at most one write, and ``approved`` recorded
by ``dev-operator``.  ``olo-operator`` asks a person to type the decision; a
delegated operator's decision is this command, run for one request id.

Prints the request as reviewed, then the result.  Exit 0 done, 1 refused,
2 usage, 3 executor unavailable.
"""

from __future__ import annotations

import os
import pwd
import re
import sys
from pathlib import Path

CODE = "/var/lib/olo/accept/exec/code"
SOCKET = Path("/var/lib/olo/accept/exec/op/operator.sock")
BUSINESS, OPERATOR, LOGIN = "accept", "dev-operator", "olo-dev-op"


def main(argv: list[str]) -> int:
    if len(argv) != 1 or not re.fullmatch(r"req_[0-9a-f]{32}", argv[0]):
        print("usage: dev_operator_approve.py <request id>", file=sys.stderr)
        return 2
    if pwd.getpwuid(os.getuid()).pw_name != LOGIN:
        print(f"dev-operator: run as {LOGIN} only", file=sys.stderr)
        return 2
    sys.path.insert(0, CODE)
    from olo.executor.client import ExecutorUnavailable
    from olo.executor.operator import (
        Refused,
        Session,
        approvable,
        report_execution,
        show,
    )

    session, request_id = Session(SOCKET, BUSINESS), argv[0]
    try:
        reviewed = session.review(request_id)
        show(reviewed)
        approvable(reviewed)
        approved = session.call({
            "op": "approve",
            "request_id": request_id,
            "action_hash": reviewed.get("approval_hash") or reviewed["action_hash"],
            "operator": OPERATOR,
            "passphrase": "",
        })
        print(f"\nApproved by {OPERATOR}; the approval expires {approved['expires_at']}.")
        if approved.get("confirmation"):
            print(
                f"The reply {approved['confirmation']} is sent by the executor once the move"
                f" is made and the ledger shows it, until {approved['confirmation_expires_at']}."
            )
        done = session.call({"op": "execute", "request_id": request_id})
    except Refused as exc:
        print(f"dev-operator: {exc.code.upper().replace('_', ' ')}: {exc}", file=sys.stderr)
        return 1
    except ExecutorUnavailable as exc:
        print(f"dev-operator: EXECUTOR UNAVAILABLE: {exc}", file=sys.stderr)
        return 3
    report_execution(done)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
