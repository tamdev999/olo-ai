#!/usr/bin/env python3
"""Rehearse the X1 provider-record migration on a copy of a business database; print counts.

Usage: python -I scripts/olo/x1/migration_rehearsal.py SOURCE_DB [--pre-x1-ledger FILE]

The source database is opened read-only and copied with SQLite's online backup into a private
temporary directory, which is deleted afterwards; the source is never written.  On the copy:
the store schema is brought up to date (``olo.store.migrate``), the pre-X1 ledger
(``--pre-x1-ledger``: the X0.5 ``olo/ledger.py``, e.g. from ``git show c24a7c713c:olo/ledger.py``)
applies its own migration (a database older than X0.5 is upgraded as it would be) and reads every
provider record's state, the X1 migration runs, runs again, and every record's
state is read with the X1 ledger.  Printed (JSON): the migration's reconciliation counts, whether
the second run changed anything, and how many records' current state differs between the two
readings, by reason.  No identifier, name, address or content is printed.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path


def _dump(conn: sqlite3.Connection) -> list:
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return [sorted(r[0] or "" for r in conn.execute("SELECT sql FROM sqlite_master"))] + [
        (t, sorted(repr(tuple(r)) for r in conn.execute(f"SELECT * FROM {t}"))) for t in tables]


def _old_states(conn: sqlite3.Connection, ledger_file: Path) -> dict:
    spec = importlib.util.spec_from_file_location("pre_x1_ledger", ledger_file)
    old = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = old          # dataclasses resolve their module by name
    spec.loader.exec_module(old)
    old.migrate(conn)       # a database older than X0.5 is first brought to X0.5, as on upgrade
    out = {}
    for (rid,) in conn.execute("SELECT id FROM commitments WHERE business_key LIKE 'gcal:%'"):
        st = old.get_current_state(conn, rid) or {}
        held = st.get("scheduled_date") or st.get("withdrawn_date")
        status = {"reschedule_pending": "awaiting_response",
                  "reacceptance_pending": "awaiting_response"}.get(st.get("status"), st.get("status"))
        out[rid] = (status, held, st.get("contact_id"))
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("source")
    ap.add_argument("--pre-x1-ledger", type=Path, required=True)
    args = ap.parse_args(argv)
    from olo.ledger import get_all_versions, get_current_state, migrate
    from olo.store import connect
    from olo.store import migrate as store_migrate

    work = Path(tempfile.mkdtemp(prefix="olo-x1-rehearsal-"))
    try:
        src = sqlite3.connect(f"file:{args.source}?mode=ro", uri=True)
        dst_path = work / "olo.db"
        dst = sqlite3.connect(dst_path)
        src.backup(dst)
        src.close()
        dst.close()
        conn = connect(dst_path)
        store_migrate(conn)
        before = _old_states(conn, args.pre_x1_ledger)
        report = migrate(conn, now="rehearsal")
        once = _dump(conn)
        again = migrate(conn)
        twice = _dump(conn)
        unchanged = twice == once
        if not unchanged:
            print("differs:", [a[0] if isinstance(a, tuple) else "schema"
                               for a, b in zip(once, twice) if a != b], file=sys.stderr)
            print("schema only before:", sorted(set(once[0]) - set(twice[0]))[:5], file=sys.stderr)
            print("schema only after:", sorted(set(twice[0]) - set(once[0]))[:5], file=sys.stderr)
        reasons: dict[str, int] = {}
        for rid, (status, held, contact) in before.items():
            st = get_current_state(conn, rid) or {}
            now_held = st.get("scheduled_date") or st.get("held_date")
            if (st.get("status"), now_held, st.get("contact_id")) == (status, held, contact):
                reasons["same"] = reasons.get("same", 0) + 1
                continue
            moved_away = conn.execute(
                "SELECT COUNT(*) FROM legacy_commitment_versions WHERE commitment_id=?",
                (rid,)).fetchone()[0]
            why = ("a non-provider version had set the pre-X1 state (now in legacy storage)"
                   if moved_away else "other")
            reasons[why] = reasons.get(why, 0) + 1
        # The X1 memory schema (vault, commitments, outcomes and their random business-bank
        # identifiers, the business bank's bookkeeping), applied twice: the second run must
        # change nothing.
        from olo.memory.schema import migrate as migrate_memory
        migrate_memory(conn)
        memory_once = _dump(conn)
        migrate_memory(conn)
        memory_unchanged = _dump(conn) == memory_once
        outcomes = conn.execute("SELECT COUNT(*), COUNT(business_ref) FROM outcome_records"
                                ).fetchone()
        changes: dict[str, int] = {}
        for (rid,) in conn.execute("SELECT id FROM provider_records"):
            for v in get_all_versions(conn, rid):
                changes[v["change"]] = changes.get(v["change"], 0) + 1
        conn.close()
        print(json.dumps({
            "migration": {k: v for k, v in report.items() if k != "changes"},
            "changes": dict(sorted(changes.items())),
            "second_run": again, "second_run_changed_nothing": unchanged,
            "provider_records_compared": len(before), "state_comparison": reasons,
            "memory_schema": {"second_run_changed_nothing": memory_unchanged,
                              "outcome_records": outcomes[0],
                              "outcome_records_with_business_ref": outcomes[1]},
        }, indent=2, sort_keys=True))
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
