"""Operator command line for the Google live acceptance run.

  python scripts/olo/m3/google_acceptance/run.py environment
  python scripts/olo/m3/google_acceptance/run.py preflight
  python scripts/olo/m3/google_acceptance/run.py sync [--max-requests 400]
  python scripts/olo/m3/google_acceptance/run.py replay-invitations [--dry-run] [--max-requests 30]
  python scripts/olo/m3/google_acceptance/run.py action <ID> [--by operator|seeder|real-identity|api-identity] [--note TEXT]
  python scripts/olo/m3/google_acceptance/run.py expire-cursor gmail|gcal
  python scripts/olo/m3/google_acceptance/run.py rerun
  python scripts/olo/m3/google_acceptance/run.py check [ID ...] [--recheck ID ...]
  python scripts/olo/m3/google_acceptance/run.py snapshot <ID>
  python scripts/olo/m3/google_acceptance/run.py --mode B --key-file F preflight-b
  python scripts/olo/m3/google_acceptance/run.py teardown
  python scripts/olo/m3/google_acceptance/run.py --run-id R real-plan
  python scripts/olo/m3/google_acceptance/run.py --run-id R linkage --label round1

Mode B (paid extraction, approval P5) runs the production extractor under
hard run caps (``--max-model-calls``, ``--max-usd``; mode_b.py), structured-only
projection (no Hindsight inference) and only in a home with no prose backlog;
``preflight-b`` checks all of it offline first.  ``snapshot <ID>`` records a
scenario's ledger state after a phase (B1's point-in-time invariants);
``linkage --label L`` records, read-only, what the ledger made of a
second-identity run so far (real_identity.linkage) in ``linkage.jsonl``.

``--run-id`` (default ``$OLO_ACCEPTANCE_RUN``) scopes actions, facts and checks
to one seeder run: a check sees only data tagged ``acc <run id>``.  Each
verdict is appended to ``verdicts.jsonl`` and reused by later ``check`` calls
for the same run and action, so later activity cannot rewrite it; ``--recheck``
evaluates a scenario again (both verdicts stay in the log).  Without a run id
the checks are unscoped, as before run ids existed.

Test data comes from the seeder project
(``python -m tests.olo.live_seed.acceptance_fixtures``) or by hand; ``action
--by`` records who produced it, and only ``--by real-identity`` (a genuine
second identity in its own web clients) or ``--by api-identity`` (one acting
through Google's API, tests.olo.live_seed.cross_account) lets a
second-identity scenario be evaluated (scenarios.py: evidence classes).
``check`` exits 0 accepted, 1 rejected, 2 incomplete, 4 accepted within scope.

``environment`` checks the host (user, network namespace, imports, loopback)
without reading credentials or contacting Google.  Every other command except
``teardown`` runs the preflight first and stops on a refusal.  ``sync`` runs both sources once through Olo's real worker with a
request budget and records Google's response shapes; the scheduled cron jobs
(E1–E6) run the same code unattended.  Evidence lands in
$OLO_ACCEPTANCE_EVIDENCE; credentials stay in the acceptance home.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from google_acceptance import guard, mode_b, scenarios
from google_acceptance.recorder import RecordingClient

BIZ = "accept"
BANK = f"olo-{BIZ}"
TEARDOWN = """\
Teardown (only steps 0 and 1 touch Google):
  0. python -m tests.olo.live_seed.acceptance_fixtures cleanup --run-id <run> --dry-run, then
     without --dry-run (root, seeder credentials): removes only this run's marked fixtures
  1. hermes olo google disconnect --account <alias>      # revokes the OAuth token
  2. hermes cron remove olo-gmail-<alias>; hermes cron remove olo-gcal-<alias>;
     hermes cron remove olo-hindsight-accept
  3. hermes olo hindsight stop
  4. Archive $OLO_ACCEPTANCE_EVIDENCE (no credentials are in it), then delete
     $OLO_ACCEPTANCE_HOME (credentials, olo.db, Hindsight data).
  5. Keep both Google Cloud projects and clients (Olo's and the seeder's) for
     the next run: they are reused, not recreated.
"""


def _now() -> str:
    from olo.signals import format_utc
    return format_utc(datetime.now(UTC))


def _json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else default


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True, default=str), encoding="utf-8")


def _scoped(doc: dict, run: str) -> dict:
    """The part of an evidence document (actions, facts) that belongs to *run*.

    Unscoped ("") is the top level, as written before run ids existed."""
    return doc.setdefault("runs", {}).setdefault(run, {}) if run else doc


def _verdicts(evidence: Path, run: str) -> dict:
    """The latest recorded verdict of each scenario of *run*."""
    path = evidence / "verdicts.jsonl"
    latest = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else ():
        v = json.loads(line)
        if v.get("run", "") == run:
            latest[v["id"]] = scenarios.Outcome(v["id"], v["status"], v["details"],
                                                v["checked_at"], v["action_at"],
                                                version=v.get("version", 1))
    return latest


def results_path(evidence: Path, run: str) -> Path:
    """Where a check's report goes: one file per run, so a later run's check
    never overwrites another run's results (``results.json`` is unscoped)."""
    if run and not (run.isascii() and run.isalnum()):
        raise SystemExit(f"run id must be letters and digits only, not {run!r}")
    return evidence / (f"results_{run}.json" if run else "results.json")


#: Verdicts that are recorded and reused; an error re-runs its check.
_RECORDED = ("passed", "passed_simulated", "failed")


def stale_cursor(source: str, raw: str | None) -> str:
    """The committed cursor made stale: Gmail's is a bare history id (string
    or number), Calendar's a composite whose incremental sync tokens are
    replaced by a long-expired one."""
    if source == "gmail":
        try:
            parsed = json.loads(raw or "")
        except ValueError:
            parsed = raw
        if isinstance(parsed, dict):
            raise SystemExit("gmail cursor is mid-backfill; let the backfill finish first")
        return "1"
    cur = json.loads(raw or "{}")
    for cal in (cur.get("cals") or {}).values():
        if isinstance(cal, dict) and cal.get("phase") == "incr":
            cal["sync_token"] = "CPDAlvWDx70CEPDAlvWDx70CGAU="   # long-expired form
    return json.dumps(cur)


def _preflight(env=os.environ, client_factory=None) -> guard.Preflight:
    pf = guard.run_preflight(env, client_factory=client_factory)
    if pf.settings is not None:
        _write(pf.settings.evidence / "preflight.json",
               {"at": _now(), "ok": pf.ok, "refusals": pf.refusals, "facts": pf.facts})
    if not pf.ok:
        for r in pf.refusals:
            print(f"REFUSED: {r}", file=sys.stderr)
        raise SystemExit(3)
    return pf


def _conn(pf: guard.Preflight):
    os.environ["HERMES_HOME"] = str(pf.settings.home)
    from olo.paths import db_path
    from olo.store import connect, migrate
    conn = connect(db_path())
    migrate(conn)
    return conn


def sync(pf: guard.Preflight, *, max_requests: int, limit: int, client_factory=None,
         mode: str = "A", key_file: str | None = None, run: str = "",
         caps: mode_b.Caps | None = None, deepseek_base_url: str | None = None) -> dict:
    """Both sources once through the real worker, budgeted and recorded.

    Mode B gives this sync's extraction Budget only what is left of the run's
    caps, and refuses once a cap is reached or while other prose awaits
    extraction.  ``deepseek_base_url`` exists for offline tests (a loopback
    fake); the command line never sets it."""
    from olo.activation import ActivationRequest, activate
    from olo.adapters.gcal import GcalAdapter
    from olo.adapters.gmail import GmailAdapter
    from olo.google.credentials import load_credentials
    from olo.google.http import GoogleClient
    from olo.runner import run_source

    s = pf.settings
    conn = _conn(pf)
    registry = s.home / "hindsight_port_registry.json"
    doc = _json(s.evidence / "facts.json", {})
    facts = _scoped(doc, run)
    calls = tokens = 0
    if mode == "B":
        if not run or caps is None:
            raise SystemExit("mode B needs a run id and its caps")
        calls, tokens = mode_b.allowance(caps, mode_b.usage(facts))
        if not calls:
            raise SystemExit(f"mode B cap reached for run {run}: {facts['mode_b']}")
        waiting = mode_b.backlog(conn, run)
        if waiting:
            raise SystemExit(f"mode B refused: {waiting} prose signals of other runs await extraction")
    act = activate(ActivationRequest(
        business_id=BIZ, enable_commitments=True, enable_projection=registry.exists(),
        bank_id=BANK if registry.exists() else None,
        extract_max_calls=calls, extract_max_tokens=tokens or None, deepseek_key_file=key_file,
        deepseek_base_url=deepseek_base_url,
        # Structured documents only, in both modes: prose retained to Hindsight
        # would run its LLM extraction and consolidation.
        projection_max_docs=50, projection_max_prose_docs=0,
        projection_budget_usd=0.5, own_emails=(s.account,),
        hindsight_registry=str(registry) if registry.exists() else None), conn, _now())
    client = RecordingClient((client_factory or GoogleClient)(load_credentials(s.alias)),
                             max_requests=max_requests)
    results = {}
    for adapter in (GmailAdapter({"account": s.alias}, client=client),
                    GcalAdapter({"account": s.alias, "lookback_days": "30"}, client=client)):
        r = run_source(adapter, db_path=None, limit=limit, max_batches=20,
                       commitment=act.commitment, projection=act.projection,
                       own_identifiers=act.own_identifiers)
        results[adapter.source] = {"status": r.status, "error": r.error, "fetched": r.fetched,
                                   "inserted": r.inserted, "commitment": r.commitment,
                                   "projection": {k: v for k, v in r.projection.items() if v}}
    if mode == "B":
        mode_b.record(mode_b.usage(facts), act.commitment.budget.report(), caps)
    facts["history_pages"] = max(facts.get("history_pages", 0), 1 + sum(
        1 for c in client.calls if c["path"] == "/users/me/history" and "pageToken" in c["params"]))
    facts["calendar_pages"] = max(facts.get("calendar_pages", 0), 1 + sum(
        1 for c in client.calls if c["path"].endswith("/events") and "pageToken" in c["params"]))
    _write(s.evidence / "facts.json", doc)
    client.save(s.evidence, _now())
    out = {"at": _now(), "run": run, "mode": mode, "requests": client.requests,
           "budget": max_requests, "runs": results,
           **({"model_usage": act.commitment.budget.report()} if mode == "B" else {})}
    with (s.evidence / "syncs.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(out, default=str) + "\n")
    return out


def replay_invitations(pf: guard.Preflight, *, max_requests: int, max_messages: int,
                       dry_run: bool, run: str = "", client_factory=None) -> dict:
    """Olo's explicit invitation replay (olo.adapters.gmail_calendar.replay)
    for the acceptance account, under a request budget, recorded like a sync."""
    from olo.adapters.gmail_calendar import replay
    from olo.google.credentials import load_credentials
    from olo.google.http import GoogleClient
    from olo.store import utc_now

    s = pf.settings
    conn = _conn(pf)
    client = None if dry_run else RecordingClient(
        (client_factory or GoogleClient)(load_credentials(s.alias)), max_requests=max_requests)
    r = replay(conn, f"gmail_{s.alias}", client, owner="acceptance:replay-invitations",
               clock=utc_now, max_messages=max_messages, dry_run=dry_run)
    out = {"at": _now(), "run": run, "dry_run": dry_run, "replay_run": r.run_id,
           "requests": client.requests if client else 0, "budget": max_requests,
           "candidates": r.candidates, "ingested": r.ingested, "skipped": r.skipped,
           "inserted": r.inserted, "duplicates": r.duplicates}
    if client is not None:
        client.save(s.evidence, _now())
        with (s.evidence / "replays.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(out) + "\n")
    return out


ACTORS = ("operator", "seeder", "real-identity", "api-identity")


def record_action(pf: guard.Preflight, sid: str, note: str, by: str = "operator",
                  run: str = "") -> None:
    known = {sc.id for sc in scenarios.SCENARIOS}
    if sid not in known:
        raise SystemExit(f"unknown scenario {sid!r}; known: {sorted(known)}")
    if by not in ACTORS:
        raise SystemExit(f"--by must be one of {ACTORS}")
    path = pf.settings.evidence / "actions.json"
    doc = _json(path, {})
    _scoped(doc, run)[sid] = {"at": _now(), "note": note, "by": by}
    _write(path, doc)


def expire_cursor(pf: guard.Preflight, source: str) -> str:
    """Make the stored cursor stale (local olo.db only; nothing at Google)."""
    from olo.store import get_checkpoint
    conn = _conn(pf)
    name = f"{source}_{pf.settings.alias}"
    # As the M2b failure stage does (test_google_live): the cursor row only.
    conn.execute("UPDATE sync_checkpoints SET cursor=? WHERE source=?",
                 (stale_cursor(source, get_checkpoint(name, conn)), name))
    conn.commit()
    return name


def rerun(pf: guard.Preflight, *, mode: str, key_file: str | None, run: str,
          caps: mode_b.Caps | None = None) -> dict:
    """D1: both jobs twice back to back, with the signal-id window around them."""
    conn = _conn(pf)

    def top() -> int:
        return conn.execute("SELECT COALESCE(MAX(id), 0) FROM signals").fetchone()[0]

    window = {"max_signal_id_before": top(), "at": _now()}
    for _ in range(2):
        sync(pf, max_requests=200, limit=5, mode=mode, key_file=key_file, run=run, caps=caps)
    window["max_signal_id_after"] = top()
    path = pf.settings.evidence / "facts.json"
    doc = _json(path, {})
    _scoped(doc, run)["rerun"] = window
    _write(path, doc)
    record_action(pf, "D1", "rerun twice", run=run)
    return window


def check(pf: guard.Preflight, only: set[str] | None, mode: str, *, run: str = "",
          recheck: frozenset[str] = frozenset()) -> int:
    s = pf.settings
    conn = _conn(pf)
    facts_doc = _json(s.evidence / "facts.json", {})
    actions = _scoped(_json(s.evidence / "actions.json", {}), run)
    ctx = scenarios.Ctx(conn, s.account, s.customer, actions, mode=mode, outlook=s.outlook,
                        facts=_scoped(facts_doc, run), run_id=run)
    now = _now()
    outcomes = scenarios.evaluate(ctx, only, frozen=_verdicts(s.evidence, run),
                                  recheck=recheck, now=now)
    verdict, code = scenarios.verdict(outcomes)
    _write(s.evidence / "facts.json", facts_doc)          # ctx.facts is the run's part of it
    with (s.evidence / "verdicts.jsonl").open("a", encoding="utf-8") as fh:
        for o in outcomes:
            if o.fresh and o.status in _RECORDED:
                fh.write(json.dumps({"run": run, "id": o.id, "status": o.status, "details": o.details,
                                     "checked_at": o.checked_at, "action_at": o.action_at,
                                     "version": o.version},
                                    default=str) + "\n")
    results = results_path(s.evidence, run)
    _write(results, {"at": now, "run": run, "verdict": verdict, "mode": mode,
                     "outcomes": [o.__dict__ for o in outcomes]})
    lines = [f"# Google acceptance results ({now}, mode {mode}, run {run or 'unscoped'}): {verdict}",
             "", "| Scenario | Evidence | Result | Checked at | Details |", "|---|---|---|---|---|"]
    evidence = {sc.id: sc.evidence for sc in scenarios.SCENARIOS}
    lines += [f"| {o.id} | {evidence[o.id]} | {o.status} | {o.checked_at or '-'} |"
              f" `{json.dumps(o.details, default=str)[:300]}` |" for o in outcomes]
    results.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if not run:
        print("note: no --run-id / $OLO_ACCEPTANCE_RUN; checks are not scoped to a run",
              file=sys.stderr)
    for o in outcomes:
        reused = "" if o.fresh or not o.checked_at else f" (as checked {o.checked_at})"
        print(f"{o.id:4s} {evidence[o.id]:15s} {o.status:16s} "
              f"{json.dumps(o.details, default=str)[:140]}{reused}")
    print(f"verdict: {verdict}")
    return code


def snapshot(pf: guard.Preflight, sid: str, *, run: str, mode: str) -> dict:
    """Record *sid*'s ledger state now (point in time, appended to the run's facts)."""
    take = scenarios.SNAPSHOTS.get(sid)
    if take is None:
        raise SystemExit(f"no snapshot for {sid!r}; known: {sorted(scenarios.SNAPSHOTS)}")
    s = pf.settings
    path = s.evidence / "facts.json"
    doc = _json(path, {})
    facts = _scoped(doc, run)
    ctx = scenarios.Ctx(_conn(pf), s.account, s.customer, {}, mode=mode, facts=facts, run_id=run)
    snap = {"at": _now(), **take(ctx)}
    facts.setdefault("snapshots", {}).setdefault(sid, []).append(snap)
    _write(path, doc)
    return snap


def record_linkage(pf: guard.Preflight, label: str, *, run: str) -> dict:
    """Append real_identity.linkage for *run* to the evidence (read-only on olo.db)."""
    from google_acceptance import real_identity
    if not run:
        raise SystemExit("linkage needs --run-id (or $OLO_ACCEPTANCE_RUN)")
    s = pf.settings
    ctx = scenarios.Ctx(_conn(pf), s.account, s.customer, {}, outlook=s.outlook, run_id=run)
    out = {"at": _now(), "run": run, "label": label, **real_identity.linkage(ctx)}
    with (s.evidence / "linkage.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(out, default=str) + "\n")
    return out


def preflight_b(env, *, key_file: str | None, caps: mode_b.Caps, run: str) -> int:
    """Mode B preflight, offline: no Google request and no model call."""
    pf = guard.settings_from(env)
    if pf.ok:
        os.environ["HERMES_HOME"] = str(pf.settings.home)
        from olo.google.credentials import list_accounts, load_credentials
        guard.check_credentials(pf, load=load_credentials, aliases=list_accounts)
    refusals, facts = list(pf.refusals), {}
    if pf.ok:
        from olo.hindsight_service import migrate as migrate_service
        conn = _conn(pf)
        migrate_service(conn)
        more, facts = mode_b.offline_checks(pf.settings.home, BIZ, key_file, caps, run, conn, _now())
        refusals += more
    if pf.settings is not None:
        _write(pf.settings.evidence / "preflight_b.json",
               {"at": _now(), "run": run, "ok": not refusals, "refusals": refusals, "facts": facts})
    for r in refusals:
        print(f"REFUSED: {r}", file=sys.stderr)
    print(json.dumps({"ok": not refusals, "facts": facts}, indent=2, default=str))
    return 3 if refusals else 0


def environment_check(env=os.environ) -> int:
    """Host checks only; the result goes to the evidence directory when set."""
    from google_acceptance import environment
    refusals, facts = environment.check(REPO)
    if env.get("OLO_ACCEPTANCE_EVIDENCE"):
        _write(Path(env["OLO_ACCEPTANCE_EVIDENCE"]) / "environment.json",
               {"at": _now(), "ok": not refusals, "refusals": refusals, "facts": facts})
    for r in refusals:
        print(f"REFUSED: {r}", file=sys.stderr)
    print(json.dumps({"ok": not refusals, "facts": facts}, indent=2))
    return 3 if refusals else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="google_acceptance")
    ap.add_argument("--mode", choices=("A", "B"), default="A",
                    help="B adds paid inference; it needs its own approval and --key-file")
    ap.add_argument("--key-file", help="mode B: owner-only DeepSeek key file")
    ap.add_argument("--max-model-calls", type=int, default=mode_b.MAX_CALLS_DEFAULT,
                    help=f"mode B: model requests for the whole run (at most {mode_b.MAX_CALLS_LIMIT})")
    ap.add_argument("--max-usd", type=float, default=mode_b.MAX_USD_DEFAULT,
                    help=f"mode B: model spend for the whole run (at most {mode_b.MAX_USD_LIMIT})")
    ap.add_argument("--run-id", default=os.environ.get("OLO_ACCEPTANCE_RUN", ""),
                    help="seeder run id to scope actions, facts and checks to"
                         " (default $OLO_ACCEPTANCE_RUN)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("environment")
    sub.add_parser("preflight")
    sp = sub.add_parser("sync")
    sp.add_argument("--max-requests", type=int, default=400)
    sp.add_argument("--limit", type=int, default=5)
    rp = sub.add_parser("replay-invitations")
    rp.add_argument("--max-requests", type=int, default=30)
    rp.add_argument("--max-messages", type=int, default=10)
    rp.add_argument("--dry-run", action="store_true")
    ac = sub.add_parser("action")
    ac.add_argument("id")
    ac.add_argument("--note", default="")
    ac.add_argument("--by", choices=ACTORS, default="operator",
                    help="who produced the data: the business by hand, the seeder project, or a"
                         " genuine second identity in its web clients (real-identity) or through"
                         " Google's API (api-identity: mail-client formatting counts as simulated);"
                         " only these two let a second-identity scenario be checked")
    ex = sub.add_parser("expire-cursor")
    ex.add_argument("source", choices=("gmail", "gcal"))
    sub.add_parser("rerun")
    sn = sub.add_parser("snapshot")
    sn.add_argument("id")
    sub.add_parser("preflight-b")
    ck = sub.add_parser("check")
    ck.add_argument("ids", nargs="*")
    ck.add_argument("--recheck", nargs="*", default=[],
                    help="evaluate these scenarios again instead of reusing their recorded verdict")
    lk = sub.add_parser("linkage")
    lk.add_argument("--label", required=True)
    sub.add_parser("teardown")
    sub.add_parser("real-plan", help="the second-identity steps for --run-id (local; no Google call)")
    args = ap.parse_args(argv)
    if args.cmd == "teardown":
        print(TEARDOWN)
        return 0
    if args.cmd == "real-plan":
        if not args.run_id:
            raise SystemExit("real-plan needs --run-id (or $OLO_ACCEPTANCE_RUN)")
        from google_acceptance import real_identity
        print(real_identity.plan(args.run_id))
        return 0
    if args.cmd == "environment":
        return environment_check()
    if args.mode == "B" and not args.key_file:
        raise SystemExit("mode B needs --key-file (and its own approval)")
    caps = mode_b.caps(args.max_model_calls, args.max_usd) if args.mode == "B" else None
    if args.cmd == "preflight-b":
        if caps is None:
            raise SystemExit("preflight-b is for --mode B")
        return preflight_b(os.environ, key_file=args.key_file, caps=caps, run=args.run_id)
    pf = _preflight()
    if args.cmd == "preflight":
        print(json.dumps({"ok": True, "facts": pf.facts}, indent=2))
        return 0
    if args.cmd == "sync":
        print(json.dumps(sync(pf, max_requests=args.max_requests, limit=args.limit,
                              mode=args.mode, key_file=args.key_file, run=args.run_id, caps=caps),
                         indent=2, default=str))
        return 0
    if args.cmd == "replay-invitations":
        print(json.dumps(replay_invitations(pf, max_requests=args.max_requests,
                                            max_messages=args.max_messages,
                                            dry_run=args.dry_run, run=args.run_id), indent=2))
        return 0
    if args.cmd == "action":
        record_action(pf, args.id, args.note, args.by, run=args.run_id)
        return 0
    if args.cmd == "expire-cursor":
        print(f"cursor of {expire_cursor(pf, args.source)} made stale")
        record_action(pf, "G10" if args.source == "gmail" else "C7", "expire-cursor",
                      run=args.run_id)
        return 0
    if args.cmd == "snapshot":
        print(json.dumps(snapshot(pf, args.id, run=args.run_id, mode=args.mode), default=str))
        return 0
    if args.cmd == "linkage":
        print(json.dumps(record_linkage(pf, args.label, run=args.run_id), indent=2, default=str))
        return 0
    if args.cmd == "rerun":
        print(json.dumps(rerun(pf, mode=args.mode, key_file=args.key_file, run=args.run_id,
                               caps=caps)))
        return 0
    return check(pf, set(args.ids) or None, args.mode, run=args.run_id,
                 recheck=frozenset(args.recheck))


if __name__ == "__main__":
    raise SystemExit(main())
