"""`hermes olo owner|fact|profile` — the owner's entry route to the business vault (X1).

Thin wrappers over olo.memory.vault, and nothing else:

* ``owner bind|retire|show`` — ``bind_owner`` / ``retire_owner`` / ``owner_identity``.  A binding
  records that it was made on the operator command line.
* ``fact state|correct|retract|list|history`` — ``state_fact`` for every write (a correction is a
  new version of the same fact id; a retraction inherits the fact's scope), ``current_facts`` and
  ``fact_history`` to read.  ``--contact`` scopes a fact to one counterparty.  The statement is
  stored verbatim; its source is ``owner:<reference>``.
* ``profile set|show`` — ``state_profile`` (name and IANA time zone) / ``current_profile``.

Author and approver are always the bound owner identity: with none bound (or after it is retired)
every write is refused, and no command binds one implicitly.  The vault's refusals are reported
as they are; nothing here judges what a statement says.  Timestamps come from the clock.  The
commands write olo.db through the operator commands' connection (the worker's database, written
only as the worker: invariant I4) and never call Hindsight: the next scheduled projection
carries the change to the banks.

Each command opens its own connection (migrating the memory and contact tables, so a fresh
database can name a counterparty) and closes it whatever happens.

Trust limit: the command line trusts that whoever runs it, as the worker's user, is the owner.
A verified owner-facing channel is deferred until an owner surface exists.
"""
from __future__ import annotations

import argparse
import functools
import json
from dataclasses import asdict

__all__ = ["register"]

#: How a binding, a fact or the profile was verified or approved: this command line.
VIA = "operator command line"


def _conn():
    from olo.adapters.contacts import migrate_contacts
    from olo.hermes_plugin.cli_operator import _conn as conn
    from olo.memory.schema import migrate as migrate_memory
    c = conn()
    migrate_contacts(c)
    migrate_memory(c)
    return c


def _with_db(command):
    """Run *command(conn, args)* on its own connection, closed whatever happens."""
    @functools.wraps(command)
    def run(args: argparse.Namespace) -> None:
        conn = _conn()
        try:
            command(conn, args)
        finally:
            conn.close()
    return run


def _now() -> str:
    from datetime import UTC, datetime

    from olo.signals import format_utc
    return format_utc(datetime.now(UTC))


def _print(value) -> None:
    print(json.dumps(value, indent=2, sort_keys=True))


def _owner(conn) -> str:
    """The bound owner identity, which authors and approves every write; refused with none."""
    from olo.memory.vault import owner_identity
    owner = owner_identity(conn)
    if owner is None:
        raise SystemExit("olo: no owner identity is bound (bind one with `hermes olo owner bind`)")
    return owner


def _refused(call, *refusals: type[ValueError]):
    """Run an owner's write, reporting its refusal (the vault's, or one of *refusals*) as it is."""
    from olo.memory.vault import VaultRefused
    try:
        return call()
    except (VaultRefused, *refusals) as exc:
        raise SystemExit(f"olo: refused: {exc}") from None


def _source(args: argparse.Namespace, now: str) -> str:
    return f"owner:{args.reference or f'command line {now}'}"


# ── owner ─────────────────────────────────────────────────────────────────────

@_with_db
def _cmd_owner_bind(conn, args: argparse.Namespace) -> None:
    from olo.memory.vault import bind_owner
    who = _refused(lambda: bind_owner(conn, args.identity, verified_via=VIA, now=_now()))
    _print({"owner": who})


@_with_db
def _cmd_owner_retire(conn, args: argparse.Namespace) -> None:
    from olo.memory.vault import retire_owner
    _owner(conn)
    retire_owner(conn, now=_now())
    _print({"owner": None, "retired": True})


@_with_db
def _cmd_owner_show(conn, args: argparse.Namespace) -> None:
    from olo.memory.vault import owner_identity
    _print({"owner": owner_identity(conn)})


# ── facts ─────────────────────────────────────────────────────────────────────

def _write_fact(conn, fact_id: str, statement: str, args: argparse.Namespace, *,
                scope, retract: bool = False) -> None:
    from olo.memory.vault import state_fact
    owner, now = _owner(conn), _now()
    version = _refused(lambda: state_fact(
        conn, fact_id, statement, author=owner, approver=owner, approval=VIA,
        source_handle=_source(args, now), stated_at=now, recorded_at=now,
        scope_contact_id=scope, retract=retract))
    _print(asdict(version))


def _history(conn, fact_id: str):
    from olo.memory.vault import fact_history
    return fact_history(conn, fact_id)


@_with_db
def _cmd_fact_state(conn, args: argparse.Namespace) -> None:
    if _history(conn, args.id):
        raise SystemExit(f"olo: fact {args.id!r} is already stated (use `hermes olo fact correct`)")
    _write_fact(conn, args.id, args.statement, args, scope=args.contact)


@_with_db
def _cmd_fact_correct(conn, args: argparse.Namespace) -> None:
    history = _history(conn, args.id)
    if not history:
        raise SystemExit(f"olo: no fact {args.id!r} is stated (use `hermes olo fact state`)")
    # A correction stays where the fact is unless the owner names another counterparty.
    _write_fact(conn, args.id, args.statement, args,
                scope=args.contact if args.contact is not None else history[-1].scope_contact_id)


@_with_db
def _cmd_fact_retract(conn, args: argparse.Namespace) -> None:
    history = _history(conn, args.id)
    if not history:
        raise SystemExit(f"olo: no fact {args.id!r} is stated")
    _write_fact(conn, args.id, history[-1].statement, args, scope=None, retract=True)


@_with_db
def _cmd_fact_list(conn, args: argparse.Namespace) -> None:
    from olo.memory.vault import current_facts
    _print([asdict(v) for v in current_facts(conn)])


@_with_db
def _cmd_fact_history(conn, args: argparse.Namespace) -> None:
    _print([asdict(v) for v in _history(conn, args.id)])


# ── business profile ─────────────────────────────────────────────────────────

@_with_db
def _cmd_profile_set(conn, args: argparse.Namespace) -> None:
    from olo.memory.vault import state_profile
    owner, now = _owner(conn), _now()
    profile = _refused(lambda: state_profile(
        conn, name=args.name, time_zone=args.time_zone, author=owner, approver=owner,
        approval=VIA, source_handle=_source(args, now), stated_at=now, recorded_at=now))
    _print(asdict(profile))


@_with_db
def _cmd_profile_show(conn, args: argparse.Namespace) -> None:
    from olo.memory.vault import current_profile
    profile = current_profile(conn)
    _print(asdict(profile) if profile else None)


def register(subs) -> None:
    """Add `owner`, `fact` and `profile` to `hermes olo`."""
    ref_help = "where the owner stated it (default: this command line and the time)"
    ow = subs.add_parser("owner", help="Bind, retire or show the business owner's identity")
    ow_subs = ow.add_subparsers(dest="owner_cmd")
    bind = ow_subs.add_parser("bind", help="Bind the owner's verified email identity")
    bind.add_argument("--identity", required=True, help="the owner's email address")
    bind.set_defaults(func=_cmd_owner_bind)
    ow_subs.add_parser("retire", help="Retire the bound owner identity"
                       ).set_defaults(func=_cmd_owner_retire)
    ow_subs.add_parser("show", help="Show the bound owner identity"
                       ).set_defaults(func=_cmd_owner_show)

    fa = subs.add_parser("fact", help="State, correct, retract or read an owner-stated fact")
    fa_subs = fa.add_subparsers(dest="fact_cmd")
    for name, func, help_ in (("state", _cmd_fact_state, "State a new fact"),
                              ("correct", _cmd_fact_correct, "Record a new version of a fact")):
        p = fa_subs.add_parser(name, help=help_)
        p.add_argument("--id", required=True, help="the fact's id (letters, digits, - or _)")
        p.add_argument("--statement", required=True, help="the statement, kept verbatim")
        p.add_argument("--contact", help="scope it to this counterparty (contact id)")
        p.add_argument("--reference", help=ref_help)
        p.set_defaults(func=func)
    rt = fa_subs.add_parser("retract", help="Retract a fact (in the fact's own scope)")
    rt.add_argument("--id", required=True)
    rt.add_argument("--reference", help=ref_help)
    rt.set_defaults(func=_cmd_fact_retract)
    fa_subs.add_parser("list", help="Every fact's current version"
                       ).set_defaults(func=_cmd_fact_list)
    hi = fa_subs.add_parser("history", help="Every version of one fact")
    hi.add_argument("--id", required=True)
    hi.set_defaults(func=_cmd_fact_history)

    pr = subs.add_parser("profile", help="Set or show the business profile")
    pr_subs = pr.add_subparsers(dest="profile_cmd")
    st = pr_subs.add_parser("set", help="Set the business's name and time zone")
    st.add_argument("--name", required=True)
    st.add_argument("--time-zone", required=True, help="an IANA time zone, e.g. America/Chicago")
    st.add_argument("--reference", help=ref_help)
    st.set_defaults(func=_cmd_profile_set)
    pr_subs.add_parser("show", help="Show the business profile"
                       ).set_defaults(func=_cmd_profile_show)
