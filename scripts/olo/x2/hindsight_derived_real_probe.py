#!/usr/bin/env python3
"""X2 Stage 1 derived memory invalidation, Fable's verification item 12: one small run with the
deployed model against a real, disposable Hindsight 1.2.1 (the X1 stack started with
``--real-model``).  PREPARED ONLY: it is run once independent review (Neon) approves it.

One counterparty, four synthetic one-line prose documents, projected and consolidated through
Olo's projection stage with Olo's usage guard.  One document is then corrected.  Olo deletes it,
retains the correction, clears the counterparty's observations, confirms none remain and
consolidates again.  Positive controls first: the old date must have been learned, as a fact of
the corrected document and as an observation, or the run reports NOT_EXERCISED (never a pass).
The run then checks that the old date (in either word order) is gone from the counterparty's
facts, observations and recall, that the corrected date is a fact and is recalled, that the other
three documents' facts survive, and records the spend.  It stops at ``--stop-at-usd`` (observed spend, both banks), raising before anything
further is submitted.

The model key reaches only the server's environment (the stack's); the wrapper checks the
evidence and logs for it before anything is kept (scripts/olo/x2/hindsight_isolation_run.sh
derived-real).  Synthetic data only; nothing names a real person or business.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import types
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from olo import projection
from olo.hindsight.budget import UsageGuard
from olo.hindsight.client import HindsightClient, HindsightConfig, _request
from olo.hindsight_derived import learned_current
from olo.projection import PROSE_STRATEGY, ProjectionConfig, ProjectionLimits, run_projection_stage
from olo.signals import format_utc
from olo.store import connect, migrate

BANK, SOURCE, CONTACT = "x2drealcp", "x2dreal", "cid_x2dreal"
OLD, NEW = "ships on 10 April", "ships on 24 April"
#: The date as a model may restate it: "10 April", "April 10", "10th April", "April 10th".
OLD_DATE = re.compile(r"\b10(?:th)?\s+April\b|\bApril\s+10(?:th)?\b", re.IGNORECASE)
NEW_DATE = re.compile(r"\b24(?:th)?\s+April\b|\bApril\s+24(?:th)?\b", re.IGNORECASE)
DOCS = {
    "sig:x2dreal:1": f"Order R-100 for the walnut table {OLD}.",
    "sig:x2dreal:2": "The customer asked for the walnut table to be delivered after 5 pm.",
    "sig:x2dreal:3": "The customer paid the deposit for order R-100 by bank transfer.",
    "sig:x2dreal:4": "The customer prefers to be contacted by email rather than phone.",
}


class CapReached(Exception):
    pass


def item(doc: str, content: str) -> dict:
    return {"document_id": doc, "content": content, "context": f"Email · {doc}",
            "timestamp": "2026-12-15T09:00:00+00:00",
            "tags": [f"ent:{CONTACT}", "ym:2026-12", "olo:prose"],
            "metadata": {"kind": "probe", "render_version": "x2dreal"},
            "observation_scopes": [[f"ent:{CONTACT}", "ym:*"], [f"ent:{CONTACT}"]],
            "strategy": PROSE_STRATEGY}


class Run:
    def __init__(self, a) -> None:
        u = urllib.parse.urlsplit(a.base_url)
        with open(a.key_file, encoding="utf-8-sig") as fh:
            tenant = fh.read().strip()
        self.cfg = HindsightConfig(host=u.hostname or "", port=u.port or 80, api_key=tenant,
                                   bank_id=BANK, timeout_s=180.0)
        self.client = HindsightClient(self.cfg)
        self.guard = UsageGuard(self.client, BANK, budget_usd=a.budget_usd)
        self.stop_at = a.stop_at_usd
        work = Path(a.work_dir)
        work.mkdir(parents=True, exist_ok=True)
        self.conn = connect(work / "olo.db")
        migrate(self.conn)
        self.items: list[dict] = []
        self.results: list[dict] = []
        self.log: list[dict] = []

    def spend(self) -> dict:
        try:
            snap = self.guard.snapshot()
        except Exception as exc:  # health: allow BLE001 -- a bank not created yet has no stats
            return {"usd": 0.0, "note": type(exc).__name__}
        return {"input_tokens": snap.input_tokens, "output_tokens": snap.output_tokens,
                "usd": round(snap.cost_usd(), 6)}

    def stage(self) -> dict:
        s = self.spend()
        if s["usd"] >= self.stop_at:
            raise CapReached(f"spend {s['usd']:.4f} USD reached the stop line {self.stop_at}")
        wanted = [dict(i) for i in self.items]
        projection.desired_documents = lambda *a, **k: [dict(i) for i in wanted]
        projection.desired_all = lambda *a, **k: [dict(i) for i in wanted]
        projection.business_bank = lambda *a, **k: types.SimpleNamespace(items=[], held=[])
        cfg = ProjectionConfig(client=self.client, bank_id=BANK, usage_guard=self.guard,
                               limits=ProjectionLimits(), await_commitment=False)
        counts = run_projection_stage(self.conn, SOURCE, cfg, lambda: datetime.now(UTC))
        kept = {k: v for k, v in counts.items() if v not in (0, None, {}, [])}
        self.log.append({"at": format_utc(datetime.now(UTC)), "counts": kept,
                         "spend": self.spend()})
        return kept

    def units(self) -> list[dict]:
        out, offset = [], 0
        while True:
            page = _request(self.cfg, "GET", f"/v1/default/banks/{BANK}/memories/list",
                            params=[("limit", "500"), ("offset", str(offset))]) or {}
            items = page.get("items") or []
            out += items
            if len(items) < 500:
                return out
            offset += 500

    def settled(self, timeout: float = 900) -> bool:
        """Stage until nothing is owed, pending or running for the bank."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.stage()
            owed = self.conn.execute("SELECT COUNT(*) FROM hindsight_invalidation_due WHERE"
                                     " bank_id=? AND discharged_at IS NULL", (BANK,)).fetchone()[0]
            running = [o for s in ("pending", "processing") for o in (self.client.list_operations(
                limit=100, status=s, bank_id=BANK) or {}).get("operations") or []]
            pending = self.client.count_memories(consolidation_state="pending",
                                                 tags=["olo:prose"], bank_id=BANK)
            confirmed = self.conn.execute(
                "SELECT COUNT(*) FROM hindsight_projection WHERE bank_id=? AND status='confirmed'",
                (BANK,)).fetchone()[0]
            if not owed and not running and not pending and confirmed == len(self.items):
                return True
            time.sleep(5)
        return False

    def check(self, name: str, ok: bool, *, exercised: bool = True, **seen) -> None:
        """PASS or FAIL; NOT_EXERCISED (never a pass) when the positive controls did not hold."""
        verdict = "NOT_EXERCISED" if not exercised else "PASS" if ok else "FAIL"
        self.results.append({"check": name, "verdict": verdict, "observed": seen})
        print(f"[{verdict}] {name}", flush=True)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--base-url", default="http://[::1]:18931")
    p.add_argument("--key-file", required=True, help="the stack's tenant key file")
    p.add_argument("--work-dir", required=True)
    p.add_argument("--candidate", required=True)
    p.add_argument("--json-out", required=True)
    p.add_argument("--stop-at-usd", type=float, default=0.5)
    p.add_argument("--budget-usd", type=float, default=1.0)
    a = p.parse_args()
    r = Run(a)
    out: dict[str, Any] = {"candidate": a.candidate, "stop_at_usd": a.stop_at_usd,
                           "started_at": format_utc(datetime.now(UTC))}
    try:
        r.client.ensure_bank(BANK)
        r.items = [item(d, c) for d, c in DOCS.items()]
        first = r.settled()
        before = r.units()
        # Positive controls: the old date is learned before the correction, as a fact of the
        # corrected document and as an observation; else the run did not exercise item 12.
        old_facts = [u.get("text") for u in before if u.get("fact_type") != "observation"
                     and u.get("document_id") == "sig:x2dreal:1"
                     and OLD_DATE.search(u.get("text") or "")]
        old_obs = [u.get("text") for u in before
                   if u.get("fact_type") == "observation" and OLD_DATE.search(u.get("text") or "")]
        spend_before = r.spend()
        r.items = [item(d, c.replace(OLD, NEW)) for d, c in DOCS.items()]
        learned_withheld = not learned_current(
            r.conn, BANK, f"ent:{CONTACT}",
            {i["document_id"]: projection._fingerprint(i) for i in r.items}.get)
        second = r.settled()
        after = r.units()
        recall = r.client.recall("When does order R-100 ship?", tags=[f"ent:{CONTACT}"],
                                 tags_match="all_strict", max_tokens=4000, trace=False,
                                 bank_id=BANK, include_source_facts=True)
        texts = [x.get("text") or "" for x in recall.get("results") or []]
        survivors = {d for d in ("sig:x2dreal:2", "sig:x2dreal:3", "sig:x2dreal:4")
                     if any(u.get("document_id") == d for u in after)}
        new_facts = [u.get("text") for u in after if u.get("fact_type") != "observation"
                     and u.get("document_id") == "sig:x2dreal:1"
                     and NEW_DATE.search(u.get("text") or "")]
        exercised = bool(old_facts) and bool(old_obs)
        ok = (first and second and learned_withheld
              and not any(OLD_DATE.search(u.get("text") or "") for u in after)
              and not any(OLD_DATE.search(t) for t in texts) and len(survivors) == 3
              and bool(new_facts) and any(NEW_DATE.search(t) for t in texts))
        r.check("12 one document among several corrected with the deployed model: the old date,"
                " first seen as a fact and an observation, is gone from the counterparty's facts,"
                " observations and recall; the corrected date is a fact and is recalled; the"
                " other documents' facts survive; learned memory was withheld until cleared",
                ok, exercised=exercised, old_facts_before=old_facts,
                observations_with_old_wording_before=old_obs,
                remaining_with_old_wording=[u.get("text") for u in after
                                            if OLD_DATE.search(u.get("text") or "")],
                corrected_facts=new_facts, recall_texts=texts,
                surviving_documents=sorted(survivors),
                learned_withheld_before_projection=learned_withheld,
                spend_before_correction=spend_before, spend_total=r.spend())
    except CapReached as exc:
        r.results.append({"check": "12", "verdict": "STOPPED", "observed": {"reason": str(exc)}})
        print(f"[STOPPED] {exc}", flush=True)
    finally:
        out.update(results=r.results, stages=r.log, spend=r.spend(),
                   finished_at=format_utc(datetime.now(UTC)))
        Path(a.json_out).write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    return 0 if r.results and all(x["verdict"] == "PASS" for x in r.results) else 1


if __name__ == "__main__":
    sys.exit(main())
