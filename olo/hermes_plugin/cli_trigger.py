"""`hermes olo agent-trigger status` — the agent trigger's record (olo.agent_trigger).

    status [--limit N]             the items considered, newest first, and what came of them

Nothing starts the business agent in this phase: the appointment routing and its cron job were
removed, and the work-item trigger that replaces them comes later.  The record of earlier
turns stays readable.

No side effects at import time.
"""

from __future__ import annotations

import argparse

__all__ = ["register"]


def _cmd_status(args: argparse.Namespace) -> None:
    from olo import agent_trigger

    store = agent_trigger.connect_store(agent_trigger.store_path())
    try:
        since = agent_trigger.enabled_at(store)
        counts = dict(
            store.execute("SELECT state, COUNT(*) FROM triggers GROUP BY state")
        )
        rows = store.execute(
            "SELECT * FROM triggers ORDER BY created_at DESC, key LIMIT ?",
            (args.limit,),
        ).fetchall()
    finally:
        store.close()
    print(f"Enabled from: {since or 'not enabled'}")
    print(
        "Items: "
        + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none")
    )
    waiting = sum(counts.get(s, 0) for s in agent_trigger.REVIEW)
    print(f"Waiting for a person: {waiting}")
    for r in rows:
        extra = f"  session {r['session_id']}" if r["session_id"] else ""
        print(f"  {r['created_at']}  {r['state']:<11}  {r['key']}{extra}")
        if r["reason"]:
            print(f"      {r['reason']}")


def register(subs) -> None:
    """Add `hermes olo agent-trigger status` to the `olo` sub-parsers."""
    p = subs.add_parser("agent-trigger", help="The business agent trigger's record")
    t = p.add_subparsers(dest="trigger_cmd")
    st = t.add_parser("status", help="The items considered and what came of them")
    st.add_argument("--limit", type=int, default=20)
    st.set_defaults(func=_cmd_status)
