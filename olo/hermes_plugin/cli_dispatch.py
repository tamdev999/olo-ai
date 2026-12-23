"""`hermes olo dispatch` — one run of the dispatcher (olo.dispatch).

No launcher exists in this phase, so a run lists the work items a preparation turn could be
started on, in order, and claims nothing.  The ledger is only read.

No side effects at import time.
"""
from __future__ import annotations

import argparse
import sys

__all__ = ["register"]


def _cmd_dispatch(args: argparse.Namespace) -> None:
    from olo.actions import ActionRefused, open_ledger
    from olo.dispatch import configured, dispatch
    from olo.store import utc_now
    try:
        settings = configured()
        ledger = open_ledger()
    except (ActionRefused, ValueError) as exc:
        print(f"olo dispatch: {exc}", file=sys.stderr)
        sys.exit(1)
    try:
        run = dispatch(ledger, None, settings, utc_now)
    finally:
        ledger.close()
    print(f"Queued: {len(run.queue)} (nothing is started: this phase has no launcher)")
    for q in run.queue:
        said = "unscored" if q.urgency is None else f"{q.urgency:.2f}"
        print(f"  {q.item} v{q.version}  urgency {said}  opened {q.opened_at}")


def register(subs) -> None:
    """Add `hermes olo dispatch` to the `olo` sub-parsers."""
    subs.add_parser("dispatch", help="List the work items waiting for preparation, in order"
                    ).set_defaults(func=_cmd_dispatch)
