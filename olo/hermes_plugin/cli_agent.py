"""`hermes olo agent-profile`: the business agent's tool surface in this profile (olo.agent_profile).

No side effects at import time.
"""

from __future__ import annotations

import argparse
import sys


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
            f"the agent is offered only {', '.join(sorted(offered))}"
        )
    return found


def _cmd_agent_profile(args: argparse.Namespace) -> None:
    if report(apply=args.apply):
        sys.exit(1)


def register(subs) -> None:
    """Wire `hermes olo agent-profile` onto the `olo` sub-parsers."""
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
