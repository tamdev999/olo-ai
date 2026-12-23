"""Olo AI — `hermes olo` CLI subcommands (M1 + M2).

§6.1, §7.1, §7.2: setup, status, google connect/status/disconnect,
checkpoint reset.

No side effects at import time.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# ── Validation patterns (must stay in sync with olo.signals) ─────────────────
_SOURCE_RE = re.compile(r"^[a-z0-9_]{1,32}$")
_OPTION_KEY_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_ALIAS_RE = re.compile(r"^[a-z0-9]{1,16}$")

# ── Gmail/Calendar schedule strings (§7.1) ────────────────────────────────────
_GMAIL_SCHEDULE = "every 5m"
_GCAL_SCHEDULE = "every 15m"


# ── Status ────────────────────────────────────────────────────────────────────

def _cmd_status(args: argparse.Namespace) -> None:
    """Print DB path, schema version, checkpoint, lease, signal counts, last 5 runs."""
    from hermes_constants import get_hermes_home
    from olo.paths import db_path
    from olo.store import connect, migrate

    home = get_hermes_home()
    db = db_path()
    print("Olo AI status")
    print(f"  Home:    {home}")
    print(f"  DB:      {db}")

    # Connected Google accounts
    try:
        from olo.google.credentials import list_accounts, load_credentials, email_hash
        accounts = list_accounts()
        if accounts:
            print("  Google accounts:")
            for alias in accounts:
                try:
                    creds = load_credentials(alias)
                    print(
                        f"    {alias}: email_hash={email_hash(creds.email_address)[:12]}…"
                        f"  scopes={creds.scope_labels()}"
                    )
                except Exception as e:
                    print(f"    {alias}: ERROR ({e})")
    except ImportError:
        pass

    if not db.exists():
        print("  (database not yet initialised — run `hermes olo setup --source <name>`)")
        return

    conn = connect(db)
    migrate(conn)

    row = conn.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
    version = row["version"] if row else "?"
    print(f"  Schema:  v{version}")

    sources = conn.execute("SELECT DISTINCT source FROM sync_checkpoints").fetchall()
    if not sources:
        print("  Sources: (none)")
    else:
        for s_row in sources:
            src = s_row["source"]
            cp = conn.execute(
                "SELECT cursor FROM sync_checkpoints WHERE source=?", (src,)
            ).fetchone()
            cursor = cp["cursor"] if cp else "None"
            # Show phase for Google sources
            phase_str = _cursor_phase_str(cursor)
            n = conn.execute(
                "SELECT COUNT(*) AS n FROM signals WHERE source=? AND kind<>'clock.due'", (src,)
            ).fetchone()["n"]
            lease = conn.execute(
                "SELECT run_id, owner, expires_at FROM source_leases WHERE source=?",
                (src,),
            ).fetchone()
            lease_str = (
                f"lease held by {lease['run_id']} ({lease['owner']}) until {lease['expires_at']}"
                if lease else "no lease"
            )
            print(f"  Source:  {src}")
            print(f"    cursor={phase_str}  signals={n}  {lease_str}")

    runs = conn.execute(
        "SELECT id, source, status, started_at, batches, inserted, error"
        " FROM ingest_runs ORDER BY rowid DESC LIMIT 5"       # the clock may step back
    ).fetchall()
    if runs:
        print("  Last runs:")
        for r in runs:
            err = f"  error={r['error']!r}" if r["error"] else ""
            print(
                f"    [{r['status']:12s}] {r['source']} {r['id'][:8]}…"
                f" batches={r['batches']} inserted={r['inserted']}{err}"
            )

    from olo.operator import attach_secrets
    attach_secrets(conn)  # the owner's own store; moves verifiers out of an older olo.db
    _print_health(conn)
    conn.close()
    from olo.hermes_plugin.cli_agent import report
    report(apply=False)


def _print_health(conn) -> None:
    """Stage health, backlog and every condition needing attention (olo.health)."""
    import json as _json
    from datetime import UTC, datetime

    from olo.health import assess, backlog

    rows = conn.execute(
        "SELECT source, stage, status, last_success_at, last_attempt_at, consecutive_failures"
        " FROM pipeline_health ORDER BY source, stage").fetchall()
    if rows:
        print("  Pipeline health:")
        for r in rows:
            print(f"    {r['source']}/{r['stage']:<10s} {r['status']:<9s}"
                  f" last_ok={r['last_success_at'] or 'never'}"
                  f" last_attempt={r['last_attempt_at']}"
                  + (f" failures={r['consecutive_failures']}" if r['consecutive_failures'] else ""))
    b = backlog(conn)
    print("  Backlog:")
    print(f"    identity={_json.dumps(b['identity'], sort_keys=True)}")
    print(f"    commitment={_json.dumps(b['commitment'], sort_keys=True)}")
    print(f"    projection_outbox={_json.dumps(b['projection_outbox'], sort_keys=True)}"
          f" in_flight={b['operations_in_flight']} ledger_unprojected={b['ledger_unprojected']}")
    if b["mailbox_states"]:
        print(f"    mailbox={_json.dumps(b['mailbox_states'], sort_keys=True)}")
    if b["purged_copies_removed"]:
        print(f"    purged_copies_removed={b['purged_copies_removed']} (content you had purged,"
              " stored again by an earlier version)")
    if any(b["purged"].values()):
        print(f"    purged={_json.dumps(b['purged'], sort_keys=True)} (written from content you"
              " purged: withheld; restatements wait for scheduled work)")
    _print_work(b)
    proc = b["processing"]
    print(f"    incomplete={_json.dumps({k: v for k, v in proc['incomplete'].items() if v}, sort_keys=True)}"
          f" permanent={_json.dumps({k: v for k, v in proc['permanent'].items() if v}, sort_keys=True)}"
          + (" (hermes olo retry)" if any(proc["permanent"].values()) else ""))
    if any(proc["awaiting_operator"].values()):
        print(f"    awaiting_operator={_json.dumps(proc['awaiting_operator'], sort_keys=True)}"
              f" operators={'unknown' if b['operators'] is None else b['operators']}"
              " (review: hermes olo review)")
    from olo.hindsight_service import service_status
    try:
        hs = service_status(conn)
    except Exception:  # health: allow BLE001 -- status must print even with a broken service table
        hs = None
    if hs and hs["status"] == "not_started" and conn.execute(
            "SELECT 1 FROM hindsight_service WHERE id=1").fetchone():
        print("  Hindsight: supervisor configured, never run"
              " (schedule it: hermes olo setup ... --schedule)")
    elif hs and hs["status"] != "not_started":
        last = hs["events"][0] if hs["events"] else {}
        print(f"  Hindsight: {hs['status']} pid={hs['pid'] or '-'} alive={hs['alive']}"
              f" failures={hs['failures']} last_healthy={hs['last_healthy_at'] or 'never'}"
              + (f" last_event={last.get('event')}@{last.get('at')}" if last else ""))
    conditions = assess(conn, datetime.now(UTC))
    if conditions:
        print("  Attention:")
        for c in conditions:
            print(f"    [{c.severity.upper()}] {c.stage}: {c.message}")
    else:
        print("  Attention: none")


def _print_work(b: dict) -> None:
    """What is owed: decisions, commitment outcomes, missing information; and work items."""
    import json as _json
    work, info = b["work"], b["missing_information"]
    print(f"    work_items={_json.dumps(work['items'], sort_keys=True)}"
          f" due_signals={_json.dumps(work['clock'], sort_keys=True)}")
    print(f"    decisions={_json.dumps(work['undecided'], sort_keys=True)}")
    owed = {k: v for k, v in b["commitments"].items() if v}
    if owed:
        print(f"    commitment_outcomes={_json.dumps(owed, sort_keys=True)}")
    if info["gaps"]:
        counts = {k: info[k] for k in ("waiting", "unresolved", "escalated", "oldest")}
        print(f"    missing_information={_json.dumps(counts, sort_keys=True)}")
    print(f"    jev={work['jev']['version']} may_dismiss={work['jev']['may_dismiss']}")


def _cursor_phase_str(cursor: str) -> str:
    """Human-readable phase description for a cursor string."""
    if cursor is None or cursor == "None":
        return "bootstrap"
    try:
        import json
        d = json.loads(cursor)
        phase = d.get("phase", "?")
        if phase == "full":
            return f"full(time_min={d.get('time_min','?')[:10]})"
        if phase == "incr":
            tok = d.get("sync_token", "?")[:12]
            return f"incr(token={tok}…)"
        return phase
    except Exception:
        # Gmail: plain historyId string
        return f"historyId={cursor}"


# ── Setup ─────────────────────────────────────────────────────────────────────

#: setup flag -> (runner flag, kind).  The runner accepts the same names.
_S5_FLAGS: tuple[tuple[str, str], ...] = (
    ("business_id", "--business-id"), ("bank_id", "--bank-id"),
    ("projection_max_docs", "--projection-max-docs"),
    ("projection_max_prose_docs", "--projection-max-prose-docs"),
    ("projection_budget_usd", "--projection-budget-usd"),
    ("hindsight_registry", "--hindsight-registry"),
    ("business_bank_id", "--business-bank-id"), ("enforced_config", "--enforced-config"),
)


def _s5_argv(args: argparse.Namespace, conn) -> list[str]:
    """Runner arguments that enable the S5 stages, validated now.

    Validation is the runner's own activation (olo.activation.activate), so a
    shim is only written for a configuration the scheduled worker will
    accept.  Nothing is enabled unless asked; key files are referenced by
    path, never copied.
    """
    from olo.activation import ActivationError, ActivationRequest, activate
    from olo.store import utc_now
    from olo.signals import format_utc

    enable_c = bool(getattr(args, "enable_commitments", False))
    enable_p = bool(getattr(args, "enable_projection", False))
    if not (enable_c or enable_p):
        stray = [flag for name, flag in _S5_FLAGS if getattr(args, name, None) is not None]
        if stray or getattr(args, "own_email", None):
            print("olo setup: S5 options given without --enable-commitments or "
                  f"--enable-projection: {', '.join(stray) or '--own-email'}", file=sys.stderr)
            sys.exit(1)
        return []
    request = ActivationRequest(
        business_id=args.business_id, enable_commitments=enable_c, enable_projection=enable_p,
        bank_id=args.bank_id,
        projection_max_docs=args.projection_max_docs,
        projection_max_prose_docs=args.projection_max_prose_docs,
        projection_budget_usd=args.projection_budget_usd,
        own_emails=tuple(args.own_email or ()), hindsight_registry=args.hindsight_registry,
        business_bank_id=args.business_bank_id, enforced_config=args.enforced_config,
    )
    from olo.hindsight.lease import ProjectionBusy, projection_lease
    from olo.store import LeaseLost
    try:
        # Activation binds this business's banks: projection bookkeeping, so it holds the
        # business's projection lease (Fable F1), renewed inside its write.
        if enable_p:
            import getpass
            with projection_lease(conn, f"operator:{getpass.getuser()}") as lease:
                activate(request, conn, format_utc(utc_now()), lease=lease)
        else:
            activate(request, conn, format_utc(utc_now()))
    except ProjectionBusy as exc:
        print(f"olo setup: projection busy: {exc}", file=sys.stderr)
        sys.exit(1)
    except LeaseLost as exc:
        print(f"olo setup: the projection lease was taken during setup: {exc}", file=sys.stderr)
        sys.exit(1)
    except ActivationError as exc:
        print(f"olo setup: S5 activation refused: {exc}", file=sys.stderr)
        sys.exit(1)
    argv: list[str] = []
    if enable_c:
        argv.append("--enable-commitments")
    if enable_p:
        argv.append("--enable-projection")
    for name, flag in _S5_FLAGS:
        value = getattr(args, name, None)
        if value is not None:
            argv += [flag, str(value)]
    for email in args.own_email or ():
        argv += ["--own-email", email]
    return argv


def _cmd_setup(args: argparse.Namespace) -> None:
    """Migrate DB, install shim script, print cron create command."""
    from hermes_constants import get_hermes_home
    from olo.adapters import ADAPTERS, _ensure_registry
    from olo.paths import db_path
    from olo.store import connect, migrate, _audit, utc_now

    source: str = args.source

    if not _SOURCE_RE.match(source):
        print(
            f"olo setup: invalid --source {source!r}: "
            f"must match ^[a-z0-9_]{{1,32}}$",
            file=sys.stderr,
        )
        sys.exit(1)

    _ensure_registry()
    if source not in ADAPTERS:
        known = ", ".join(sorted(ADAPTERS))
        print(
            f"olo setup: unknown --source {source!r}. Known adapters: {known}",
            file=sys.stderr,
        )
        sys.exit(1)

    options: dict[str, str] = {}
    for item in (args.option or []):
        if "=" not in item:
            print(f"olo setup: bad --option {item!r} (expected key=value)", file=sys.stderr)
            sys.exit(1)
        k, _, v = item.partition("=")
        if not _OPTION_KEY_RE.match(k):
            print(
                f"olo setup: invalid option key {k!r}: "
                f"must match ^[a-z0-9_]{{1,64}}$",
                file=sys.stderr,
            )
            sys.exit(1)
        options[k] = v

    # For gmail/gcal, verify the account is connected and has the required scope
    alias = options.get("account", "")
    if source in ("gmail", "gcal") and alias:
        try:
            from olo.google.credentials import load_credentials, GMAIL_READONLY_SCOPE
            creds = load_credentials(alias)
            # Accept both legacy (gmail.metadata) and M2b (gmail.readonly) scopes
            if source == "gmail" and not creds.has_gmail_scope():
                print(
                    f"olo setup: account {alias!r} has no Gmail scope. "
                    f"Run: hermes olo google connect --account {alias}",
                    file=sys.stderr,
                )
                sys.exit(1)
            if source == "gcal" and not creds.has_calendar_scope():
                print(
                    f"olo setup: account {alias!r} has no calendar scope. "
                    f"Run: hermes olo google connect --account {alias}",
                    file=sys.stderr,
                )
                sys.exit(1)
        except FileNotFoundError:
            print(
                f"olo setup: account {alias!r} is not connected. "
                f"Run: hermes olo google connect --account {alias}",
                file=sys.stderr,
            )
            sys.exit(1)
    elif source in ("gmail", "gcal") and not alias:
        print(
            f"olo setup: --source {source} requires --option account=<alias>",
            file=sys.stderr,
        )
        sys.exit(1)

    db = db_path()
    conn = connect(db)
    migrate(conn)
    # The tables readers expect exist before the first ingest run: contacts and
    # identity conflicts, the ledger, the operator tables.
    from olo.adapters.contacts import migrate_contacts
    from olo.operator import migrate as migrate_ledger_and_operator
    from olo.memory.schema import migrate as migrate_memory
    migrate_contacts(conn)
    migrate_ledger_and_operator(conn)
    migrate_memory(conn)

    scripts_dir = get_hermes_home() / "scripts"
    scripts_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

    # §7.1: shim name includes account for gmail/gcal
    if source in ("gmail", "gcal") and alias:
        shim_name = f"olo_monitor_{source}_{alias}.py"
        cron_name = f"olo-{source}-{alias}"
    else:
        shim_name = f"olo_monitor_{source}.py"
        cron_name = f"olo-{source}"

    shim_path = scripts_dir / shim_name

    if shim_path.exists() and not getattr(args, "force", False):
        print(
            f"olo setup: {shim_path} already exists. Use --force to overwrite.",
            file=sys.stderr,
        )
        sys.exit(1)

    import os
    from olo.hermes_plugin.schedule import code_root
    repo_root = code_root()
    parts: list[str] = [repr("--source"), repr(source)]
    for k, v in options.items():
        parts += [repr("--option"), repr(f"{k}={v}")]
    parts += [repr(a) for a in _page_argv(args)]
    parts += [repr(a) for a in _s5_argv(args, conn)]
    argv_literal = "[" + ", ".join(parts) + "]"

    from olo.hermes_plugin.schedule import shim_source, write_shim
    write_shim(shim_path, shim_source(
        repo_root, f"import olo.runner as _r\n\nraise SystemExit(_r.main({argv_literal}))\n"))
    supervisor = _setup_supervisor(args, conn, scripts_dir, repo_root)

    conn.execute("BEGIN IMMEDIATE")
    try:
        _audit(conn, "cli:setup", "setup.completed", {
            "source": source,
            "options": options,
            "shim": str(shim_path),
        }, now=utc_now())
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    conn.close()

    # §7.1: schedule strings
    schedule_str = _GMAIL_SCHEDULE if source == "gmail" else (
        _GCAL_SCHEDULE if source == "gcal" else "every 15m"
    )
    jobs = [(cron_name, schedule_str, shim_name)]
    if supervisor is not None:
        jobs.append(supervisor)

    print(f"olo setup: DB migrated, shim installed at {shim_path}")
    if supervisor is not None:
        print(f"olo setup: Hindsight supervisor shim installed at {scripts_dir / supervisor[2]}")
    # This profile now holds a business's data: its agent gets only the Olo read tools.
    from olo.hermes_plugin.cli_agent import report
    report(apply=True)
    print()
    if getattr(args, "schedule", False):
        from olo.hermes_plugin.schedule import ensure_job
        for name, every, script in jobs:
            job_id, action = ensure_job(name, every, script)
            print(f"cron job {name} ({every}, {script}): {action} [{job_id}]")
        return
    # Pinned to this interpreter as --schedule pins them: from an install, its bin/python3
    # (independent audit N5); without it a job runs whatever python the scheduler finds.
    import shlex
    print("Add cron jobs (or re-run with --schedule):")
    for name, every, script in jobs:
        print(f"  hermes cron create {shlex.quote(every)} --name {shlex.quote(name)}"
              f" --script {shlex.quote(script)} --no-agent --deliver local"
              f" --interpreter {shlex.quote(sys.executable)}")


# ── Google connect ─────────────────────────────────────────────────────────────

def _cmd_google_connect(args: argparse.Namespace) -> None:
    """OAuth connect for a Google account (initial connect or --upgrade to M2b scopes)."""
    alias: str = args.account
    client_secret_file: str = args.client_secret_file
    manual: bool = getattr(args, "manual", False)
    prod: bool = getattr(args, "production", False)
    upgrade: bool = getattr(args, "upgrade", False)
    revoke_first: bool = getattr(args, "revoke_first", False)

    if revoke_first and not upgrade:
        print("olo google connect: --revoke-first requires --upgrade", file=sys.stderr)
        sys.exit(1)

    if not _ALIAS_RE.match(alias):
        print(
            f"olo google connect: invalid alias {alias!r}: "
            f"must match ^[a-z0-9]{{1,16}}$",
            file=sys.stderr,
        )
        sys.exit(1)

    # Load client secrets
    import json as _json
    try:
        raw = Path(client_secret_file).read_text(encoding="utf-8")
        secret_data = _json.loads(raw)
    except Exception as e:
        print(f"olo google connect: cannot read client secret file: {e}", file=sys.stderr)
        sys.exit(1)

    # Support both "installed" and "web" key layouts
    app = secret_data.get("installed") or secret_data.get("web") or secret_data
    client_id = app.get("client_id", "")
    client_secret = app.get("client_secret", "")
    if not client_id or not client_secret:
        print(
            "olo google connect: client secret file missing client_id or client_secret",
            file=sys.stderr,
        )
        sys.exit(1)

    oauth_status = "production" if prod else "testing"

    # ── M2b upgrade path ──────────────────────────────────────────────────────
    if upgrade:
        from olo.google.oauth import upgrade_credentials

        def _connect_fn(scopes):
            """Obtain consent for *scopes*; return (code, api_base_override)."""
            from olo.google.oauth import (
                build_auth_url, connect_loopback, await_loopback_code,
                parse_manual_redirect,
            )
            if manual:
                import socket
                with socket.socket() as s:
                    s.bind(("127.0.0.1", 0))
                    port = s.getsockname()[1]
                redirect_uri = f"http://127.0.0.1:{port}/"
                auth_url, pending = build_auth_url(client_id, redirect_uri, scopes)
                print(f"\nOpen this URL in your browser:\n\n  {auth_url}\n")
                print("After authorising, paste the full redirect URL here:")
                try:
                    pasted = input("> ").strip()
                except (EOFError, KeyboardInterrupt):
                    raise RuntimeError("Upgrade cancelled by user.")
                code = parse_manual_redirect(pasted, pending)
                if code is None:
                    raise RuntimeError("Authorisation failed or state mismatch.")
                return code, None
            else:
                auth_url, pending, port = connect_loopback(
                    client_id, client_secret, alias, scopes,
                )
                print(f"\nOpen this URL in your browser:\n\n  {auth_url}\n")
                print(
                    f"Waiting for redirect on http://127.0.0.1:{port}/ (300s timeout)..."
                )
                code = await_loopback_code(pending, port)
                if code is None:
                    raise RuntimeError("Upgrade consent timed out or access denied.")
                return code, None

        result = upgrade_credentials(
            alias,
            revoke_first=revoke_first,
            connect_fn=_connect_fn,
            oauth_publishing_status=oauth_status,
        )

        if result.success:
            print(f"\nUpgrade complete for account {alias!r}.")
            print("  scope_profile = full_v1")
            print("  Existing checkpoints preserved — no reset needed.")
            if oauth_status == "testing":
                print("  Warning: Testing-mode tokens expire 7 days after consent.")
        else:
            if result.scope_union and result.needs_revoke_first:
                print(
                    f"\nolo google connect --upgrade: Google returned both old and new scopes "
                    f"in the same grant (scope_union).\n"
                    f"Rerun with --revoke-first to clear the existing project grant first:\n\n"
                    f"  hermes olo google connect --account {alias} "
                    f"--client-secret-file {client_secret_file} "
                    f"--upgrade --revoke-first\n",
                    file=sys.stderr,
                )
            else:
                print(
                    f"olo google connect --upgrade: failed — {result.reason}",
                    file=sys.stderr,
                )
            sys.exit(1)
        return

    # ── Standard initial connect path ─────────────────────────────────────────
    # P1-C: new accounts connect with M2b scopes (REQUIRED_SCOPES_V2) by default.
    # Warn if the account already has credentials — connecting again will update scopes.
    from olo.google.credentials import REQUIRED_SCOPES_V2, credential_lock, save_credentials
    from olo.google.oauth import (
        connect_loopback, await_loopback_code,
        build_auth_url, parse_manual_redirect,
        exchange_code,
    )

    scopes = REQUIRED_SCOPES_V2

    # Warn if account already connected (connecting again replaces existing creds)
    try:
        from olo.google.credentials import load_credentials
        existing = load_credentials(alias)
        if existing.is_legacy_profile():
            print(
                f"\nNote: account {alias!r} already has legacy (M2) credentials. "
                "Connecting again will upgrade to M2b scopes. "
                "Use --upgrade to preserve checkpoints.",
            )
        else:
            print(
                f"\nNote: account {alias!r} is already connected. Connecting again "
                "will replace the existing credentials.",
            )
    except FileNotFoundError:
        pass  # new account — no warning needed

    if manual:
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        redirect_uri = f"http://127.0.0.1:{port}/"
        auth_url, pending = build_auth_url(client_id, redirect_uri, scopes)
        print(f"\nOpen this URL in your browser:\n\n  {auth_url}\n")
        print("After authorising, paste the full redirect URL here:")
        try:
            pasted = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nCancelled.", file=sys.stderr)
            sys.exit(1)
        code = parse_manual_redirect(pasted, pending)
        if code is None:
            print("olo google connect: authorisation failed or state mismatch.", file=sys.stderr)
            sys.exit(1)
    else:
        auth_url, pending, port = connect_loopback(client_id, client_secret, alias, scopes)
        print(f"\nOpen this URL in your browser:\n\n  {auth_url}\n")
        print(f"Waiting for redirect on http://127.0.0.1:{port}/ (300s timeout)...")
        code = await_loopback_code(pending, port)
        if code is None:
            print("olo google connect: timeout or access denied.", file=sys.stderr)
            sys.exit(1)

    try:
        creds = exchange_code(
            code, pending, client_id, client_secret, alias,
            oauth_publishing_status=oauth_status,
        )
    except ValueError as e:
        print(f"olo google connect: {e}", file=sys.stderr)
        sys.exit(1)

    with credential_lock(alias):
        save_credentials(creds)

    # Audit
    from olo.paths import db_path
    from olo.store import connect, migrate, _audit, utc_now
    from olo.google.credentials import email_hash
    db = db_path()
    conn = connect(db)
    migrate(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        _audit(conn, "cli:google", "google.connected", {
            "alias": alias,
            "email_hash": email_hash(creds.email_address),
            "scopes": sorted(creds.granted_scopes),
        }, now=utc_now())
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
    conn.close()

    print(f"\nConnected account {alias!r} (scopes: {creds.scope_labels()})")
    if oauth_status == "testing":
        print("  Warning: Testing-mode tokens expire 7 days after consent.")
        print("  Run 'hermes olo google connect' again weekly to reconnect.")


def _cmd_google_status(args: argparse.Namespace) -> None:
    """Show connected Google accounts."""
    check: bool = getattr(args, "check", False)

    try:
        from olo.google.credentials import list_accounts, load_credentials, email_hash
        from datetime import datetime, UTC, timedelta
    except ImportError:
        print("olo google status: google module not available", file=sys.stderr)
        sys.exit(1)

    accounts = list_accounts()
    if not accounts:
        print("No connected Google accounts.")
        return

    for alias in accounts:
        try:
            creds = load_credentials(alias)
        except Exception as e:
            print(f"  {alias}: ERROR loading credentials: {e}")
            continue

        profile_str = creds.scope_profile or "legacy_v1"
        print(f"  {alias}:")
        print(f"    email_hash:    {email_hash(creds.email_address)}")
        print(f"    scopes:        {creds.scope_labels()}")
        print(f"    scope_profile: {profile_str}")
        print(f"    status:        {creds.oauth_publishing_status}")

        # Expiry warning for testing mode
        if creds.oauth_publishing_status == "testing":
            expiry = creds.refresh_token_issued_at + timedelta(days=7)
            now = datetime.now(UTC)
            remaining = (expiry - now).total_seconds()
            if remaining <= 0:
                print("    expiry:     EXPIRED — reconnect now")
            elif remaining < 48 * 3600:
                hrs = remaining / 3600
                print(f"    expiry:     WARNING — expires in {hrs:.1f}h (reconnect soon)")
            else:
                days = remaining / 86400
                print(f"    expiry:     {days:.1f} days remaining")

        if check:
            try:
                from olo.google.oauth import refresh_access_token
                from olo.google.credentials import GoogleAuthRevoked
                refresh_access_token(alias)
                print("    live check: OK (token refreshed)")
            except GoogleAuthRevoked as e:
                print(f"    live check: FAILED — {e}")
            except Exception as e:
                print(f"    live check: ERROR — {e}")


def _cmd_google_disconnect(args: argparse.Namespace) -> None:
    """Revoke and remove credentials for an account."""
    alias: str = args.account

    try:
        from olo.google.credentials import (
            load_credentials, remove_credentials, credential_lock,
        )
        from olo.google.oauth import refresh_access_token, revoke_token
    except ImportError:
        print("olo google disconnect: google module not available", file=sys.stderr)
        sys.exit(1)

    try:
        with credential_lock(alias):
            creds = load_credentials(alias)
            # Revoke (best effort)
            try:
                token = refresh_access_token(alias)
                revoke_token(token, api_base_override=creds.api_base_override)
            except Exception:
                pass
            remove_credentials(alias)
    except FileNotFoundError:
        print(f"olo google disconnect: account {alias!r} not connected", file=sys.stderr)
        sys.exit(1)

    # Audit
    from olo.paths import db_path
    from olo.store import connect, migrate, _audit, utc_now
    from olo.google.credentials import email_hash
    db = db_path()
    conn = connect(db)
    migrate(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        _audit(conn, "cli:google", "google.disconnected", {"alias": alias}, now=utc_now())
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
    conn.close()

    print(f"Disconnected account {alias!r}.")


# ── Checkpoint reset ───────────────────────────────────────────────────────────

def _cmd_checkpoint_reset(args: argparse.Namespace) -> None:
    """Reset sync checkpoint for a source (§7.2)."""
    source: str = args.source
    confirm: bool = getattr(args, "confirm", False)

    if not confirm:
        print(
            "olo checkpoint reset: requires --confirm flag to proceed.",
            file=sys.stderr,
        )
        sys.exit(1)

    from olo.paths import db_path
    from olo.store import connect, migrate, _audit, utc_now
    import hashlib as _hashlib
    import sqlite3

    db = db_path()
    conn = connect(db)
    migrate(conn)

    conn.execute("BEGIN IMMEDIATE")
    try:
        # Refuse if a live lease exists
        lease = conn.execute(
            "SELECT run_id, expires_at FROM source_leases WHERE source=?",
            (source,),
        ).fetchone()
        if lease:
            from datetime import datetime, UTC
            expires = datetime.fromisoformat(lease["expires_at"])
            if expires > datetime.now(UTC):
                conn.execute("ROLLBACK")
                print(
                    f"olo checkpoint reset: source {source!r} has an active lease "
                    f"(run_id={lease['run_id']}, expires={lease['expires_at']}). "
                    f"Wait for it to expire or finish.",
                    file=sys.stderr,
                )
                sys.exit(1)

        # Get old cursor for audit
        cp_row = conn.execute(
            "SELECT cursor FROM sync_checkpoints WHERE source=?", (source,)
        ).fetchone()
        old_cursor = cp_row["cursor"] if cp_row else None
        old_cursor_hash = (
            _hashlib.sha256(old_cursor.encode()).hexdigest()
            if old_cursor else None
        )

        # Delete checkpoint
        conn.execute("DELETE FROM sync_checkpoints WHERE source=?", (source,))

        # Fix 2: store the actual previous historyId (for Gmail sources) in the
        # audit so that gap recovery can reference it.  For non-numeric cursors
        # (e.g. backfill JSON or calendar cursor) store None for previous_history_id.
        previous_history_id: str | None = None
        if old_cursor and old_cursor.lstrip("-").isdigit():
            previous_history_id = old_cursor

        _audit(conn, "cli:checkpoint", "checkpoint.reset", {
            "source": source,
            "old_cursor_hash": old_cursor_hash,
            "previous_history_id": previous_history_id,
            "reason": "operator",
        }, now=utc_now())
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise

    conn.close()
    print(f"Checkpoint reset for source {source!r}. Next run will re-sync from scratch.")


# ── Backfill (P1-A) ───────────────────────────────────────────────────────────

def _cmd_backfill(args: argparse.Namespace) -> None:
    """Trigger Gmail full-content backfill (P1-A).

    Injects a backfill cursor so the next Gmail cron run scans all messages
    via messages.list and stores email.content blobs.  The existing historyId
    checkpoint is preserved as resume_history_id so incremental sync resumes
    normally after backfill completes.

    Mode is auto-detected if not supplied:
      - 'resume' if a numeric historyId checkpoint exists
      - 'gap'    if signals exist but no historyId (history expired)
      - 'bootstrap' otherwise (new account)

    --days N restricts the backfill to messages received within the last N days.
    Without --days the entire mailbox is scanned (after=0).
    """
    source: str = args.source
    mode: str | None = getattr(args, "mode", None)
    days: int | None = getattr(args, "days", None)

    if not source.startswith("gmail_"):
        print(
            f"olo backfill: backfill is only supported for gmail_* sources, "
            f"got {source!r}",
            file=sys.stderr,
        )
        sys.exit(1)

    from olo.paths import db_path
    from olo.store import connect, migrate, _audit, utc_now, get_checkpoint
    import json as _json

    db = db_path()
    conn = connect(db)
    migrate(conn)

    current_cursor = get_checkpoint(source, conn)

    # Auto-detect mode
    if mode is None:
        if current_cursor is not None:
            try:
                parsed = _json.loads(current_cursor)
                if isinstance(parsed, dict) and parsed.get("phase") == "backfill":
                    print(
                        f"olo backfill: source {source!r} already has a backfill cursor "
                        f"(mode={parsed.get('mode')!r}). Nothing to do."
                    )
                    conn.close()
                    return
            except (ValueError, _json.JSONDecodeError):
                pass  # plain historyId string — not a JSON cursor
            # Numeric historyId → resume mode
            if current_cursor is not None and current_cursor.lstrip("-").isdigit():
                mode = "resume"
            else:
                mode = "bootstrap"
        else:
            mode = "bootstrap"

    # N1 fix: resume_history_id must be a real historyId, never the string "0".
    # When mode=bootstrap (no existing numeric checkpoint), we must capture the
    # current mailbox historyId NOW so that after backfill completes, incremental
    # sync picks up from the correct point rather than attempting history.list(0)
    # which Google rejects with 400/404.
    if current_cursor and current_cursor.lstrip("-").isdigit():
        # Existing numeric historyId — use it directly
        resume_history_id = current_cursor
    else:
        # No checkpoint or non-numeric cursor — fetch live historyId from Gmail API
        from olo.google.credentials import load_credentials
        from olo.google.http import GoogleClient
        try:
            alias = source[len("gmail_"):]  # strip "gmail_" prefix
            creds = load_credentials(alias)
            gclient = GoogleClient(creds)
            profile = gclient.get_json("gmail", "/users/me/profile", [])
            live_hid = str(profile.get("historyId", ""))
            if not live_hid or not live_hid.isdigit():
                print(
                    f"olo backfill: could not obtain a live historyId for {source!r}. "
                    "Run the Gmail cron job once first to establish a checkpoint.",
                    file=sys.stderr,
                )
                conn.close()
                sys.exit(1)
            resume_history_id = live_hid
        except Exception as e:
            print(
                f"olo backfill: failed to fetch current historyId for {source!r}: {e}. "
                "Run the Gmail cron job once first to establish a checkpoint.",
                file=sys.stderr,
            )
            conn.close()
            sys.exit(1)

    # Fix 4: compute after_epoch from --days N; 0 means scan the entire mailbox.
    after_epoch = 0
    if days is not None and days > 0:
        import time as _time
        after_epoch = int(_time.time()) - days * 86400

    # Fix 5: for gap mode, record the previous cursor so the history gap is
    # traceable (previous_cursor = what was there before we injected the gap
    # backfill, restart_point = the live historyId we captured above).
    gap_meta: dict = {}
    if mode == "gap":
        gap_meta = {
            "previous_cursor": current_cursor,  # may be None
            "restart_point": resume_history_id,
        }

    backfill_cursor = _json.dumps({
        "phase": "backfill",
        "mode": mode,
        "after": after_epoch,
        "page_token": None,
        "resume_history_id": resume_history_id,
        **gap_meta,
    })

    conn.execute("BEGIN IMMEDIATE")
    try:
        if current_cursor is None:
            # Insert new checkpoint
            # We need a run_id reference; create a synthetic one
            import secrets as _sec
            fake_run_id = _sec.token_hex(16)
            conn.execute(
                "INSERT OR IGNORE INTO ingest_runs(id,source,owner,started_at,status)"
                " VALUES (?,?,'cli',datetime('now'),'succeeded')",
                (fake_run_id, source),
            )
            conn.execute(
                "INSERT INTO sync_checkpoints(source,cursor,updated_at,run_id)"
                " VALUES (?,?,datetime('now'),?)",
                (source, backfill_cursor, fake_run_id),
            )
        else:
            conn.execute(
                "UPDATE sync_checkpoints SET cursor=?,updated_at=datetime('now') WHERE source=?",
                (backfill_cursor, source),
            )
        _audit(conn, "cli:backfill", "backfill.started", {
            "source": source,
            "mode": mode,
            "resume_history_id": resume_history_id,
            "after_epoch": after_epoch,
            **({
                "previous_cursor_hash": __import__("hashlib").sha256(
                    (current_cursor or "").encode()
                ).hexdigest() if current_cursor else None,
                "restart_point": resume_history_id,
            } if mode == "gap" else {}),
        }, now=utc_now())
        conn.execute("COMMIT")
    except Exception:
        try: conn.execute("ROLLBACK")
        except Exception: pass
        raise

    conn.close()
    print(
        f"Backfill cursor set for source {source!r} (mode={mode!r}). "
        f"Run the Gmail cron job to start backfill."
    )


# ── Purge content (P1-A) ──────────────────────────────────────────────────────

def _cmd_replay_invitations(args: argparse.Namespace) -> None:
    """Fetch the calendar parts of stored invitations that lack them.

    Google's invitations hold the event's UID only in attachment-backed
    calendar parts; messages stored before Olo read them link to no calendar
    event.  olo.adapters.gmail_calendar.replay re-reads those messages (one
    request each, plus at most two for their calendar parts) under the source
    lease, as its own recorded run.  --dry-run lists them without any request.
    """
    source: str = args.source
    if not source.startswith("gmail_"):
        print(f"olo replay-invitations: only gmail_* sources, got {source!r}", file=sys.stderr)
        sys.exit(1)
    from olo.adapters.gmail_calendar import replay
    from olo.google.credentials import load_credentials
    from olo.google.http import GoogleClient
    from olo.paths import db_path
    from olo.store import connect, migrate, utc_now

    conn = connect(db_path())
    migrate(conn)
    client = None if args.dry_run else GoogleClient(load_credentials(source[len("gmail_"):]))
    report = replay(conn, source, client, owner="cli:replay-invitations", clock=utc_now,
                    max_messages=args.max_messages, dry_run=args.dry_run)
    conn.close()
    import json
    print(json.dumps({"source": source, "dry_run": args.dry_run, "run_id": report.run_id,
                      "candidates": report.candidates, "ingested": report.ingested,
                      "skipped": report.skipped, "inserted": report.inserted,
                      "duplicates": report.duplicates}, indent=2))


def _cmd_purge_content(args: argparse.Namespace) -> None:
    """Remove all stored content blobs for a source (P1-A).

    Deletes rows from content_blobs and records what the purge withholds of what was written from
    them (olo.purges.effects).  Does NOT remove the signal rows themselves.
    """
    source: str = args.source
    confirm: bool = getattr(args, "confirm", False)

    if not confirm:
        print(
            "olo purge-content: requires --confirm flag. "
            "This operation is irreversible.",
            file=sys.stderr,
        )
        sys.exit(1)

    from olo.paths import db_path
    from olo.purges import record_effects, summary
    from olo.signals import format_utc
    from olo.store import connect, migrate, _audit, utc_now

    db = db_path()
    conn = connect(db)
    migrate(conn)

    conn.execute("BEGIN IMMEDIATE")
    try:
        n = conn.execute(
            "SELECT COUNT(*) FROM content_blobs WHERE source=?", (source,)
        ).fetchone()[0]
        conn.execute("DELETE FROM content_blobs WHERE source=?", (source,))
        _audit(conn, "cli:purge", "content.purged", {
            "source": source,
            "blobs_removed": n,
        }, now=utc_now())
        record_effects(conn, format_utc(utc_now()))
        conn.execute("COMMIT")
    except Exception:
        try: conn.execute("ROLLBACK")
        except Exception: pass
        raise

    owed = summary(conn)["restatements_owed"]
    conn.close()
    print(f"Purged {n} content blob(s) for source {source!r}. What was written from them is no"
          f" longer shown; {owed} open work item(s) are owed a new statement.")


# ── Shim template ─────────────────────────────────────────────────────────────

def _page_argv(args: argparse.Namespace) -> list[str]:
    """Worker page bounds (--limit, --max-batches) for the shim, validated."""
    argv: list[str] = []
    for flag, value in (("--limit", getattr(args, "limit", None)),
                        ("--max-batches", getattr(args, "max_batches", None))):
        if value is None:
            continue
        if value < 1:
            print(f"olo setup: {flag} must be at least 1", file=sys.stderr)
            sys.exit(1)
        argv += [flag, str(value)]
    return argv


def _setup_supervisor(args: argparse.Namespace, conn, scripts_dir: Path,
                      repo_root: str):
    """With --enable-projection: configure this business's Hindsight service
    and install its supervisor shim; ``(job name, schedule, shim)`` or None."""
    if not getattr(args, "enable_projection", False):
        return None
    from hermes_constants import get_hermes_home
    from olo.hermes_plugin.schedule import (
        SUPERVISOR_SCHEDULE, shim_source, supervisor_job_name, supervisor_shim_name, write_shim)
    from olo.hindsight_service import configure
    from olo.signals import format_utc
    from olo.store import utc_now
    venv = args.hindsight_venv or str(get_hermes_home() / "olo" / "hindsight-venv")
    configure(conn, args.business_id, venv, format_utc(utc_now()),
              key_file=args.hindsight_llm_key_file, hf_home=args.hindsight_hf_home)
    name = supervisor_shim_name(args.business_id)
    write_shim(scripts_dir / name, shim_source(
        repo_root, "from olo.hindsight_service import supervise_main as _main\n\n"
                   "raise SystemExit(_main())\n"))
    return supervisor_job_name(args.business_id), SUPERVISOR_SCHEDULE, name


# ── Argparse setup ────────────────────────────────────────────────────────────

def setup_parser(subparser: argparse.ArgumentParser) -> None:
    """Wire `hermes olo <sub>` subcommands onto *subparser*."""
    subs = subparser.add_subparsers(dest="olo_cmd")

    # status
    status_p = subs.add_parser("status", help="Show Olo pipeline status")
    status_p.set_defaults(func=_cmd_status)

    # setup
    setup_p = subs.add_parser("setup", help="Initialise Olo pipeline for a source")
    setup_p.add_argument("--source", required=True, help="Adapter name")
    setup_p.add_argument(
        "--option", metavar="key=value", action="append",
        help="Adapter option (may be repeated)",
    )
    setup_p.add_argument("--force", action="store_true", help="Overwrite existing shim")
    setup_p.add_argument("--limit", type=int,
                         help="items per source page in each run (default 100)")
    setup_p.add_argument("--max-batches", type=int,
                         help="pages per run (default 50); bounds API calls per run")
    setup_p.add_argument("--schedule", action="store_true",
                         help="Create or update the Hermes cron jobs (idempotent by name)")
    s5 = setup_p.add_argument_group(
        "S5 stages (off by default; validated now and written into the shim)")
    s5.add_argument("--enable-commitments", action="store_true",
                    help="Record Calendar provider records in the ledger")
    s5.add_argument("--enable-projection", action="store_true",
                    help="Project signals and ledger state into the business's Hindsight bank")
    s5.add_argument("--business-id")
    s5.add_argument("--bank-id")
    s5.add_argument("--projection-max-docs", type=int)
    s5.add_argument("--projection-max-prose-docs", type=int)
    s5.add_argument("--projection-budget-usd", type=float)
    s5.add_argument("--own-email", action="append", default=[])
    s5.add_argument("--hindsight-registry")
    s5.add_argument("--business-bank-id",
                    help="the business bank (X1): owner facts, enforced configuration and "
                         "de-identified outcomes; never the counterparty bank")
    s5.add_argument("--enforced-config",
                    help="the executor's configuration file, read in place by the executor's "
                         "own parser and rendered into the business bank")
    s5.add_argument("--hindsight-venv",
                    help="Hindsight venv the supervisor runs (default $HERMES_HOME/olo/hindsight-venv)")
    s5.add_argument("--hindsight-llm-key-file",
                    help="owner-only file with HINDSIGHT_API_LLM_API_KEY (Hindsight provider deepseek)")
    s5.add_argument("--hindsight-hf-home", help="local model cache; Hindsight then runs offline")
    setup_p.set_defaults(func=_cmd_setup)

    # google (sub-group)
    google_p = subs.add_parser("google", help="Google account management")
    google_subs = google_p.add_subparsers(dest="google_cmd")

    # google connect
    gconn = google_subs.add_parser("connect", help="Connect a Google account")
    gconn.add_argument("--account", required=True, help="Account alias (a-z0-9, max 16)")
    gconn.add_argument(
        "--client-secret-file", required=True, dest="client_secret_file",
        help="Path to Google OAuth client secret JSON",
    )
    gconn.add_argument(
        "--manual", action="store_true",
        help="Paste redirect URL manually (headless hosts)",
    )
    gconn.add_argument(
        "--production", action="store_true",
        help="Mark as production OAuth status (not testing)",
    )
    gconn.add_argument(
        "--upgrade", action="store_true",
        help=(
            "Upgrade from M2 (gmail.metadata) to M2b (gmail.readonly + "
            "calendar.events.readonly + calendar.calendarlist.readonly) scopes. "
            "Preserves existing checkpoints. Use --revoke-first if Google returns "
            "scope_union (old and new scopes granted together)."
        ),
    )
    gconn.add_argument(
        "--revoke-first", action="store_true", dest="revoke_first",
        help=(
            "Only with --upgrade: revoke the existing token before requesting new "
            "scopes, then poll until invalid_grant is confirmed. Use when a plain "
            "--upgrade attempt returns a scope_union error."
        ),
    )
    gconn.set_defaults(func=_cmd_google_connect)

    # google status
    gstatus = google_subs.add_parser("status", help="Show connected Google accounts")
    gstatus.add_argument(
        "--check", action="store_true",
        help="Perform a live token refresh check",
    )
    gstatus.set_defaults(func=_cmd_google_status)

    # google disconnect
    gdisc = google_subs.add_parser("disconnect", help="Revoke and remove a Google account")
    gdisc.add_argument("--account", required=True, help="Account alias")
    gdisc.set_defaults(func=_cmd_google_disconnect)

    # checkpoint reset
    cpreset = subs.add_parser("checkpoint", help="Sync checkpoint operations")
    cpreset_subs = cpreset.add_subparsers(dest="checkpoint_cmd")
    cpreset_reset = cpreset_subs.add_parser("reset", help="Reset sync checkpoint for a source")
    cpreset_reset.add_argument("--source", required=True, help="Source name, e.g. gmail_acme")
    cpreset_reset.add_argument(
        "--confirm", action="store_true",
        help="Confirm the reset (required)",
    )
    cpreset_reset.set_defaults(func=_cmd_checkpoint_reset)

    # backfill (P1-A)
    backfill_p = subs.add_parser(
        "backfill",
        help="Trigger Gmail full-content backfill for an account",
    )
    backfill_p.add_argument(
        "--source", required=True,
        help="Gmail source name, e.g. gmail_acme",
    )
    backfill_p.add_argument(
        "--mode",
        choices=("bootstrap", "resume", "gap"),
        default=None,
        help=(
            "Backfill mode (default: auto-detected from checkpoint). "
            "bootstrap=scan all messages; resume=continue from existing checkpoint; "
            "gap=acknowledge an unrecoverable history gap then scan forward."
        ),
    )
    backfill_p.add_argument(
        "--days",
        type=int,
        default=None,
        metavar="N",
        help=(
            "Restrict backfill to messages received within the last N days "
            "(applies a Gmail after:<epoch> filter). "
            "Omit to scan the entire mailbox."
        ),
    )
    backfill_p.set_defaults(func=_cmd_backfill)

    replay_p = subs.add_parser(
        "replay-invitations",
        help="Read the calendar parts of stored Gmail invitations that lack them",
    )
    replay_p.add_argument("--source", required=True, help="Gmail source name, e.g. gmail_acme")
    replay_p.add_argument("--max-messages", type=int, default=50,
                          help="messages to re-read in this run (default 50; ≤3 requests each)")
    replay_p.add_argument("--dry-run", action="store_true",
                          help="list the messages from olo.db without any Google request")
    replay_p.set_defaults(func=_cmd_replay_invitations)

    # purge-content (P1-A)
    purge_p = subs.add_parser(
        "purge-content",
        help="Remove all stored content blobs for a source",
    )
    purge_p.add_argument(
        "--source", required=True,
        help="Source name, e.g. gmail_acme",
    )
    purge_p.add_argument(
        "--confirm", action="store_true",
        help="Confirm the purge (required; this operation is irreversible)",
    )
    purge_p.set_defaults(func=_cmd_purge_content)

    # operator workflow: operator / review / resolve (post-audit batch 3)
    from olo.hermes_plugin.cli_operator import register as _register_operator
    _register_operator(subs)
    # Hindsight lifecycle and recovery: hindsight / retry (post-audit batch 4)
    from olo.hermes_plugin.cli_hindsight import register as _register_hindsight
    _register_hindsight(subs)
    # the business agent's tool surface (M4)
    from olo.hermes_plugin.cli_agent import register as _register_agent
    _register_agent(subs)
    # the operator-approved draft (M4 batch 3)
    from olo.hermes_plugin.cli_actions import register as _register_actions
    _register_actions(subs)
    # the business agent started on a customer's new request (M4, ACTION_BOUNDARY §12)
    from olo.hermes_plugin.cli_trigger import register as _register_trigger
    _register_trigger(subs)
    # the work items waiting for preparation, in order (X2)
    from olo.hermes_plugin.cli_dispatch import register as _register_dispatch
    _register_dispatch(subs)
    # the owner's entry route to the business vault: owner / fact / profile (X1)
    from olo.hermes_plugin.cli_owner import register as _register_owner
    _register_owner(subs)
    # what the owner alone decides of a source: boundary / retry-policy / thread-timing /
    # source (X2)
    from olo.hermes_plugin.cli_source import register as _register_source
    _register_source(subs)


def handler(args: argparse.Namespace) -> None:
    """Dispatch to the chosen sub-command."""
    # Handle nested sub-parsers
    if getattr(args, "olo_cmd", None) == "google":
        func = getattr(args, "func", None)
        if func is None:
            print("usage: hermes olo google {connect,status,disconnect}", file=sys.stderr)
            sys.exit(1)
        func(args)
        return
    if getattr(args, "olo_cmd", None) == "checkpoint":
        func = getattr(args, "func", None)
        if func is None:
            print("usage: hermes olo checkpoint {reset}", file=sys.stderr)
            sys.exit(1)
        func(args)
        return
    func = getattr(args, "func", None)
    if func is None and getattr(args, "olo_cmd", None) == "actions":
        print("usage: hermes olo actions {connect,pending,status}",
              file=sys.stderr)
        sys.exit(1)
    if func is None and getattr(args, "olo_cmd", None) == "agent-trigger":
        print("usage: hermes olo agent-trigger {status}", file=sys.stderr)
        sys.exit(1)
    if func is None:
        print("usage: hermes olo {status,setup,google,checkpoint,backfill,purge-content,"
              "operator,review,resolve,hindsight,retry,agent-profile,link-ledger,actions,agent-trigger,"
              "dispatch,owner,fact,profile,boundary,retry-policy,thread-timing,source}",
              file=sys.stderr)
        sys.exit(1)
    func(args)
