"""Olo AI Hermes plugin — the `hermes olo` CLI and the business agent's tools (toolset ``olo``).

``olo_customer_context`` reads the authoritative customer brief
(olo.agent_context); it never acts.  Available when the active profile has an
Olo database.  ``olo_propose_reply`` submits a reply to a customer's pending
reschedule for the operator's approval (olo.actions.propose); it creates and
sends nothing, and the recipient comes from the ledger.  Available once an
executor is connected (``hermes olo actions connect``).  ``olo_propose_calendar_move``
proposes moving the commitment's Calendar event to the slot the customer asked
for (olo.actions.propose_move); nothing moves until an operator approves it.
``olo_reschedule_slot`` reads which slot Olo would choose for a customer who asked
for a period instead of a date (read-only).
Available only when the connected executor makes moves.  In a business profile
these are the agent's only tools (olo.agent_profile): setup restricts the
profile's toolsets, and a ``pre_tool_call`` hook blocks any other tool at
dispatch.  A profile that opts in to the context-first agent
(``olo.context_first: true``, olo.context_first.flag) is offered its five tools
(olo.context_first.tools) instead of these, never both: one reader of the
customer's words.
No side effects at import time.
"""
from __future__ import annotations

import json
import logging

from olo.executor.protocol import RESCHEDULE_EFFECTS

TOOL_NAME = "olo_customer_context"

TOOL_SCHEMA = {
    "name": TOOL_NAME,
    "description": (
        "Read Olo's authoritative business context for one customer: the commitment ledger's "
        "current commitments (status, confirmed date and start time, pending customer requests, "
        "superseded dates), accepted recurring meetings with their occurrences in the horizon, "
        "the slots in force and same-slot warnings, events awaiting an operator, and labelled "
        "supporting memories. "
        "Read-only: it never contacts the customer or changes anything."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "customer": {
                "type": "string",
                "description": "The customer's contact id (cid_...), email address, or phone "
                               "number in international format (+15551234567).",
            },
            "question": {
                "type": "string",
                "description": "Optional: what you want to know; used to recall supporting "
                               "memories. Commitments are always included.",
            },
            "horizon_days": {
                "type": "integer",
                "minimum": 1,
                "maximum": 90,
                "description": "Optional: how many days ahead to list recurring occurrences and "
                               "the schedule (default 14).",
            },
        },
        "required": ["customer"],
    },
}


PROPOSE_NAME = "olo_propose_reply"

PROPOSE_SCHEMA = {
    "name": PROPOSE_NAME,
    "description": (
        "Propose a reply to a customer who asked to reschedule a commitment, for the business's "
        "operator to review. Nothing is sent and nothing is created now: only if the operator "
        "approves this exact text is an unsent draft created. The recipient is the customer's "
        "verified address from the ledger. A commitment can be answered while the customer's "
        "reschedule is pending (an acknowledgement: nothing is confirmed yet), and once more "
        "after the business has moved the Calendar event to the slot they asked for and the "
        "ledger shows it (a confirmation; see olo_customer_context). A newer proposal for the "
        "same commitment replaces one the operator has not approved yet."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "commitment_id": {
                "type": "string",
                "description": "The commitment's id (commitment_id in olo_customer_context).",
            },
            "subject": {
                "type": "string",
                "description": "The reply's subject: one line, at most 200 characters.",
            },
            "body": {
                "type": "string",
                "description": "The reply's complete plain text, at most 10,000 characters.",
            },
        },
        "required": ["commitment_id", "subject", "body"],
    },
}


MOVE_NAME = "olo_propose_calendar_move"

MOVE_SCHEMA = {
    "name": MOVE_NAME,
    "description": (
        "Propose moving a commitment's Calendar event to the slot its customer asked for, for "
        "the business's operator to review. Nothing moves now: only if the operator approves "
        "this exact move is the event moved, and Google emails no one about it (answer the "
        "customer with olo_propose_reply). The event, where it is and the requested date come "
        "from the ledger. Only a Calendar commitment the business organises, with a pending "
        "customer request (see olo_customer_context), can be moved."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "commitment_id": {
                "type": "string",
                "description": "The commitment's id (commitment_id in olo_customer_context).",
            },
            "start_time": {
                "type": "string",
                "description": "Omit this: the new start time is never chosen here. It is "
                               "the one the customer's request states (as the ledger records "
                               "it, or written with the new date in their email), or else the "
                               "event keeps its "
                               "current start time. If given (24-hour HH:MM, the event's own "
                               "time zone), it must be that same time, or nothing is proposed.",
            },
        },
        "required": ["commitment_id"],
    },
}


def _olo_db():
    """The business ledger this profile reads (its own, or one linked by `hermes olo link-ledger`)."""
    from olo.paths import business_ledger
    return business_ledger()


def _olo_available() -> bool:
    """The active profile has a business ledger (opt-in: `hermes olo setup` or `link-ledger`)."""
    db = _olo_db()
    return db is not None and db.is_file()


def _hindsight_factory():
    """This profile's Hindsight client for a business, or None when the
    business has no Hindsight registry entry (projection not set up)."""
    from hermes_constants import get_hermes_home
    registry = get_hermes_home() / "hindsight_port_registry.json"
    if not registry.is_file():
        return None

    def factory(business_id: str):
        from olo.m3.hindsight.client import HindsightClient, HindsightConfig
        return HindsightClient(HindsightConfig.for_business(business_id, registry_path=str(registry)))
    return factory


def _horizon(raw: object) -> int | None:
    """The tool's horizon_days, or None (default) when absent or not a number."""
    try:
        return int(raw) if raw not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _customer_out_of_scope(conn, customer: str) -> str:
    """Why *customer* is not the one the triggered turn in progress answers, or ""."""
    from olo import agent_scope
    from olo.agent_context import resolve_customer

    if not agent_scope.active():
        return ""                                   # no triggered turn in progress
    who = resolve_customer(conn, customer)
    return agent_scope.refusal(contact_id=str(who.get("contact_id") or ""))


def _commitment_out_of_scope(args: dict) -> str:
    from olo import agent_scope

    return agent_scope.refusal(commitment_id=str(args.get("commitment_id") or ""))


def customer_context_tool(args: dict, **_kw) -> str:
    """Tool handler: the customer brief as JSON (read-only connection)."""
    import sqlite3

    from olo.agent_context import customer_brief

    db = _olo_db()
    if db is None or not db.is_file():
        return json.dumps({"error": "Olo is not set up for this profile"})
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        out_of_scope = _customer_out_of_scope(conn, str(args.get("customer") or ""))
        if out_of_scope:
            return json.dumps({"error": out_of_scope, "code": "out_of_scope"})
        brief = customer_brief(conn, str(args.get("customer") or ""),
                               str(args.get("question") or ""),
                               client_factory=_hindsight_factory(),
                               horizon_days=_horizon(args.get("horizon_days")))
    finally:
        conn.close()
    return json.dumps(brief, default=str)


RESCHEDULE_NAME = "olo_propose_reschedule"

RESCHEDULE_SCHEMA = {
    "name": RESCHEDULE_NAME,
    "description": (
        "Propose rescheduling a commitment as its customer asked: moving its Calendar event to "
        "the slot they asked for, and the reply confirming the new slot to them, for the "
        "business's operator to approve together in one decision. Nothing happens now. "
        + RESCHEDULE_EFFECTS + " The reply goes in the customer's own email thread, only after "
        "the move is made and the ledger shows it, and never if the move fails. Write it as "
        "the confirmation of the new slot. Only a Calendar commitment the business organises, "
        "with a pending customer request (see olo_customer_context), can be rescheduled."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "commitment_id": MOVE_SCHEMA["parameters"]["properties"]["commitment_id"],
            "start_time": MOVE_SCHEMA["parameters"]["properties"]["start_time"],
            "subject": {
                "type": "string",
                "description": "The reply's subject, the customer's thread's: one line.",
            },
            "body": PROPOSE_SCHEMA["parameters"]["properties"]["body"],
        },
        "required": ["commitment_id", "subject", "body"],
    },
}


SLOT_NAME = "olo_reschedule_slot"

SLOT_SCHEMA = {
    "name": SLOT_NAME,
    "description": (
        "For a customer whose pending reschedule request names a period instead of a date "
        "('any time next week', 'next week, mornings', 'tomorrow afternoon'): the slot Olo would "
        "move their appointment to, and why. Olo chooses it, not you: the earliest slot in that "
        "period that the business's working hours, notice and buffers allow and Calendar shows "
        "free, the appointment keeping its length. Read-only: nothing is proposed or changed. "
        "To propose it, call olo_propose_reschedule with no start_time and a reply confirming "
        "exactly this slot's date and start time; Olo chooses again then, so if that is refused "
        "because the slot changed, ask again. If there is no slot, propose with "
        "olo_propose_reply a reply asking the customer for other days. If this is refused, "
        "propose nothing: the business answers the customer itself."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "commitment_id": MOVE_SCHEMA["parameters"]["properties"]["commitment_id"],
        },
        "required": ["commitment_id"],
    },
}


def _executor_connected() -> bool:
    """A business profile whose executor is connected (opt-in: `hermes olo actions connect`)."""
    from hermes_constants import get_hermes_home
    return _olo_available() and (get_hermes_home() / "olo" / "executor.json").is_file()


def propose_reply_tool(args: dict, **_kw) -> str:
    """Tool handler: propose a draft reply for the operator's approval (read-only ledger access)."""
    from olo.actions import ActionRefused, ExecutorUnavailable, open_ledger, propose

    out_of_scope = _commitment_out_of_scope(args)
    if out_of_scope:
        return json.dumps({"error": out_of_scope, "code": "out_of_scope"})
    try:
        conn = open_ledger()
    except ActionRefused as exc:
        return json.dumps({"error": str(exc), "code": exc.code})
    try:
        reply = propose(conn, str(args.get("commitment_id") or ""),
                        subject=str(args.get("subject") or ""), body=str(args.get("body") or ""))
    except ActionRefused as exc:
        return json.dumps({"error": str(exc), "code": exc.code})
    except ExecutorUnavailable:
        return json.dumps({"error": "the business's executor is unavailable; nothing was proposed"})
    finally:
        conn.close()
    return json.dumps({
        "status": "proposed",
        "request_id": reply["request_id"],
        "recipient": reply["action"]["recipient"],
        "replaces": reply["superseded"],
        "note": "Waiting for the operator's approval. Nothing has been sent or created.",
    })


def _executor_moves() -> bool:
    """A connected executor that makes Calendar moves (it said so when it was connected)."""
    from olo.actions import executor_operations
    from olo.executor.protocol import MOVE_OPERATION

    return _executor_connected() and MOVE_OPERATION in executor_operations()


def propose_move_tool(args: dict, **_kw) -> str:
    """Tool handler: propose a Calendar move for the operator's approval."""
    from olo.actions import ActionRefused, ExecutorUnavailable, open_ledger, propose_move

    out_of_scope = _commitment_out_of_scope(args)
    if out_of_scope:
        return json.dumps({"error": out_of_scope, "code": "out_of_scope"})
    try:
        conn = open_ledger()
    except ActionRefused as exc:
        return json.dumps({"error": str(exc), "code": exc.code})
    try:
        reply = propose_move(conn, str(args.get("commitment_id") or ""),
                             start_time=str(args.get("start_time") or ""))
    except ActionRefused as exc:
        return json.dumps({"error": str(exc), "code": exc.code})
    except ExecutorUnavailable:
        return json.dumps({"error": "the business's executor is unavailable; nothing was proposed"})
    finally:
        conn.close()
    action = reply["action"]
    return json.dumps({
        "status": "proposed",
        "request_id": reply["request_id"],
        "from": action["from"],
        "to": action["to"],
        "time_zone": action["time_zone"],
        "replaces": reply["superseded"],
        "availability": reply.get("availability", "not reported"),
        "note": "Waiting for the operator's approval. The event has not moved.",
    })


def _executor_reschedules() -> bool:
    """A connected executor that both moves events and sends the replies confirming them."""
    from olo.actions import executor_operations
    from olo.executor.protocol import MOVE_OPERATION, SEND_OPERATION

    return _executor_connected() and {MOVE_OPERATION, SEND_OPERATION} <= executor_operations()


def propose_reschedule_tool(args: dict, **_kw) -> str:
    """Tool handler: propose a move and its confirming reply for one approval."""
    from olo.actions import ActionRefused, ExecutorUnavailable, open_ledger, propose_reschedule

    out_of_scope = _commitment_out_of_scope(args)
    if out_of_scope:
        return json.dumps({"error": out_of_scope, "code": "out_of_scope"})
    try:
        conn = open_ledger()
    except ActionRefused as exc:
        return json.dumps({"error": str(exc), "code": exc.code})
    try:
        reply = propose_reschedule(
            conn, str(args.get("commitment_id") or ""),
            start_time=str(args.get("start_time") or ""),
            subject=str(args.get("subject") or ""), body=str(args.get("body") or ""))
    except ActionRefused as exc:
        return json.dumps({"error": str(exc), "code": exc.code})
    except ExecutorUnavailable:
        return json.dumps({"error": "the business's executor is unavailable; nothing was proposed"})
    finally:
        conn.close()
    move, confirmation = reply["move"]["action"], reply["confirmation"]["action"]
    return json.dumps({
        "status": "proposed",
        "request_id": reply["request_id"],
        "from": move["from"],
        "to": move["to"],
        "time_zone": move["time_zone"],
        "recipient": confirmation["recipient"],
        "replaces": reply["move"]["superseded"] + reply["confirmation"]["superseded"],
        "availability": reply.get("availability", "not reported"),
        "note": "Waiting for the operator's approval. The event has not moved and nothing "
                "has been sent.",
    })


def reschedule_slot_tool(args: dict, **_kw) -> str:
    """Tool handler: the slot Olo would choose for a request naming a period (read-only)."""
    from olo.actions import ActionRefused, ExecutorUnavailable, open_ledger, reschedule_slot

    out_of_scope = _commitment_out_of_scope(args)
    if out_of_scope:
        return json.dumps({"error": out_of_scope, "code": "out_of_scope"})
    try:
        conn = open_ledger()
    except ActionRefused as exc:
        return json.dumps({"error": str(exc), "code": exc.code})
    try:
        found = reschedule_slot(conn, str(args.get("commitment_id") or ""))
    except ActionRefused as exc:
        return json.dumps({"error": str(exc), "code": exc.code})
    except ExecutorUnavailable:
        return json.dumps({"error": "the business's executor is unavailable"})
    finally:
        conn.close()
    shown = ("slot", "why", "period", "first_day", "last_day", "rules")
    return json.dumps({k: found[k] for k in shown}
                      | {"note": "Nothing has been proposed or changed."})


def _context_first() -> bool:
    from olo.context_first import flag

    return flag.enabled()


def _deployed(check):
    """*check*, for the deployed agent's tools: none is offered to a context-first profile.
    Never cached (``no_cache_check_fn``): a cached or grace-served verdict would offer both
    agents' tools for a while after the profile's opt-in changes."""
    from tools.registry import no_cache_check_fn

    return no_cache_check_fn(lambda: check() and not _context_first())


def _context_first_tools() -> bool:
    """A context-first profile whose executor moves events and sends confirmations."""
    return _context_first() and _executor_reschedules()


def _context_first_handler(name: str):
    def handler(args: dict, **_kw) -> str:
        from olo.context_first import tools

        return json.dumps(tools.call(name, args, tools.live_deps()), default=str)
    return handler


def register(ctx) -> None:
    """Register the `hermes olo` CLI command group, the agent's tools and the business-agent guard."""
    from olo.agent_profile import business_agent_guard
    from olo.context_first.tools import SCHEMAS
    from olo.hermes_plugin.cli import setup_parser, handler
    from tools.registry import no_cache_check_fn

    ctx.register_cli_command(
        name="olo",
        help="Olo AI business signal pipeline",
        setup_fn=setup_parser,
        handler_fn=handler,
        description="Olo AI — business signal pipeline and commitment ledger",
    )
    ctx.register_tool(
        name=TOOL_NAME, toolset="olo", schema=TOOL_SCHEMA, handler=customer_context_tool,
        check_fn=_deployed(_olo_available), description=TOOL_SCHEMA["description"],
    )
    ctx.register_tool(
        name=PROPOSE_NAME, toolset="olo", schema=PROPOSE_SCHEMA, handler=propose_reply_tool,
        check_fn=_deployed(_executor_connected), description=PROPOSE_SCHEMA["description"],
    )
    ctx.register_tool(
        name=MOVE_NAME, toolset="olo", schema=MOVE_SCHEMA, handler=propose_move_tool,
        check_fn=_deployed(_executor_moves), description=MOVE_SCHEMA["description"],
    )
    ctx.register_tool(
        name=RESCHEDULE_NAME, toolset="olo", schema=RESCHEDULE_SCHEMA,
        handler=propose_reschedule_tool, check_fn=_deployed(_executor_reschedules),
        description=RESCHEDULE_SCHEMA["description"],
    )
    ctx.register_tool(
        name=SLOT_NAME, toolset="olo", schema=SLOT_SCHEMA, handler=reschedule_slot_tool,
        check_fn=_deployed(_executor_reschedules), description=SLOT_SCHEMA["description"],
    )
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name, toolset="olo", schema=schema, handler=_context_first_handler(name),
            check_fn=no_cache_check_fn(_context_first_tools), description=schema["description"],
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
