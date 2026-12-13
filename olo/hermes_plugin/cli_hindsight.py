"""`hermes olo hindsight …` and `hermes olo retry` — Hindsight lifecycle and recovery.

``hindsight configure|start|stop|status|supervise|reconcile`` drive
olo.hindsight_service and olo.hindsight_reconcile for this profile's
business.  ``supervise`` runs one pass (for cron, every minute) or
``--loop``.  ``retry`` re-queues work that stopped retrying (olo.requeue).

``status``, ``reconcile`` and ``retry`` cover both of the business's banks — the counterparty
bank (``hindsight_bank_id``) and the business bank (``hindsight_business_bank_id``) — each
through its own binding, or one with ``--bank``.  A role this database has not bound is
skipped.  ``outcome`` resolves a business-bank outcome identifier to its record and source
(olo.memory.outcomes.resolve_business_outcome), for the operator only.

``reconcile`` and ``retry`` change the banks' bookkeeping, so each holds the business's
projection lease (olo.hindsight.lease, Fable F1): while a projection holds it they report busy
and exit.  ``reconcile`` renders the business bank with the executor configuration the scheduled
projection records; it refuses that bank rather than guess when that is not known (F7).
"""
from __future__ import annotations

import argparse
import json

__all__ = ["register"]


def _conn():
    from olo.hermes_plugin.cli_operator import _conn as conn
    return conn()


def _now_dt():
    from datetime import UTC, datetime
    return datetime.now(UTC)


def _now() -> str:
    from olo.signals import format_utc
    return format_utc(_now_dt())


def _spec(conn):
    from hermes_constants import get_hermes_home
    from olo.hindsight_service import load_spec
    try:
        return load_spec(conn, get_hermes_home())
    except ValueError as exc:
        raise SystemExit(f"olo: {exc}") from None


def _bound(conn, name: str) -> str:
    row = conn.execute("SELECT value FROM olo_bindings WHERE name=?", (name,)).fetchone()
    if row is None:
        raise SystemExit(f"olo: this database has no {name} (run `hermes olo setup` with "
                         "--enable-projection first)")
    return row[0]


_ROLES = {"counterparty": "hindsight_bank_id", "business": "hindsight_business_bank_id"}


def _banks(conn, which: str, *, required: bool = True) -> dict[str, str]:
    """The bound bank of each role *which* selects ("all": every bound role); with *required*,
    none bound is an error (status reports it instead)."""
    roles = list(_ROLES) if which == "all" else [which]
    out = {}
    for role in roles:
        row = conn.execute("SELECT value FROM olo_bindings WHERE name=?",
                           (_ROLES[role],)).fetchone()
        if row is not None:
            out[role] = row[0]
    if not out and required:
        raise SystemExit(f"olo: this database has no bank bound for {which} (run `hermes olo "
                         "setup` with --enable-projection first)")
    return out


def _business_state(conn, bank_id: str) -> dict:
    from olo.memory.schema import migrate as migrate_memory
    migrate_memory(conn)
    due = conn.execute("SELECT since, reason, requested_at, requests, last_error FROM"
                       " hindsight_refresh_due WHERE bank_id=?", (bank_id,)).fetchone()
    return {
        "held": [{"document_id": r[0], "version": r[1], "reason": r[2], "held_at": r[3]}
                 for r in conn.execute("SELECT document_id, version, reason, held_at FROM"
                                       " business_bank_holds ORDER BY document_id")],
        "pending_retirements": conn.execute(
            "SELECT COUNT(*) FROM hindsight_pending_retirements WHERE bank_id=?",
            (bank_id,)).fetchone()[0],
        "mental_model_refresh_owed": None if due is None else {
            "since": due[0], "reason": due[1], "requested_at": due[2], "requests": due[3],
            "last_error": due[4]},
    }


def _cmd_configure(args: argparse.Namespace) -> None:
    from hermes_constants import get_hermes_home
    from olo.hindsight_service import configure
    conn = _conn()
    venv = args.venv or str(get_hermes_home() / "olo" / "hindsight-venv")
    configure(conn, args.business_id or _bound(conn, "business_id"), venv, _now(),
              key_file=args.llm_key_file, hf_home=args.hf_home)
    print(f"Hindsight service configured (venv {venv}"
          + (", LLM key from file" if args.llm_key_file else ", no LLM key") + ")")


def _cmd_start(args: argparse.Namespace) -> None:
    from olo.hindsight_service import start
    conn = _conn()
    pid = start(conn, _spec(conn), _now())
    print(f"Hindsight started (pid {pid}); `hermes olo hindsight status` shows when it is healthy")


def _cmd_stop(args: argparse.Namespace) -> None:
    from hermes_constants import get_hermes_home
    from olo.hindsight_service import business_home, stop
    conn = _conn()
    home = business_home(conn, get_hermes_home())
    print("stopped" if stop(conn, _now(), reason=args.reason, home=home) else "not running")


def _cmd_status(args: argparse.Namespace) -> None:
    from olo.hindsight_reconcile import last_reconciliation
    from olo.hindsight_service import probe, service_status
    conn = _conn()
    out = service_status(conn)
    spec = _spec(conn)
    out["probe"] = probe(spec).status
    out["last_reconciliation"] = last_reconciliation(conn, spec.bank_id)
    banks = {}
    for role, bank in _banks(conn, args.bank, required=False).items():
        banks[role] = {"bank_id": bank, "last_reconciliation": last_reconciliation(conn, bank)}
        if role == "business":
            banks[role].update(_business_state(conn, bank))
    out["banks"] = banks
    print(json.dumps(out, indent=2, sort_keys=True, default=str))


def _cmd_supervise(args: argparse.Namespace) -> None:
    import threading
    from olo.hindsight_service import supervise_once
    conn = _conn()
    spec = _spec(conn)
    stop = threading.Event()
    while True:
        print(f"{_now()} hindsight {spec.business_id}: "
              f"{supervise_once(conn, spec, _now_dt())}", flush=True)
        if not args.loop or stop.wait(args.interval):
            return


def _operator() -> str:
    import getpass
    return f"operator:{getpass.getuser()}"


def _leased(conn):
    """The business's projection lease for a manual command (Fable F1); entering it raises
    ProjectionBusy while a projection holds it."""
    from olo.hindsight.lease import projection_lease
    from olo.memory.schema import migrate as migrate_memory
    migrate_memory(conn)
    return projection_lease(conn, _operator(), clock=_now_dt)


def _cmd_reconcile(args: argparse.Namespace) -> None:
    from hermes_constants import get_hermes_home
    from olo.hindsight.lease import FencedClient, ProjectionBusy
    from olo.store import LeaseLost
    from olo.hindsight_reconcile import (
        ReconcileRefused,
        authoritative_enforced_config,
        reconcile_bank,
    )
    from olo.hindsight.client import HindsightClient, HindsightConfig
    conn = _conn()
    business = _bound(conn, "business_id")
    cfg = HindsightConfig.for_business(
        business, registry_path=str(get_hermes_home() / "hindsight_port_registry.json"))
    client = HindsightClient(cfg)
    summaries, redo, refused = {}, False, False
    try:
        with _leased(conn) as lease:
            # Every Hindsight call and every write renews the lease (Fable F1, R4).
            fenced = FencedClient(client, lease)
            for role, bank in _banks(conn, args.bank).items():
                try:
                    config = (authoritative_enforced_config(conn, args.enforced_config)
                              if role == "business" else None)
                    report = reconcile_bank(conn, fenced, bank, _now(), trigger="operator",
                                            enforced_config=config, lease=lease)
                except ReconcileRefused as exc:
                    summaries[role] = {"status": "refused", "reason": str(exc)}
                    refused = True
                    continue
                summaries[role] = report.summary()
                redo = redo or bool(report.missing or report.drifted or report.orphaned)
    except ProjectionBusy as exc:
        raise SystemExit(f"olo: projection busy: {exc}") from None
    except LeaseLost as exc:
        raise SystemExit(f"olo: the projection lease was taken while reconciling; this run"
                         f" recorded nothing further: {exc}") from None
    print(json.dumps(summaries, indent=2, sort_keys=True))
    if redo:
        print("The next projection run resubmits unconfirmed documents and deletes orphaned"
              " ones.")
    if refused:
        raise SystemExit(1)


def _cmd_retry(args: argparse.Namespace) -> None:
    from olo.hindsight.lease import ProjectionBusy
    from olo.store import LeaseLost
    from olo.requeue import requeue_projection
    if not args.projection:
        raise SystemExit("olo: choose --projection")
    conn = _conn()
    try:
        with _leased(conn) as lease:
            for role, bank in _banks(conn, args.bank).items():
                n = requeue_projection(conn, bank, _now(), lease=lease)
                print(f"{role} bank: re-queued {n} document(s) out of retain attempts")
    except ProjectionBusy as exc:
        raise SystemExit(f"olo: projection busy: {exc}") from None
    except LeaseLost as exc:
        raise SystemExit(f"olo: the projection lease was taken during the retry; nothing "
                         f"further was recorded: {exc}") from None


def _cmd_outcome(args: argparse.Namespace) -> None:
    from olo.memory.outcomes import BUSINESS_PREFIX, resolve_business_outcome
    from olo.memory.schema import migrate as migrate_memory
    conn = _conn()
    migrate_memory(conn)
    ref = args.document_id.removeprefix(BUSINESS_PREFIX)
    found = resolve_business_outcome(conn, ref)
    if found is None:
        raise SystemExit("olo: no outcome record holds this business-bank identifier")
    print(json.dumps({"outcome_id": found.id, "counterparty": found.contact_id,
                      "source": found.source_handle, "decided_at": found.decided_at},
                     indent=2, sort_keys=True))


def register(subs) -> None:
    """Add `hindsight` and `retry` to `hermes olo`."""
    hs = subs.add_parser("hindsight", help="Run and recover this business's Hindsight")
    hs_subs = hs.add_subparsers(dest="hindsight_cmd")
    cf = hs_subs.add_parser("configure", help="Record how to start Hindsight")
    cf.add_argument("--business-id", help="defaults to the business this database is bound to")
    cf.add_argument("--venv", help="Hindsight venv (default: $HERMES_HOME/olo/hindsight-venv)")
    cf.add_argument("--llm-key-file",
                    help="owner-only env file with HINDSIGHT_API_LLM_API_KEY (provider deepseek)")
    cf.add_argument("--hf-home", help="local model cache; the server then runs offline")
    cf.set_defaults(func=_cmd_configure)
    hs_subs.add_parser("start", help="Start the server").set_defaults(func=_cmd_start)
    sp = hs_subs.add_parser("stop", help="Stop the server and its embedded database"
                            " (the supervisor leaves it stopped)")
    sp.add_argument("--reason", default="operator")
    sp.set_defaults(func=_cmd_stop)
    bank_help = "which bank (default: every bank this database has bound)"
    st = hs_subs.add_parser("status", help="Supervisor state, probe, and each bank's last"
                            " reconciliation (the business bank's holds and owed refresh)")
    st.add_argument("--bank", choices=("all", *_ROLES), default="all", help=bank_help)
    st.set_defaults(func=_cmd_status)
    sv = hs_subs.add_parser("supervise", help="One supervision pass (or --loop)")
    sv.add_argument("--loop", action="store_true")
    sv.add_argument("--interval", type=float, default=30.0)
    sv.set_defaults(func=_cmd_supervise)
    rc = hs_subs.add_parser("reconcile", help="Compare each bank with olo.db now")
    rc.add_argument("--bank", choices=("all", *_ROLES), default="all", help=bank_help)
    rc.add_argument("--enforced-config",
                    help="the executor's configuration file the business bank renders; must be"
                         " the one the scheduled projection records (default: that one)")
    rc.set_defaults(func=_cmd_reconcile)
    oc = hs_subs.add_parser("outcome", help="Resolve a business-bank outcome identifier to its"
                            " record and source (operator only)")
    oc.add_argument("document_id", help="bizoutcome:<identifier>, or the identifier alone")
    oc.set_defaults(func=_cmd_outcome)

    rt = subs.add_parser("retry", help="Re-queue work that stopped retrying")
    rt.add_argument("--projection", action="store_true", help="documents out of retain attempts")
    rt.add_argument("--bank", choices=("all", *_ROLES), default="all",
                    help="which bank (default: every bank this database has bound)")
    rt.set_defaults(func=_cmd_retry)

