"""`hermes olo boundary|retry-policy|thread-timing|source` — what the owner alone decides about a source (X2).

Thin wrappers over the functions that hold the rules, and nothing else:

* ``boundary set|show`` — ``olo.boundary.approve`` (A1, A5).  The first one of a source activates it:
  from then on its messages since the boundary are judged.  A later one moves it.
* ``retry-policy approve|show`` — ``olo.waits.approve_policy`` (A7, A19): when missing information
  is asked for again, and when a wait ends.  No values are assumed.
* ``thread-timing approve|show`` — ``olo.clock.policy.approve_timing`` (A45): for how long a
  conversation of a source may be silent before Olo looks at it, by who wrote last.  A period left
  out never fires, and nor does a source with no policy.
* ``source lost|back`` — ``olo.waits.declare_lost`` / ``declare_restored`` (A15): code never infers
  that what a source owes will not come.

Approver is always the bound owner identity (olo.hermes_plugin.cli_owner, whose trust limit
holds here too): with none bound every one is refused, and refusals are reported as they are.
Each record is a new version; none is edited.  A source Olo has never read is refused by name,
because a record under a misspelled one could not be taken back.  Nothing here restores purged
content.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict

from olo.hermes_plugin.cli_owner import VIA, _now, _owner, _print, _refused, _with_db

__all__ = ["register"]


def _approval(args: argparse.Namespace) -> str:
    return f"{VIA}: {args.reference}" if args.reference else VIA


def _known(conn, source: str) -> str:
    found = sorted({r[0] for table in ("sync_checkpoints", "signals")
                    for r in conn.execute(f"SELECT DISTINCT source FROM {table}")})
    if source not in found:
        raise SystemExit(f"olo: Olo has read nothing from {source!r}; it has read: "
                         + (", ".join(found) or "no source"))
    return source


# ── The activation boundary ──────────────────────────────────────────────────

@_with_db
def _cmd_boundary_set(conn, args: argparse.Namespace) -> None:
    from olo.boundary import ActivationRefused, approve
    owner, source = _owner(conn), _known(conn, args.source)
    _print(asdict(_refused(lambda: approve(conn, source, args.at, approved_by=owner,
                                           approval=_approval(args), now=_now()),
                           ActivationRefused)))


@_with_db
def _cmd_boundary_show(conn, args: argparse.Namespace) -> None:
    from olo.boundary import history
    _print({source: [asdict(v) for v in history(conn, source)] for (source,) in conn.execute(
        "SELECT DISTINCT source FROM source_activations ORDER BY source").fetchall()})


# ── The retry policy ─────────────────────────────────────────────────────────

@_with_db
def _cmd_policy_approve(conn, args: argparse.Namespace) -> None:
    from olo.waits import RetryPolicy, approve_policy
    from olo.waits.policy import PolicyRefused
    owner = _owner(conn)
    _print(asdict(_refused(lambda: approve_policy(
        conn, RetryPolicy(tuple(args.steps), args.minimum_elapsed, args.quiet_period),
        approved_by=owner, approval=_approval(args), now=_now()), PolicyRefused)))


@_with_db
def _cmd_policy_show(conn, args: argparse.Namespace) -> None:
    from olo.waits.policy import policy_in_force
    policy = policy_in_force(conn)
    _print(asdict(policy) if policy else None)


# ── How long a conversation may be silent ────────────────────────────────────

@_with_db
def _cmd_timing_approve(conn, args: argparse.Namespace) -> None:
    from olo.clock.policy import TimingRefused, approve_timing
    owner, source = _owner(conn), _known(conn, args.source)
    _print(asdict(_refused(lambda: approve_timing(
        conn, source, counterparty_last=args.counterparty_last, business_last=args.business_last,
        effective_from=args.effective_from, approved_by=owner, approval=_approval(args),
        now=_now()), TimingRefused)))


@_with_db
def _cmd_timing_show(conn, args: argparse.Namespace) -> None:
    from olo.clock.policy import timings
    _print({source: [asdict(v) for v in timings(conn, source)] for (source,) in conn.execute(
        "SELECT DISTINCT source FROM thread_timings ORDER BY source").fetchall()})


# ── A source lost, or back ───────────────────────────────────────────────────

def _declare(conn, args: argparse.Namespace, declare) -> None:
    from olo.waits.records import LossRefused, lost
    owner, source = _owner(conn), _known(conn, args.source)
    _refused(lambda: declare(conn, source, approved_by=owner, approval=_approval(args),
                             now=_now()), LossRefused)
    _print({"source": source, "lost": lost(conn, source)})


@_with_db
def _cmd_source_lost(conn, args: argparse.Namespace) -> None:
    from olo.waits import declare_lost
    _declare(conn, args, declare_lost)


@_with_db
def _cmd_source_back(conn, args: argparse.Namespace) -> None:
    from olo.waits import declare_restored
    _declare(conn, args, declare_restored)


def register(subs) -> None:
    """Add `boundary`, `retry-policy`, `thread-timing` and `source` to `hermes olo`."""
    def owners(parent, name: str, func, help_: str) -> argparse.ArgumentParser:
        p = parent.add_parser(name, help=help_)
        p.add_argument("--reference", help="where the owner approved it (default: this command"
                                           " line)")
        p.set_defaults(func=func)
        return p

    bo = subs.add_parser("boundary", help="Set or show when a source's messages begin to be work")
    bo_subs = bo.add_subparsers(dest="boundary_cmd", required=True)
    st = owners(bo_subs, "set", _cmd_boundary_set, "Activate a source from an instant, or move it")
    st.add_argument("--source", required=True, help="e.g. gmail_<account>")
    st.add_argument("--at", required=True, help="an ISO-8601 instant with its offset")
    bo_subs.add_parser("show", help="Every approved version, by source"
                       ).set_defaults(func=_cmd_boundary_show)

    rp = subs.add_parser("retry-policy", help="Approve or show when missing information is asked"
                                              " for again")
    rp_subs = rp.add_subparsers(dest="retry_policy_cmd", required=True)
    ap = owners(rp_subs, "approve", _cmd_policy_approve, "Put a policy in force")
    ap.add_argument("--steps", required=True, type=int, nargs="+",
                    help="seconds after each absence before the next attempt, lengthening")
    ap.add_argument("--minimum-elapsed", required=True, type=int,
                    help="least seconds from the first absence to the end of a wait")
    ap.add_argument("--quiet-period", required=True, type=int,
                    help="seconds without a relevant change after which other waits end")
    rp_subs.add_parser("show", help="The policy in force").set_defaults(func=_cmd_policy_show)

    tt = subs.add_parser("thread-timing", help="Approve or show how long a conversation may be"
                                               " silent")
    tt_subs = tt.add_subparsers(dest="thread_timing_cmd", required=True)
    ta = owners(tt_subs, "approve", _cmd_timing_approve, "Put a source's policy in force: a period"
                                                         " left out never fires")
    ta.add_argument("--source", required=True, help="e.g. gmail_<account>")
    ta.add_argument("--counterparty-last", type=int, metavar="SECONDS",
                    help="seconds of silence after a message the counterparty wrote")
    ta.add_argument("--business-last", type=int, metavar="SECONDS",
                    help="seconds of silence after a message the business wrote")
    ta.add_argument("--effective-from", help="count messages from this ISO-8601 instant (default:"
                                             " now); not before the source's boundary")
    tt_subs.add_parser("show", help="Every approved version, by source"
                       ).set_defaults(func=_cmd_timing_show)

    so = subs.add_parser("source", help="Declare a source lost, or back")
    so_subs = so.add_subparsers(dest="source_cmd", required=True)
    for name, func, help_ in (("lost", _cmd_source_lost, "What it still owes will not come"),
                              ("back", _cmd_source_back, "It answers again: its waits wait again")):
        owners(so_subs, name, func, help_).add_argument("--source", required=True)
