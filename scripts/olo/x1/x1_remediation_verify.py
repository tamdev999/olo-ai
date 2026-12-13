#!/usr/bin/env python3
"""X1 technical remediation verified against a real Hindsight with a model behind it.

Two phases on one disposable server (``hindsight_probe_stack.sh verify``):

``legacy``   run with the Olo code of the pre-remediation candidate on ``PYTHONPATH`` (an archive
             of 4112d85c8c): its own ``x1_real_model.Run`` builds the synthetic business and
             projects both banks to a settled state, as that deployment would have left them —
             signal documents under ``sig:<external id>``, ``ledger:<id>:v<n>:assigned``,
             observations and both mental models.  Writes the server's documents and memory
             units to ``legacy.json``.
``verify``   run with this checkout's Olo on the same ``olo.db`` and server: the upgrade's
             migrations, then ``run_business_projection`` (lease, aggregate budget) as the
             scheduler runs it, and these checks:

  M  migration of stored signal references (counts)
  C  canonical re-retention and retirement: the server holds exactly the desired documents;
     no ``sig:<external id>``, no ``:assigned``; their memory units and the observations that
     cited them are gone
  E  ended markers: ``ledger:<id>:v<n>:ended`` belongs to the previous counterparty alone and
     names nothing of the incoming side; it opens as its own original; scoped recall returns
     nothing of the incoming side
  O  mental-model operations: every create and refresh is a ``mental_model`` row holding the
     server's operation id, settled as the server reports it
  A  adoption: a refresh whose reply is lost is adopted from the server's listing, and no
     second refresh is requested while it runs
  U  a mental-model definition update (PATCH) runs no model: the LLM trace, the operations
     list and the model's last refresh are unchanged
  B  aggregate budget: with each bank's spend under the budget and their sum over it, neither
     bank submits anything
  S  budget stop with work in flight on both banks: the sweep cancels it on both, and a later
     run recovers
  L  fencing: a holder paused past its lease makes no Hindsight request once a successor holds
     it; the successor does not resubmit the holder's in-flight work

Spend is read from the server's trace (``UsageGuard.snapshot``) at olo.hindsight.budget prices;
every model-driving step stops at ``--stop-at-usd`` (both banks, both phases).  This script never
reads a model key.  Evidence is sanitized like ``x1_real_model.py``.

    PYTHONPATH=<4112 archive> python x1_remediation_verify.py legacy --legacy-scripts \
        <4112 archive>/scripts/olo/x1 --base-url http://[::1]:18931 --key-file K --work-dir W
    PYTHONPATH=. python x1_remediation_verify.py verify --base-url ... --key-file K --work-dir W
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def _units(call, bank: str) -> list[dict]:
    out, offset = [], 0
    while True:
        page = call("GET", f"/v1/default/banks/{bank}/memories/list",
                    params=[("limit", "500"), ("offset", str(offset))]) or {}
        items = page.get("items") or []
        out += [{"id": u.get("id"), "document_id": u.get("document_id"),
                 "fact_type": u.get("fact_type"),
                 "source_memory_ids": u.get("source_memory_ids") or []} for u in items]
        if len(items) < 500:
            return out
        offset += 500


def _documents(call, bank: str) -> list[str]:
    out, offset = [], 0
    while True:
        page = call("GET", f"/v1/default/banks/{bank}/documents",
                    params={"limit": "200", "offset": str(offset)}) or {}
        items = page.get("items") or []
        out += [d.get("id") or d.get("document_id") for d in items]
        if len(items) < 200:
            return sorted(out)
        offset += 200


# ── phase 1: the deployment the remediation upgrades ─────────────────────────

def legacy(a) -> int:
    sys.path.insert(0, a.legacy_scripts)
    import x1_real_model as R  # the candidate's own harness and world (its olo on PYTHONPATH)
    ns = argparse.Namespace(base_url=a.base_url, key_file=a.key_file, bank_prefix=a.bank_prefix,
                            mode=a.mode, stop_at_usd=a.stop_at_usd, budget_per_bank_usd=2.0,
                            work_dir=a.work_dir)
    run = R.Run(ns)
    initial = run.settle_initial()
    out = {"phase": "legacy", "olo": a.legacy_scripts, "spend": run.spend(),
           "settle": {k: v for k, v in initial.items() if k.startswith("spend")},
           "stage_log": run.log}
    call = (lambda m, p, params=None: R._request(run.cfg, m, p, None, params))
    out["documents"] = {b: _documents(call, b) for b in (run.cp, run.biz)}
    out["units"] = {b: _units(call, b) for b in (run.cp, run.biz)}
    out["models"] = {mid: {k: v for k, v in run.model(mid).items()
                           if k in ("http", "last_refreshed_at", "content_chars")}
                     for mid in R.MODELS}
    Path(a.json_out).write_text(json.dumps(R.mask(out), indent=1, sort_keys=True),
                                encoding="utf-8")
    print(json.dumps({"legacy_spend": out["spend"],
                      "documents": {b: len(v) for b, v in out["documents"].items()}}))
    return 0


# ── phase 2: the remediation, on that deployment ─────────────────────────────

class CapReached(Exception):
    pass


class Verify:
    def __init__(self, a) -> None:
        sys.path.insert(0, str(HERE))
        import real_corpus as C
        from olo.hindsight.budget import UsageGuard
        from olo.hindsight.client import HindsightClient, HindsightConfig, _request
        from olo.projection import ProjectionConfig
        from olo.store import connect
        self.C, self.a = C, a
        u = urllib.parse.urlsplit(a.base_url)
        self.tenant = Path(a.key_file).read_text(encoding="utf-8-sig").strip()
        self.host, self.port = u.hostname or "", u.port or 80
        self.cp, self.biz = f"{a.bank_prefix}-cp", f"{a.bank_prefix}-biz"
        self.cfg = HindsightConfig(host=self.host, port=self.port, api_key=self.tenant,
                                   bank_id=self.cp, timeout_s=60.0)
        self.client = HindsightClient(self.cfg)
        self._request = _request
        self.work = Path(a.work_dir)
        self.db = self.work / "olo.db"
        self.conn = connect(self.db)
        self.enforced = self.work / "executor.json"
        self.UsageGuard, self.ProjectionConfig = UsageGuard, ProjectionConfig
        self.log: list[dict] = []
        self.legacy = json.loads(Path(a.legacy_json).read_text(encoding="utf-8-sig"))

    # transport and accounting
    def call(self, method: str, path: str, body: Any = None, params: Any = None):
        return self._request(self.cfg, method, path, body, params)

    def bp(self, bank: str, suffix: str = "") -> str:
        return f"/v1/default/banks/{urllib.parse.quote(bank, safe='')}{suffix}"

    def spend(self) -> dict:
        out, total = {}, 0.0
        for bank in (self.cp, self.biz):
            snap = self.UsageGuard(self.client, bank).snapshot()
            out[bank] = {"input_tokens": snap.input_tokens, "output_tokens": snap.output_tokens,
                         "usd": round(snap.cost_usd(), 6)}
            total += snap.cost_usd()
        out["total_usd"] = round(total, 6)
        return out

    def cap(self) -> None:
        s = self.spend()["total_usd"]
        if s >= self.a.stop_at_usd:
            raise CapReached(f"spend {s:.4f} USD reached the stop line {self.a.stop_at_usd} USD")

    def operations_total(self, bank: str) -> int:
        return int((self.call("GET", self.bp(bank, "/operations"),
                              params={"limit": "1"}) or {}).get("total") or 0)

    def config(self, budget: float, client: Any = None):
        client = client or self.client
        guards = {b: self.UsageGuard(self.client, b, budget_usd=budget) for b in (self.cp, self.biz)}
        biz = self.ProjectionConfig(client=client, bank_id=self.biz, usage_guard=guards[self.biz],
                                    role="business", enforced_config=self.enforced,
                                    await_commitment=False)
        return self.ProjectionConfig(client=client, bank_id=self.cp, usage_guard=guards[self.cp],
                                     await_commitment=False, business=biz)

    def run(self, label: str, budget: float | None = None, conn=None, client=None,
            owner: str = "x1-verify") -> dict:
        from olo.projection import run_business_projection
        self.cap()
        counts = run_business_projection(conn or self.conn, self.C.SOURCE,
                                         self.config(budget or self.a.budget_usd, client),
                                         lambda: datetime.now(UTC), owner=owner)
        brief = _brief(counts)
        self.log.append({"at": datetime.now(UTC).isoformat(timespec="seconds"), "label": label,
                         "counts": brief})
        return brief

    def unsettled(self) -> dict:
        q = self.conn.execute
        out = {
            "in_flight": q("SELECT COUNT(*) FROM hindsight_operations WHERE status='submitted'"
                           ).fetchone()[0],
            "refresh_due": q("SELECT COUNT(*) FROM hindsight_refresh_due").fetchone()[0],
            "pending_retirements": q("SELECT COUNT(*) FROM hindsight_pending_retirements"
                                     ).fetchone()[0],
        }
        for bank, tag in ((self.cp, "olo:prose"), (self.biz, "olo:business")):
            out[f"pending_consolidation_{bank}"] = self.client.count_memories(
                consolidation_state="pending", tags=[tag], bank_id=bank)
        return {k: v for k, v in out.items() if v}

    def settle(self, label: str, max_runs: int = 60, pause: float = 8.0) -> list[dict]:
        runs = []
        for _ in range(max_runs):
            c = self.run(label)
            runs.append(c)
            left = self.unsettled()
            exhausted = any("retries_exhausted" in k for k in json.dumps(c).split('"'))
            if not left or (exhausted and set(left) <= {
                    f"pending_consolidation_{self.cp}", f"pending_consolidation_{self.biz}"}):
                break
            time.sleep(pause)
        return runs

    def documents(self, bank: str) -> list[str]:
        return _documents(self.call, bank)

    def units(self, bank: str) -> list[dict]:
        return _units(self.call, bank)

    def add_email(self, sid: str, contact: str, day: int, text: str) -> None:
        sys.path.insert(0, str(HERE))
        import x1_real_model as R
        from olo.store import acquire_run, finish_run, ingest_batch
        row = self.conn.execute("SELECT cursor FROM sync_checkpoints WHERE source=?",
                                (self.C.SOURCE,)).fetchone()
        run = acquire_run(self.C.SOURCE, "x1-verify", self.conn)
        try:
            ingest_batch(self.C.SOURCE, run, (R._signal(sid, "received", day, "Follow-up", text),),
                         f"v-{sid}", row[0] if row else None, self.conn)
        except BaseException:
            finish_run(self.C.SOURCE, run, "failed", self.conn)
            raise
        finish_run(self.C.SOURCE, run, "succeeded", self.conn)
        self.conn.execute("INSERT OR REPLACE INTO signal_resolution (signal_id, source,"
                          " identity_status, contact_id, commitment_status, created_at,"
                          " updated_at) VALUES (?,?,'resolved',?,'skipped',?,?)",
                          (sid, self.C.SOURCE, contact, self.C.NOW, self.C.NOW))
        self.conn.commit()

    def add_fact(self, fid: str, text: str) -> None:
        sys.path.insert(0, str(HERE))
        import x1_real_model as R
        R.state_fact(self.conn, fid, text)
        self.conn.commit()

    # ── checks ──
    def check_m(self) -> dict:
        from olo.ledger import migrate as migrate_ledger
        from olo.memory.schema import migrate as migrate_memory
        from olo.memory.signal_migration import REFERENCE_COLUMNS, unresolved_references
        from olo.store import migrate
        q = self.conn.execute

        def forms() -> dict:
            out = {}
            for table, _, column in REFERENCE_COLUMNS:
                rows = [r[0] for r in q(f"SELECT {column} FROM {table} WHERE {column} LIKE"
                                        " 'sig:%' OR {column} LIKE 'legacy:sig:%'".format(
                                            column=column))]
                out[f"{table}.{column}"] = {
                    "canonical": sum(1 for r in rows if r.startswith("sig:") and r.count(":") >= 2),
                    "external_id_only": sum(1 for r in rows if r.startswith("sig:")
                                            and r.count(":") == 1),
                    "legacy_marked": sum(1 for r in rows if r.startswith("legacy:sig:"))}
            return out

        before = forms()
        ops_before = q("SELECT COUNT(*) FROM hindsight_operations").fetchone()[0]
        for m in (migrate, migrate_ledger, migrate_memory):
            m(self.conn)
        runs = [dict(zip(("rewritten", "unresolved", "detail"), r)) for r in q(
            "SELECT rewritten, unresolved, detail FROM signal_reference_migrations")]
        again = len(runs)
        for m in (migrate, migrate_ledger, migrate_memory):
            m(self.conn)
        rerun_added = q("SELECT COUNT(*) FROM signal_reference_migrations").fetchone()[0] - again
        after = forms()
        ev = {"before": before, "after": after, "runs": runs, "rerun_added_runs": rerun_added,
              "unresolved_references": unresolved_references(self.conn),
              "operations_kept": [ops_before,
                                  q("SELECT COUNT(*) FROM hindsight_operations").fetchone()[0]]}
        ok = (sum(v["external_id_only"] for v in after.values()) == 0
              and not ev["unresolved_references"] and rerun_added == 0
              and ev["operations_kept"][0] == ev["operations_kept"][1]
              and sum(r["rewritten"] for r in runs) == sum(
                  v["external_id_only"] for v in before.values()))
        return _result("M_migration", ok, f"{sum(r['rewritten'] for r in runs)} references "
                       f"rewritten, {sum(r['unresolved'] for r in runs)} unresolved", ev)

    def check_c(self, settle_runs: list[dict]) -> dict:
        from olo.projection import desired_all
        ev: dict[str, Any] = {"settle_runs": len(settle_runs), "unsettled": self.unsettled()}
        legacy_docs = self.legacy["documents"]
        ok = True
        for bank, role in ((self.cp, "counterparty"), (self.biz, "business")):
            held = set(self.documents(bank))
            want = {i["document_id"] for i in desired_all(
                self.conn, role, await_commitment=False,
                enforced_config=self.enforced if role == "business" else None)}
            gone = sorted(set(legacy_docs[bank]) - want)
            units = self.units(bank)
            unit_ids = {u["id"] for u in units}
            old = {u["id"] for u in self.legacy["units"][bank] if u["document_id"] in gone}
            citing = {u["id"] for u in self.legacy["units"][bank]
                      if u["fact_type"] == "observation" and set(u["source_memory_ids"]) & old}
            ev[bank] = {
                "held": len(held), "desired": len(want),
                "missing": sorted(want - held), "unexpected": sorted(held - want),
                "legacy_documents_superseded": len(gone),
                "legacy_examples": gone[:6],
                "external_id_only_sig_held": sorted(d for d in held if d.startswith("sig:")
                                                    and d.count(":") == 1),
                "assigned_held": sorted(d for d in held if d.endswith(":assigned")),
                "canonical_sig_held": sum(1 for d in held if d.startswith("sig:")
                                          and d.count(":") >= 2),
                "superseded_units_before": len(old), "superseded_units_left": len(old & unit_ids),
                "citing_observations_before": len(citing),
                "citing_observations_left": len(citing & unit_ids)}
            b = ev[bank]
            ok = ok and not (b["missing"] or b["unexpected"] or b["external_id_only_sig_held"]
                             or b["assigned_held"] or b["superseded_units_left"]
                             or b["citing_observations_left"])
        cp = ev[self.cp]
        ok = ok and cp["legacy_documents_superseded"] > 0 and cp["citing_observations_before"] > 0
        return _result("C_canonical_and_retirement", ok,
                       f"counterparty bank: {cp['legacy_documents_superseded']} superseded "
                       f"documents retired ({cp['citing_observations_before']} citing "
                       f"observations before, {cp['citing_observations_left']} after); server "
                       f"equals the desired set in both banks: "
                       f"{not (cp['missing'] or cp['unexpected'])}", ev)

    def check_e(self) -> dict:
        from olo.memory.recall import recall_counterparty
        from olo.memory.timeline import UnknownHandle, read_scoped
        from olo.projection import ledger_document_owners
        key, incoming, _ = self.C.REASSIGN
        rid = self.conn.execute("SELECT id FROM provider_records WHERE provider_key=?",
                                (key,)).fetchone()[0]
        previous = self.conn.execute(
            "SELECT contact_id FROM provider_record_versions WHERE record_id=? ORDER BY version"
            " LIMIT 1", (rid,)).fetchone()[0]
        held = self.documents(self.cp)
        mine = [d for d in held if d.startswith(f"ledger:{rid}:")]
        ended = [d for d in mine if d.endswith(":ended")]
        names = {c: n for c, (n, *_r) in self.C.CONTACTS.items()}
        ev: dict[str, Any] = {"record_documents": mine, "ended": ended}
        ok = len(ended) == 1
        for d in ended:
            item = self.client.get_document(d, bank_id=self.cp)
            text = json.dumps(item)
            ev["ended_document"] = {
                "tags": item.get("tags"), "metadata": item.get("document_metadata")
                or item.get("metadata"),
                "names_incoming_id": incoming in text,
                "names_incoming_name": names[incoming].lower() in text.lower()}
            opened = read_scoped(self.conn, previous, d)
            ev["opens_as"] = {k: opened.get(k) for k in ("handle", "kind", "original")}
            ok = ok and f"ent:{previous}" in (item.get("tags") or []) and not any(
                t == f"ent:{incoming}" for t in item.get("tags") or []) and not (
                ev["ended_document"]["names_incoming_id"]
                or ev["ended_document"]["names_incoming_name"]) and opened.get("original") == d
        incoming_docs = [d for d in mine if ledger_document_owners(self.conn).get(d) == incoming]
        refused = []
        for d in incoming_docs:
            try:
                read_scoped(self.conn, previous, d)
                refused.append({"document": d, "refused": False})
            except UnknownHandle as exc:
                refused.append({"document": d, "refused": True, "why": type(exc).__name__})
        ev["previous_reading_incoming"] = refused
        ok = ok and incoming_docs and all(r["refused"] for r in refused)
        owners = ledger_document_owners(self.conn)
        res = recall_counterparty(self.conn, self.client, self.cp, previous,
                                  "Thursday class schedule and who is booked")
        returned = [i.document_id for i in res.items]
        ev["recall_previous"] = {"returned": len(returned),
                                 "incoming_side": [d for d in returned if owners.get(d) == incoming],
                                 "ended_marker_returned": any(d in ended for d in returned)}
        ok = ok and not ev["recall_previous"]["incoming_side"]
        return _result("E_ended_markers_and_scoped_recall", bool(ok),
                       f"{len(ended)} ended marker(s), previous counterparty only; incoming "
                       f"handles refused to the previous counterparty: {len(incoming_docs)}; "
                       f"incoming documents in its recall: "
                       f"{len(ev['recall_previous']['incoming_side'])}", ev)

    def check_o(self) -> dict:
        from olo.memory.mental_models import MENTAL_MODELS
        mid = MENTAL_MODELS[1]["id"]
        mark = self.conn.execute("SELECT COALESCE(MAX(rowid),0) FROM hindsight_operations"
                                 ).fetchone()[0]
        self.call("DELETE", self.bp(self.biz, f"/mental-models/{mid}"))
        recreate = self.settle("a missing model is re-created", max_runs=20)
        rows = [dict(zip(("operation_id", "bank_id", "status", "detail", "after_delete"), r))
                for r in self.conn.execute(
                    "SELECT operation_id, bank_id, status, detail, rowid>? FROM"
                    " hindsight_operations WHERE kind='mental_model' ORDER BY rowid", (mark,))]
        server = []
        for r in rows:
            if r["operation_id"].startswith("intent:"):
                server.append({**r, "server": None})
                continue
            st = self.call("GET", self.bp(r["bank_id"], f"/operations/{r['operation_id']}")) or {}
            server.append({**r, "server_status": st.get("status"),
                           "server_type": st.get("task_type") or st.get("type")
                           or st.get("operation_type")})
        open_intents = [r for r in rows if r["operation_id"].startswith("intent:")
                        and r["status"] == "submitted"]
        agree = [s for s in server if s.get("server_status") and s["status"] != "submitted"
                 and s["server_status"] != s["status"]]
        # The re-creation's operation: recorded after the deletion, while the run reported it.
        created = (recreate[0].get("business_bank") or {}).get("mental_models", {}).get(mid)
        creates = [r for r in rows if r["after_delete"]] if created == "created" else []
        ok = bool(rows) and len(creates) == 1 and creates[0]["status"] == "completed" and \
            not open_intents and not agree
        return _result("O_mental_model_operations", ok,
                       f"{len(rows)} mental_model operations recorded ({len(creates)} create); "
                       f"open intents {len(open_intents)}; disagreeing with the server "
                       f"{len(agree)}", {"operations": server, "recreate_runs": recreate})

    def check_a(self) -> dict:
        from olo.hindsight.client import HindsightUnavailable
        real = self.client.refresh_mental_model
        sent: list[str] = []

        def lossy(model_id, bank_id=None):
            reply = real(model_id, bank_id=bank_id)
            sent.append(str(reply.get("operation_id")))
            if len(sent) <= 2:
                raise HindsightUnavailable("reply lost (verification)")
            return reply

        before = self.operations_total(self.biz)
        # Olo requests a refresh after a deletion (a consolidation refreshes through the trigger):
        # retract an owner fact, so its business document is retired and a refresh is owed.
        sys.path.insert(0, str(HERE))
        import x1_real_model as R
        R.state_fact(self.conn, "payment", self.C.BUSINESS_FACTS["payment"], retract=True,
                     stated_at="2026-12-01T09:00:00+00:00")
        self.conn.commit()
        self.client.refresh_mental_model = lossy
        try:
            runs = self.settle("adoption", max_runs=40)
        finally:
            del self.client.refresh_mental_model
        rows = {r[0]: r[1] for r in self.conn.execute(
            "SELECT operation_id, status FROM hindsight_operations WHERE kind='mental_model'")}
        listed = [o for o in _all_ops(self, self.biz) if (o.get("task_type") or o.get("type")
                                                          or o.get("operation_type")) ==
                  "refresh_mental_model"]
        ev = {"refresh_requests_sent": sent, "lost_replies": min(len(sent), 2),
              "adopted": {op: rows.get(op) for op in sent[:2]},
              "server_refresh_operations": len(listed), "operations_before": before,
              "operations_after": self.operations_total(self.biz), "runs": runs}
        lost = sent[:2]
        # Two requests, one per model: the adopted ones settle what was owed, none is repeated.
        ok = (len(lost) == 2 and all(rows.get(op) == "completed" for op in lost)
              and not any(k.startswith("intent:") and v == "submitted" for k, v in rows.items())
              and len(sent) == 2)
        return _result("A_lost_reply_adopted", ok,
                       f"{len(lost)} refresh replies lost and adopted by server id: "
                       f"{[rows.get(op) for op in lost]}; refresh requests sent in all "
                       f"{len(sent)} (2 expected: none repeated)", ev)

    def check_u(self) -> dict:
        from olo.memory.mental_models import MENTAL_MODELS
        mid = MENTAL_MODELS[1]["id"]
        ev: dict[str, Any] = {}

        def observe(label: str) -> dict:
            m = self.client.get_mental_model(mid, bank_id=self.biz)
            return {"label": label, "spend": self.spend(),
                    "operations": {b: self.operations_total(b) for b in (self.cp, self.biz)},
                    "last_refreshed_at": m.get("last_refreshed_at"),
                    "max_tokens": m.get("max_tokens"), "source_query": m.get("source_query")}

        steps = [observe("before")]
        self.client.update_mental_model(mid, {"max_tokens": 1000}, bank_id=self.biz)
        time.sleep(self.a.quiet_s)
        steps.append(observe("after PATCH max_tokens"))
        changed = MENTAL_MODELS[1]["source_query"] + " Include the dates."
        self.client.update_mental_model(mid, {"source_query": changed}, bank_id=self.biz)
        time.sleep(self.a.quiet_s)
        steps.append(observe("after PATCH source_query"))
        ev["correcting_run"] = self.run("ensure corrects the definition")
        time.sleep(self.a.quiet_s)
        steps.append(observe("after Olo's own correcting PATCH"))
        ev["steps"] = steps
        same = all(s["spend"]["total_usd"] == steps[0]["spend"]["total_usd"]
                   and s["operations"] == steps[0]["operations"]
                   and s["last_refreshed_at"] == steps[0]["last_refreshed_at"] for s in steps)
        ok = same and steps[-1]["max_tokens"] == MENTAL_MODELS[1]["max_tokens"] and \
            steps[-1]["source_query"] == MENTAL_MODELS[1]["source_query"]
        return _result("U_definition_update_runs_no_model", ok,
                       "three PATCHes (two manual, one Olo's correction): spend, operations "
                       f"and last refresh unchanged: {same}", ev)

    def check_b(self) -> dict:
        s = self.spend()
        cp, biz = s[self.cp]["usd"], s[self.biz]["usd"]
        budget = round(max(cp, biz) + min(cp, biz) / 2, 6)
        mark = self.conn.execute("SELECT COALESCE(MAX(rowid),0) FROM hindsight_operations"
                                 ).fetchone()[0]
        self.add_email("es-verify-b1", self.C.REASSIGN[1], 28,
                       "Could we add one more seat to the Thursday class next week?")
        self.add_fact("fact-verify-b1", "The studio is closed on the first Monday of each month.")
        counts = self.run("aggregate budget", budget=budget)
        after = self.conn.execute("SELECT COUNT(*) FROM hindsight_operations WHERE rowid>?",
                                  (mark,)).fetchone()[0]
        held_cp, held_biz = set(self.documents(self.cp)), set(self.documents(self.biz))
        ev = {"spend": s, "budget_usd": budget,
              "each_bank_under_budget": cp < budget and biz < budget,
              "sum_over_budget": cp + biz >= budget, "counts": counts,
              "operations_recorded": after,
              "new_email_on_server": any("es-verify-b1" in d for d in held_cp),
              "new_fact_on_server": any("fact-verify-b1" in d for d in held_biz)}
        biz_counts = counts.get("business_bank") or {}
        ok = (ev["each_bank_under_budget"] and ev["sum_over_budget"] and after == 0
              and counts.get("budget_exceeded") == 1 and biz_counts.get("budget_exceeded") == 1
              and not ev["new_email_on_server"] and not ev["new_fact_on_server"])
        return _result("B_aggregate_budget", ok,
                       f"each bank under {budget} USD, together over it: nothing submitted in "
                       f"either bank ({after} operations)", ev)

    def check_s(self) -> dict:
        s = self.spend()
        low = round(s["total_usd"] / 2, 6)
        for n in range(2, 10):
            self.add_email(f"es-verify-s{n}", self.C.REASSIGN[1], 28,
                           f"Note {n}: please confirm the glaze colours for the Thursday pieces.")
        for n in range(2, 6):
            self.add_fact(f"fact-verify-s{n}", f"Studio rule {n}: kilns are loaded on Fridays.")
        first = self.run("submit with the budget open")
        submitted = [dict(zip(("operation_id", "bank_id", "kind", "status"), r)) for r in
                     self.conn.execute("SELECT operation_id, bank_id, kind, status FROM"
                                       " hindsight_operations WHERE status='submitted'")]
        stop = self.run("budget stop", budget=low)
        after = {r[0]: r[1] for r in self.conn.execute(
            "SELECT operation_id, status FROM hindsight_operations")}
        swept = [{**o, "after": after.get(o["operation_id"]),
                  "server": (self.call("GET", self.bp(o["bank_id"],
                                                     f"/operations/{o['operation_id']}"))
                             or {}).get("status")} for o in submitted]
        recovery = self.settle("recovery after the stop")
        ev = {"spend": s, "stop_budget_usd": low, "first_run": first, "stop_run": stop,
              "in_flight_at_stop": swept, "recovery_runs": len(recovery),
              "unsettled_after_recovery": self.unsettled()}
        banks_cancelled = {o["bank_id"] for o in swept if o["after"] == "cancelled"}
        ok = (stop.get("budget_exceeded") == 1
              and (stop.get("business_bank") or {}).get("budget_exceeded") == 1
              and not ev["unsettled_after_recovery"])
        return _result("S_budget_stop_sweep", ok,
                       f"{len(submitted)} operations in flight at the stop, cancelled in "
                       f"{sorted(banks_cancelled) or 'no bank (they had finished)'}; recovered "
                       f"after {len(recovery)} run(s)", ev)

    def check_l(self) -> dict:
        from olo.hindsight.client import HindsightClient, HindsightConfig
        from olo.hindsight.lease import FencedClient, projection_lease
        from olo.projection import run_projection_stage
        from olo.store import LeaseLost, connect
        calls: list[dict] = []
        t0 = time.monotonic()

        class Recorded:
            def __init__(self, who: str) -> None:
                self._c = HindsightClient(HindsightConfig(
                    host=outer.host, port=outer.port, api_key=outer.tenant, bank_id=outer.cp,
                    timeout_s=2.0))
                self.request_bound_s = self._c.request_bound_s
                self.who = who

            def __getattr__(self, name: str):
                attr = getattr(self._c, name)

                def run(*args, **kw):
                    start = time.monotonic() - t0
                    try:
                        return attr(*args, **kw)
                    finally:
                        calls.append({"who": self.who, "call": name, "start": round(start, 3),
                                      "end": round(time.monotonic() - t0, 3)})
                return run

        outer = self
        ttl = 12
        mark = self.conn.execute("SELECT COALESCE(MAX(rowid),0) FROM hindsight_operations"
                                 ).fetchone()[0]
        self.add_email("es-verify-l1", self.C.REASSIGN[1], 29,
                       "Is there parking near the studio on Thursday evenings?")
        conn_a, conn_b = connect(self.db), connect(self.db)
        ev: dict[str, Any] = {"ttl_s": ttl, "request_bound_s": Recorded("x").request_bound_s}
        with projection_lease(conn_a, "holder-A", ttl=ttl) as lease_a:
            cfg_a = self.config(self.a.budget_usd, Recorded("A"))
            cfg_a = dataclasses.replace(cfg_a, business=None)
            ev["A_stage"] = _brief(run_projection_stage(conn_a, self.C.SOURCE, cfg_a,
                                                        lambda: datetime.now(UTC), lease=lease_a))
            ev["A_submitted"] = [r[0] for r in conn_a.execute(
                "SELECT operation_id FROM hindsight_operations WHERE status='submitted'"
                " AND bank_id=?", (self.cp,))]
            time.sleep(ttl + 3)                        # A paused past its lease
            b_acquired = round(time.monotonic() - t0, 3)
            ev["B_run"] = self.run("successor", conn=conn_b, client=Recorded("B"),
                                   owner="holder-B")
            try:
                FencedClient(Recorded("A"), lease_a).list_documents(bank_id=self.cp)
                ev["A_after_successor"] = "call made"
            except LeaseLost as exc:
                ev["A_after_successor"] = f"LeaseLost: {exc}"[:160]
        a_calls = [c for c in calls if c["who"] == "A"]
        b_calls = [c for c in calls if c["who"] == "B"]
        ev.update({"B_acquired_at_s": b_acquired, "A_calls": len(a_calls),
                   "A_last_call_end_s": max((c["end"] for c in a_calls), default=None),
                   "B_first_call_start_s": min((c["start"] for c in b_calls), default=None),
                   "A_calls_after_B_acquired": [c for c in a_calls if c["end"] > b_acquired],
                   "retains_after_A_acquired": self.conn.execute(
                       "SELECT COUNT(*) FROM hindsight_operations WHERE rowid>? AND"
                       " kind='retain' AND bank_id=?", (mark, self.cp)).fetchone()[0],
                   "B_submitted": ev["B_run"].get("submitted", 0)})
        conn_a.close()
        conn_b.close()
        ok = (ev["A_after_successor"].startswith("LeaseLost") and not ev["A_calls_after_B_acquired"]
              and "busy" not in ev["B_run"] and ev["retains_after_A_acquired"] == 1
              and not ev["B_submitted"]
              and ev["A_last_call_end_s"] is not None and ev["B_first_call_start_s"] is not None
              and ev["A_last_call_end_s"] < ev["B_first_call_start_s"])
        return _result("L_fencing", ok,
                       f"A's last request ended at {ev['A_last_call_end_s']} s, B's first began "
                       f"at {ev['B_first_call_start_s']} s; A after B: {ev['A_after_successor'][:9]}; "
                       f"retains since A acquired {ev['retains_after_A_acquired']}, by B "
                       f"{ev['B_submitted']}", ev)


def _all_ops(v: Verify, bank: str) -> list[dict]:
    from olo.hindsight.client import iter_operations
    return list(iter_operations(v.client, bank_id=bank))


def _brief(counts: dict) -> dict:
    out = {}
    for k, v in counts.items():
        if isinstance(v, dict):
            v = _brief(v)
        if v not in (0, None, "", {}, []):
            out[k] = v
    return out


def _result(check: str, ok: bool, summary: str, evidence: dict) -> dict:
    return {"check": check, "verdict": "PASS" if ok else "FAIL", "summary": summary,
            "evidence": evidence}


def verify(a) -> int:
    sys.path.insert(0, str(HERE))
    import x1_real_model as R
    v = Verify(a)
    out: dict[str, Any] = {"phase": "verify", "mode": a.mode,
                           "started": datetime.now(UTC).isoformat(timespec="seconds"),
                           "spend_at_start": v.spend(), "checks": []}

    def do(fn, *args):
        try:
            r = fn(*args)
        except CapReached as exc:
            r = {"check": fn.__name__, "verdict": "STOPPED", "summary": str(exc)}
        except Exception as exc:  # health: allow BLE001 -- a failing check is a recorded result
            r = {"check": fn.__name__, "verdict": "ERROR",
                 "summary": f"{type(exc).__name__}: {exc}"[:400]}
        out["checks"].append(r)
        print(f"[verify] {r['check']}: {r['verdict']} — {r['summary']}", flush=True)
        return r

    do(v.check_m)
    try:
        settle = v.settle("upgrade")
    except CapReached as exc:
        settle = [{"stopped": str(exc)}]
    do(v.check_c, settle)
    do(v.check_e)
    do(v.check_u)
    do(v.check_a)
    do(v.check_o)
    do(v.check_b)
    do(v.check_s)
    do(v.check_l)
    out["spend_at_end"] = v.spend()
    out["stage_log"] = v.log
    Path(a.json_out).write_text(json.dumps(R.mask(out), indent=1, sort_keys=True, default=str),
                                encoding="utf-8")
    print(json.dumps({"verdicts": {c["check"]: c["verdict"] for c in out["checks"]},
                      "spend": out["spend_at_end"]}))
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("phase", choices=("legacy", "verify"))
    p.add_argument("--base-url", required=True)
    p.add_argument("--key-file", required=True)
    p.add_argument("--work-dir", required=True)
    p.add_argument("--bank-prefix", default="x1v")
    p.add_argument("--mode", choices=("real", "stub"), default="real")
    p.add_argument("--stop-at-usd", type=float, required=True)
    p.add_argument("--budget-usd", type=float, default=2.0)
    p.add_argument("--legacy-scripts", default="")
    p.add_argument("--legacy-json", default="")
    p.add_argument("--quiet-s", type=float, default=20.0)
    p.add_argument("--json-out", required=True)
    a = p.parse_args(argv)
    return legacy(a) if a.phase == "legacy" else verify(a)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
