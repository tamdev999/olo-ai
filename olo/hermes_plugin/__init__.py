"""Olo AI Hermes plugin — the `hermes olo` CLI and the business-agent guard.

In a business profile (olo.agent_profile) the agent is offered no Olo tool here: setup
restricts the profile's toolsets, and a ``pre_tool_call`` hook blocks any tool outside
``agent_profile.ALLOWED_TOOLS`` at dispatch.
No side effects at import time.
"""
from __future__ import annotations

import logging


def register(ctx) -> None:
    """Register the `hermes olo` CLI command group and the business-agent guard."""
    from olo.agent_profile import business_agent_guard
    from olo.hermes_plugin.cli import setup_parser, handler

    ctx.register_cli_command(
        name="olo",
        help="Olo AI business signal pipeline",
        setup_fn=setup_parser,
        handler_fn=handler,
        description="Olo AI — business signal pipeline and commitment ledger",
    )
    ctx.register_hook("pre_tool_call", business_agent_guard)
    # A toolset a Hermes update added is denied from the next process start on.
    from olo.agent_profile import reapply_if_stale
    try:
        reapply_if_stale()
    except Exception:
        # Raising here would make Hermes dispose of every registration above, the guard
        # included (Neon F3); the profile stays as it was and --check reports it.
        logging.getLogger("olo").exception(
            "olo: could not re-apply the business-agent restriction")
