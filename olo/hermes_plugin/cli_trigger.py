"""`hermes olo agent-trigger` — the business agent started on a customer's new request
(olo.agent_trigger; docs/olo/m4/ACTION_BOUNDARY.md §12).

    setup [--every 2m] [bounds]    enable (from now on) and schedule the no-agent cron job
    run [bounds]                   one run now, as the job runs it
    plan [--since ISO]             how each request not yet considered would be routed;
                                   records nothing and starts nothing
    status [--limit N]             the requests considered, newest first, and what came of them

Run as the business agent's OS user, through the install's ``bin/hermes`` so the job pins the
install's interpreter.  The job's timer is the scheduler's (``install.scheduler_units`` for
this user and home).

No side effects at import time.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime

__all__ = ["JOB", "SCHEDULE", "SHIM", "register"]

JOB = "olo-agent-trigger"
SHIM = "olo_agent_trigger.py"
SCHEDULE = "every 2m"


def _refuse_outside_agent_profile() -> None:
    from olo.agent_trigger import refusal

    why = refusal()
    if why:
        print(f"olo agent-trigger: refused: {why}", file=sys.stderr)
        raise SystemExit(1)


def _cmd_setup(args: argparse.Namespace) -> None:
    from hermes_constants import get_hermes_home
    from olo import agent_trigger
    from olo.hermes_plugin.schedule import (
        code_root,
        ensure_job,
        shim_source,
        write_shim,
    )

    from hermes_cli.config import set_config_value

    _refuse_outside_agent_profile()
    settings = _settings(args)
    # The gateway bounds the turn by the profile's budget, not the client's flag.
    set_config_value(agent_trigger.BUDGET_KEY, str(settings.turn_seconds))
    store = agent_trigger.connect_store(agent_trigger.store_path())
    try:
        since = agent_trigger.enable(store, datetime.now(UTC))
    finally:
        store.close()
    argv = [f"--{k.replace('_', '-')}={v}" for k, v in vars(settings).items()]
    scripts = get_hermes_home() / "scripts"
    scripts.mkdir(mode=0o700, parents=True, exist_ok=True)
    body = f"import olo.agent_trigger as _t\n\nraise SystemExit(_t.main({argv!r}))\n"
    write_shim(scripts / SHIM, shim_source(code_root(), body))
    job_id, action = ensure_job(JOB, args.every, SHIM)
    print(
        f"olo agent-trigger: requests recorded from {since} on start the business agent"
    )
    print(f"cron job {JOB} ({args.every}, {SHIM}): {action} [{job_id}]")
    print("  bounds: " + ", ".join(f"{k} {v}" for k, v in vars(settings).items()))


def _settings(args: argparse.Namespace):
    from olo.agent_trigger import settings_of

    try:
        return settings_of(args)
    except ValueError as exc:
        print(f"olo agent-trigger: {exc}", file=sys.stderr)
        raise SystemExit(1) from None


def _cmd_run(args: argparse.Namespace) -> None:
    from olo.agent_trigger import main

    argv = [f"--{k.replace('_', '-')}={v}" for k, v in vars(_settings(args)).items()]
    raise SystemExit(main(argv))


def _cmd_plan(args: argparse.Namespace) -> None:
    from olo import agent_trigger
    from olo.actions import open_ledger, pending

    _refuse_outside_agent_profile()
    ledger = open_ledger()
    store = agent_trigger.connect_store(agent_trigger.store_path())
    try:
        items = agent_trigger.plan(ledger, store, pending(ledger), since=args.since)
    finally:
        ledger.close()
        store.close()
    print(f"Requests not yet considered: {len(items)}")
    for i in items:
        why = f"  ({i.reason})" if i.reason else ""
        print(f"  {i.route:<7}  {i.key}{why}")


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
    print(f"Enabled from: {since or 'not enabled (hermes olo agent-trigger setup)'}")
    print(
        "Requests: "
        + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none")
    )
    waiting = sum(counts.get(s, 0) for s in agent_trigger.REVIEW)
    print(f"Waiting for a person: {waiting}")
    for r in rows:
        ids = json.loads(r["request_ids"])
        extra = f"  requests {', '.join(ids)}" if ids else ""
        extra += f"  session {r['session_id']}" if r["session_id"] else ""
        print(f"  {r['created_at']}  {r['state']:<11}  {r['key']}{extra}")
        if r["reason"]:
            print(f"      {r['reason']}")


def _bounds(p: argparse.ArgumentParser) -> None:
    from olo.agent_trigger import Settings

    for name, default in vars(Settings()).items():
        p.add_argument(
            f"--{name.replace('_', '-')}",
            type=int,
            default=default,
            help=f"default {default}",
        )


def register(subs) -> None:
    """Add `hermes olo agent-trigger ...` to the `olo` sub-parsers."""
    p = subs.add_parser(
        "agent-trigger",
        help="Start the business agent on a customer's new request (proposals only)",
    )
    t = p.add_subparsers(dest="trigger_cmd")
    s = t.add_parser("setup", help="Enable from now on and schedule the cron job")
    s.add_argument(
        "--every", default=SCHEDULE, help=f"the job's schedule (default {SCHEDULE!r})"
    )
    _bounds(s)
    s.set_defaults(func=_cmd_setup)
    r = t.add_parser("run", help="One run now, as the job runs it")
    _bounds(r)
    r.set_defaults(func=_cmd_run)
    pl = t.add_parser(
        "plan", help="How each request not yet considered would be routed"
    )
    pl.add_argument("--since", help="ISO time to consider from (default: when enabled)")
    pl.set_defaults(func=_cmd_plan)
    st = t.add_parser("status", help="The requests considered and what came of them")
    st.add_argument("--limit", type=int, default=20)
    st.set_defaults(func=_cmd_status)
