"""olo/agent_profile.py — the business-agent profile: what a Hermes agent may use where a business's data lives.

A Hermes profile that holds an Olo database (``$HERMES_HOME/olo/olo.db``), or
reads one another OS identity owns (``olo/ledger.json``, written by ``hermes
olo link-ledger``), is a **business profile**.  Its agent answers about customers and commitments, so
it gets exactly Olo's tools (``ALLOWED_TOOLS``: the ledger read and the
proposal of a reply for the operator to approve) and nothing that reads,
writes or runs anything else: no terminal, file, code execution, browser,
delegation, skills, cron scheduling, web, messaging or MCP.  Saved Hermes
memories and session recall are off, so no earlier note or answer reaches a
later session outside the ledger's labels.  Operator and developer work runs
elsewhere: the ``hermes olo`` CLI (not an agent tool, unaffected) in this
profile, and a separate trusted Hermes profile with no Olo database for an
agent with general tools.

Enforcement, in order:

1. ``restrict`` writes supported Hermes configuration into the profile:
   ``agent.disabled_toolsets`` lists every toolset except the allowed ones.
   Every agent entry point (CLI, TUI, gateway, ACP, cron, delegate children,
   the tool-search bridge) subtracts that list at tool granularity, so it
   holds on platforms that have no ``platform_toolsets`` entry.  Memory
   stores, the external memory provider and the background memory/skill
   review are switched off.  ``hermes olo setup`` applies it on every run;
   ``hermes olo agent-profile --apply`` re-applies it (after a Hermes update
   adds toolsets, the denylist is recomputed).
2. ``violations`` measures the effective surface the way sessions resolve it
   (``_get_platform_tools`` then the tool definitions) on every platform
   Hermes knows, plus the memory, provider, review and MCP settings.
   ``hermes olo agent-profile --check`` exits non-zero on any violation;
   ``hermes olo status`` reports it.
3. ``business_agent_guard`` (a ``pre_tool_call`` hook registered by the Olo
   plugin) blocks any other tool at dispatch in a business profile, also on
   paths that skip the offered-tools check.  Hermes runs a failing or hung
   callback as a block, but its own dispatch wrapper fails open
   (docs/olo/SECURITY_REQUIREMENTS.md §2): defence in depth, not the boundary.

None of this isolates credentials from the OS account running Hermes
(SECURITY_REQUIREMENTS §3): it removes the agent's routes to them.
"""

from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

__all__ = [
    "ALLOWED_TOOLS",
    "ALLOWED_TOOLSETS",
    "REQUIRED_TOOLS",
    "apply",
    "business_agent_guard",
    "denied_toolsets",
    "platforms",
    "restrict",
    "surface",
    "violations",
]

#: The business agent's whole tool surface: the deployed agent's five, or (a profile that
#: opts in, olo.context_first.flag) the context-first agent's five, never both at once.
ALLOWED_TOOLSETS = ("olo",)
ALLOWED_TOOLS = frozenset(
    {
        "olo_customer_context",
        "olo_propose_reply",
        "olo_propose_calendar_move",
        "olo_propose_reschedule",
        "olo_reschedule_slot",
        "olo_context",
        "olo_business_rules",
        "olo_recall_memory",
        "olo_find_slots",
        "olo_submit_proposal",
    }
)
#: Offered in every business profile; ``olo_propose_reply`` only once an executor is connected,
#: ``olo_propose_calendar_move`` only when that executor makes Calendar moves, and
#: ``olo_propose_reschedule`` and ``olo_reschedule_slot`` only when it also sends confirming
#: replies.
REQUIRED_TOOLS = frozenset({"olo_customer_context"})

#: Settings that keep earlier sessions' content out of later ones, and the tool one step away.
_SETTINGS = {
    (
        "memory",
        "memory_enabled",
    ): False,  # no MEMORY.md: no memory tool, nothing injected
    ("memory", "user_profile_enabled"): False,  # no USER.md either
    (
        "memory",
        "provider",
    ): "",  # no external memory provider (its recall is unlabelled)
    ("memory", "nudge_interval"): 0,  # no background memory review
    (
        "skills",
        "creation_nudge_interval",
    ): 0,  # no background skill creation from conversations
    # No tool-search bridge: the Olo tool is offered directly, one step from the question.
    ("tools", "tool_search", "enabled"): "off",
}


def platforms() -> list[str]:
    """Every platform a session can run on: the built-ins, each platform bundle
    a plugin registered (``hermes-<platform>``), cron and ACP."""
    from hermes_cli.platforms import PLATFORMS
    from toolsets import get_toolset_names

    bundles = {
        name[len("hermes-") :]
        for name in get_toolset_names()
        if name.startswith("hermes-")
    }
    return sorted(set(PLATFORMS) | bundles | {"cron", "acp"})


def denied_toolsets() -> list[str]:
    """Every toolset Hermes knows, except the allowed ones, platform bundles
    (``hermes-*``, whose tools the rest cover) and any whose tools include an
    allowed tool."""
    from toolsets import get_toolset_names, resolve_toolset

    return sorted(
        name
        for name in get_toolset_names()
        if name not in ALLOWED_TOOLSETS
        and not name.startswith("hermes-")
        and not set(resolve_toolset(name)) & ALLOWED_TOOLS
    )


def _get(config: dict, path: tuple[str, ...]) -> Any:
    node: Any = config
    for key in path:
        node = node.get(key) if isinstance(node, dict) else None
    return node


def restrict(config: dict) -> dict:
    """*config* with the business-agent restriction applied (a new dict)."""
    from agent.skill_utils import parse_config_string_list

    out = copy.deepcopy(config)
    for path, value in _SETTINGS.items():
        node = out
        for key in path[:-1]:
            if not isinstance(node.get(key), dict):
                node[key] = {}
            node = node[key]
        node[path[-1]] = value
    agent = out.get("agent")
    if not isinstance(agent, dict):
        agent = out["agent"] = {}
    kept = [
        n
        for n in parse_config_string_list(agent.get("disabled_toolsets"))
        if n not in ALLOWED_TOOLSETS
    ]
    agent["disabled_toolsets"] = sorted(set(kept) | set(denied_toolsets()))
    return out


def apply() -> list[str]:
    """Write the restriction into this profile's config.yaml, record which toolsets Hermes
    had then (``reapply_if_stale``); return what still violates it."""
    from hermes_cli.config import load_config, save_config
    from olo.paths import private_dir
    from toolsets import get_toolset_names

    save_config(restrict(load_config()))
    _write_record(private_dir("olo_private") / _RECORD, set(get_toolset_names()))
    return violations()


#: Under ``olo_private``: the toolsets Hermes had when the restriction was last applied.
_RECORD = "agent_toolsets.json"


def _read_record(path: Path) -> set[str] | None:
    """The recorded toolset names, or None when there is no record or it cannot be read as
    one (truncated, not a list of names, not a file): then what is new cannot be told."""
    try:
        names = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("olo: unreadable %s (%s): treated as no record", path, exc)
        return None
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        logger.warning(
            "olo: %s is not a list of toolset names: treated as no record", path
        )
        return None
    return set(names)


def _write_record(path: Path, names: set[str]) -> None:
    """Replace the record in one rename, never leaving a partial file (Neon F3)."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(sorted(names)))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def reapply_if_stale() -> list[str]:
    """In a business profile, deny each toolset Hermes gained since the restriction was
    applied; return those.

    The denylist is computed when it is applied, so a toolset a Hermes update adds would be
    offered until it is applied again.  The Olo plugin calls this when it loads, before any
    session reads the configuration it builds its tools from (audit P3: the guard at
    dispatch is an allowlist, but Hermes's dispatch wrapper fails open).  Only new toolsets
    are denied: a change someone made to the saved list stays for ``--check`` to report.

    A profile restricted before the record existed, or never restricted, has none, so what
    is new cannot be told (audit N4): the whole restriction (``restrict``) is applied, then
    the record is written.  So is one whose record cannot be read (Neon F3)."""
    from agent.skill_utils import parse_config_string_list
    from hermes_cli.config import load_config, save_config
    from olo.paths import business_ledger, private_dir
    from toolsets import get_toolset_names

    if business_ledger() is None:
        return []
    known_path = private_dir("olo_private") / _RECORD
    record = _read_record(known_path)
    recorded = record is not None
    if record is not None:
        known = record
        if not [n for n in denied_toolsets() if n not in known]:
            return []
    config = load_config()
    agent = config.setdefault("agent", {})
    saved = parse_config_string_list(agent.get("disabled_toolsets"))
    if not recorded:
        known = set(saved)
    new = [n for n in denied_toolsets() if n not in known]
    if not recorded:
        restricted = restrict(config)
        if restricted != config:
            logger.warning(
                "olo: business profile with no record of its restriction: applying it"
            )
            save_config(restricted)
    elif new:
        logger.warning(
            "olo: business profile: denying toolsets added since the"
            " restriction was applied: %s",
            ", ".join(new),
        )
        agent["disabled_toolsets"] = sorted(set(saved) | set(new))
        save_config(config)
    _write_record(known_path, known | set(get_toolset_names()))
    return new


def surface() -> dict[str, frozenset[str]]:
    """The tool names a session on each platform is offered under this profile's saved config
    (sessions read it from disk: the tool-search bridge setting included)."""
    import model_tools
    from agent.skill_utils import parse_config_string_list
    from hermes_cli.config import load_config
    from hermes_cli.tools_config import _get_platform_tools

    config = load_config()
    disabled = (
        parse_config_string_list(_get(config, ("agent", "disabled_toolsets"))) or None
    )
    out: dict[str, frozenset[str]] = {}
    for platform in platforms():
        enabled = sorted(_get_platform_tools(config, platform))
        defs = model_tools.get_tool_definitions(
            enabled_toolsets=enabled, disabled_toolsets=disabled, quiet_mode=True
        )
        out[platform] = frozenset(d["function"]["name"] for d in defs)
    return out


def violations() -> list[str]:
    """What lets this profile's agent past the boundary, or [] when nothing does."""
    from hermes_cli.config import load_config
    from hermes_cli.tools_config import enabled_mcp_server_names

    config = load_config()
    found: list[str] = []
    offered = surface()
    for platform, names in sorted(offered.items()):
        extra = names - ALLOWED_TOOLS
        if extra:
            found.append(f"{platform}: offers {', '.join(sorted(extra))}")
    from olo.context_first import flag

    required = frozenset({"olo_context"}) if flag.enabled() else REQUIRED_TOOLS
    if not required <= offered.get("cli", frozenset()):
        found.append(
            f"cli: {', '.join(sorted(required))} is not offered (is Olo set up in this"
            " profile, its executor connected?)"
        )
    for path, value in _SETTINGS.items():
        actual = _get(config, path)
        if actual != value:
            found.append(f"{'.'.join(path)} is {actual!r}, must be {value!r}")
    servers = sorted(enabled_mcp_server_names(config))
    if servers:
        found.append(f"MCP servers enabled: {', '.join(servers)}")
    quick = config.get("quick_commands")
    shell = sorted(
        n
        for n, c in (quick.items() if isinstance(quick, dict) else ())
        if isinstance(c, dict) and c.get("type") == "exec"
    )
    if shell:  # typed in a chat, they run a shell command
        found.append(f"quick_commands run shell commands: {', '.join(shell)}")
    return found


def business_agent_guard(
    tool_name: str = "", args: Any = None, task_id: str = "", **_kw: Any
):
    """``pre_tool_call`` hook: in a business profile, block every tool but the allowed ones."""
    if tool_name in ALLOWED_TOOLS:
        return None
    from olo.paths import business_ledger

    if business_ledger() is None:
        return None  # not a business profile
    logger.warning("olo business agent: blocked tool %s", tool_name)
    return {
        "action": "block",
        "message": (
            f"{tool_name} is not available to the Olo business agent. This profile holds a "
            "business's data; its agent uses Olo's own tools only: it reads customers and"
            " commitments and proposes replies and Calendar moves for an operator's"
            " approval, nothing else."
        ),
    }
