"""Whether this business-agent profile runs the context-first agent.

``olo.context_first: true`` in the profile's ``config.yaml`` opts in; anything else, the key
absent included, keeps the deployed agent and its phrase reading.  Read when a session builds
its tools and when the trigger starts a turn, so a change applies from the next turn on (a
running session's tools never change: prompt caching).
"""

from __future__ import annotations

__all__ = ["KEY", "enabled"]

KEY = "olo.context_first"


def enabled() -> bool:
    from hermes_cli.config import load_config_readonly

    olo = load_config_readonly().get("olo")
    return isinstance(olo, dict) and olo.get("context_first") is True
