"""`hermes olo operator|review|resolve` — the operator workflow (olo.operator).

``review`` lists what waits for a person: identity questions, each with the work item that
exists because of it (K3: one matter), work items handed off, with their reasons (I13), those
waiting for an approval, configuration only the owner settles, and the messages since activation
whose missing information never arrived (olo.waits).  ``resolve``
records a decision on one and ``operator`` manages who may decide.  Every command that decides
something asks for the operator's passphrase on the terminal; it is never
read from arguments, the environment or a pipe.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys

__all__ = ["register"]


def _passphrase(prompt: str) -> str:
    """Read a passphrase from the controlling terminal only."""
    import getpass
    if not sys.stdin.isatty():
        raise SystemExit("olo: operator passphrases are read from an interactive terminal only")
    return getpass.getpass(prompt)


def _conn():
    from olo.operator import migrate
    from olo.paths import db_path
    from olo.store import connect
    from olo.store import migrate as migrate_store
    db = db_path()
    if not db.exists():
        raise SystemExit("olo: database not initialised (run `hermes olo setup` first)")
    conn = connect(db)
    migrate_store(conn)
    migrate(conn)
    return conn


def _now() -> str:
    from datetime import UTC, datetime
    from olo.signals import format_utc
    return format_utc(datetime.now(UTC))


def _grant(conn, name: str):
    from olo.ledger import AuthorizationError
    from olo.operator import authorize
    try:
        return authorize(conn, name, _passphrase(f"Passphrase for operator {name}: "), now=_now())
    except AuthorizationError as exc:
        raise SystemExit(f"olo: {exc}") from None


def _cmd_enroll(args: argparse.Namespace) -> None:
    from olo.operator import enroll, operators
    conn = _conn()
    grant = _grant(conn, args.by) if operators(conn) else None
    first = _passphrase(f"New passphrase for {args.name}: ")
    if first != _passphrase("Repeat it: "):
        raise SystemExit("olo: the passphrases differ")
    enroll(conn, args.name, first, now=_now(), grant=grant)
    print(f"Operator {args.name} enrolled" + ("" if grant else " (first operator of this business)"))


def _cmd_revoke(args: argparse.Namespace) -> None:
    from olo.operator import revoke
    conn = _conn()
    revoke(conn, _grant(conn, args.by), args.name, now=_now(), reason=args.reason)
    print(f"Operator {args.name} revoked")


def _cmd_review(args: argparse.Namespace) -> None:
    from olo.canonical import ambiguous_signals
    from olo.work import report
    conn = _conn()
    ambiguous = ambiguous_signals(conn)
    items = report.in_question(conn)
    print(f"Ambiguous signal identities: {len(ambiguous)}")
    for r in ambiguous:
        # Once per message, its records named; each contested address once, listed until
        # decided (decision A, per address; olo.canonical, R10).
        print(f"  {r['source']}/{r['records'][0]}: {r['reason'] or '-'}"
              + (f" (records: {', '.join(r['records'])})" if len(r["records"]) > 1 else ""))
        for email, decided in sorted(r["addresses"].items()):
            print(f"    {email}: " + (f"decided for {decided}" if decided else "contested"))
        for item in items.get((r["source"], r["signal"]), ()):
            print(f"    {item.item_id} ({item.status}) waits for this answer")
    try:
        conflicts = conn.execute(
            "SELECT identifier_type, identifier_value, GROUP_CONCAT(DISTINCT existing_contact_id),"
            " GROUP_CONCAT(DISTINCT new_contact_id) FROM identifier_conflicts"
            " WHERE resolved_contact_id IS NULL GROUP BY identifier_type, identifier_value").fetchall()
    except sqlite3.OperationalError:     # contacts tables not created yet
        conflicts = []
    print(f"Identifier conflicts: {len(conflicts)}")
    for r in conflicts:
        print(f"  {r[0]}:{r[1]} claimed by {r[2]}, {r[3]}")
    handed = report.handoffs(conn)
    print(f"Work items handed to a person: {len(handed)}")
    for h in handed:
        print(f"  {h.item_id} (from {h.source}/{h.canonical}, since {h.since}): {h.statement}")
        for reason in h.reasons or ("no reason was recorded",):
            print(f"    reason: {reason}")
    waiting = report.waiting_on_person(conn)
    print(f"Work items waiting for an approval: {waiting['approvals']}")
    unset = report.configuration(conn)
    print(f"Configuration only the owner settles: {len(unset)}")
    for what in unset:
        print(f"  {what}")
    from olo.waits.health import escalated
    gaps = escalated(conn)
    print(f"Messages whose missing information never arrived: {len(gaps)}")
    for g in gaps:
        print(f"  {g.missing.source}/{g.missing.canonical}: not known: {g.words}"
              f" (sent {g.at}, {g.ref})")


def _cmd_resolve_identity(args: argparse.Namespace) -> None:
    from olo.operator import assign_signal_identity
    conn = _conn()
    did = assign_signal_identity(conn, _grant(conn, args.operator), args.source, args.signal,
                                 args.contact, reason=args.reason, now=_now(),
                                 address=args.address)
    result = conn.execute("SELECT result FROM operator_decisions WHERE id=?", (did,)).fetchone()[0]
    print(f"Decision {did}: {args.source}/{args.signal} → {args.contact} ({result})")


def _cmd_resolve_identifier(args: argparse.Namespace) -> None:
    from olo.operator import resolve_identifier
    conn = _conn()
    did = resolve_identifier(conn, _grant(conn, args.operator), args.type, args.value,
                             args.contact, reason=args.reason, now=_now())
    print(f"Decision {did}: {args.type}:{args.value} → {args.contact}")


def register(subs) -> None:
    """Add the operator, review and resolve sub-commands to `hermes olo`."""
    op = subs.add_parser("operator", help="Manage who may decide identity questions")
    op_subs = op.add_subparsers(dest="operator_cmd")
    en = op_subs.add_parser("enroll", help="Enrol an operator (passphrase prompted)")
    en.add_argument("--name", required=True)
    en.add_argument("--by", help="An existing operator authorizing the enrolment")
    en.set_defaults(func=_cmd_enroll)
    rv = op_subs.add_parser("revoke", help="Revoke an operator")
    rv.add_argument("--name", required=True)
    rv.add_argument("--by", required=True)
    rv.add_argument("--reason", required=True)
    rv.set_defaults(func=_cmd_revoke)

    review = subs.add_parser("review", help="List what waits for a person: identity questions, handed-off"
                                               " work, configuration and missing information")
    review.set_defaults(func=_cmd_review)

    res = subs.add_parser("resolve", help="Record an operator decision")
    res_subs = res.add_subparsers(dest="resolve_cmd")
    idn = res_subs.add_parser("identity", help="Settle an ambiguous signal's customer")
    idn.add_argument("--source", required=True)
    idn.add_argument("--signal", required=True)
    idn.add_argument("--contact", required=True)
    idn.add_argument("--reason", required=True)
    idn.add_argument("--operator", required=True)
    idn.add_argument("--address", help="The contested address decided, when the contact "
                                       "claims more than one on the signal")
    idn.set_defaults(func=_cmd_resolve_identity)
    idf = res_subs.add_parser("identifier", help="Assign a conflicted identifier")
    idf.add_argument("--type", required=True, choices=("email", "phone"))
    idf.add_argument("--value", required=True)
    idf.add_argument("--contact", required=True)
    idf.add_argument("--reason", required=True)
    idf.add_argument("--operator", required=True)
    idf.set_defaults(func=_cmd_resolve_identifier)
