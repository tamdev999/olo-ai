"""`hermes olo agent-profile`: the business agent's tool surface in this profile (olo.agent_profile).
`hermes olo link-ledger PATH`: make this profile the business agent's, reading a ledger another
OS identity owns.

No side effects at import time.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def report(*, apply: bool) -> list[str]:
    """Apply the restriction when *apply*, then print the effective surface; return the violations."""
    from hermes_cli import plugins
    from olo import agent_profile

    plugins.discover_plugins()
    found = agent_profile.apply() if apply else agent_profile.violations()
    if apply:
        print(
            "olo agent-profile: business-agent restriction written to this profile's config.yaml"
        )
    if found:
        print(
            "olo agent-profile: NOT RESTRICTED. The agent in this profile can get past the ledger:"
        )
        for line in found:
            print(f"  {line}")
        print("  Re-apply with: hermes olo agent-profile --apply")
    else:
        offered = agent_profile.surface().get("cli", frozenset())
        print(
            f"olo agent-profile: restricted on {len(agent_profile.platforms())} platforms; "
            f"the agent is offered {', '.join(sorted(offered)) or 'no tools'}"
        )
    return found


def _cmd_agent_profile(args: argparse.Namespace) -> None:
    if report(apply=args.apply):
        sys.exit(1)


def link_ledger(ledger: Path) -> str:
    """Record *ledger* (owned by the ledger owner's identity, readable here through the ledger
    group, writable by no one here) as this profile's business ledger; return its business."""
    import json
    import os
    import sqlite3

    from olo.verified_reply import business_id
    from olo.paths import olo_home

    if not ledger.is_absolute():
        raise SystemExit("olo link-ledger: the ledger path must be absolute")
    home = olo_home()
    if (home / "olo.db").exists():
        raise SystemExit(
            "olo link-ledger: this profile owns a ledger itself; link from the business agent's"
            " own profile"
        )
    if ledger.stat().st_uid == os.geteuid() or os.access(ledger, os.W_OK):
        raise SystemExit(
            f"olo link-ledger: {ledger} is writable by this OS user; the business agent must"
            " read a ledger it cannot write"
        )
    conn = sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        business = business_id(conn)
    finally:
        conn.close()
    tmp = home / "ledger.json.tmp"
    tmp.write_text(json.dumps({"ledger": str(ledger)}), encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(home / "ledger.json")
    return business


def _cmd_link_ledger(args: argparse.Namespace) -> None:
    business = link_ledger(Path(args.ledger))
    print(f"olo link-ledger: this profile reads business {business} from {args.ledger}")
    if report(apply=True):
        sys.exit(1)


def register(subs) -> None:
    """Wire `hermes olo agent-profile` and `hermes olo link-ledger` onto the `olo` sub-parsers."""
    p = subs.add_parser(
        "agent-profile",
        help="Check (or --apply) the business agent's restricted tool surface",
    )
    p.add_argument(
        "--apply",
        action="store_true",
        help="Write the restriction into this profile's config.yaml first",
    )
    p.set_defaults(func=_cmd_agent_profile)
    link = subs.add_parser(
        "link-ledger",
        help="Make this profile the business agent's, reading a ledger another OS user owns",
    )
    link.add_argument("ledger", help="absolute path of the ledger owner's olo.db")
    link.set_defaults(func=_cmd_link_ledger)
