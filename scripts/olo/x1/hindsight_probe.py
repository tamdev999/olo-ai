#!/usr/bin/env python3
"""X1 pre-implementation probe of the deployed Hindsight build (1.2.1, fork 0eb02d8c41).

Establishes, against a disposable server, what Hindsight actually does for the things a
two-bank projection relies on: bank independence, counterparty-scoped retain/recall
(Olo's ``ent:<cid>`` tags), stable document replacement, removal, the reconciliation
readback, derived memory (observations), mental models and per-bank configuration.

Only synthetic data is used (Counterparty Alpha / Beta, ids ``cid_probe_a`` / ``cid_probe_b``).
Requests go through Olo's own client transport (loopback only, no redirects).  Whether an
item belongs to a counterparty is decided by exact ids and tags (document ids, memory-unit
ids, source-fact ids, entity names), never by reading text.

Run against a server from ``hindsight_probe_stack.sh up [--stub-llm]``:

    PYTHONPATH=. python scripts/olo/x1/hindsight_probe.py --base-url http://[::1]:18931 \
        --key-file /var/tmp/olo-x1-probe/tenant.key --bank-prefix x1probe [--stub-llm] \
        [--stub-url http://[::1]:18932] [--json-out results.json]

``--stub-llm`` says the server's LLM is the loopback stub (scripts/olo/x1/hindsight_stub_llm.py):
results of LLM-driven mechanisms are then labelled as verified with a stub, not real-model
behaviour.  Without it the server is expected to run the deployed configuration (LLM
provider ``none``).  Prints one JSON object per check.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import sys
import time
import urllib.parse
import uuid
from typing import Any

try:                                  # X1 layout
    from olo.hindsight.client import HindsightAPIError, HindsightClient, HindsightConfig, _request
except ImportError:                   # X0 layout
    from olo.m3.hindsight.client import HindsightAPIError, HindsightClient, HindsightConfig, _request
from olo.hindsight_reconcile import _matches, server_documents
from olo.projection import PROSE_SCOPE_TAG, PROSE_STRATEGY, STRUCTURED_STRATEGY, prepare_bank

A, B = "cid_probe_a", "cid_probe_b"
ENT = {A: f"ent:{A}", B: f"ent:{B}"}
LABEL = {A: "A", B: "B"}
YM = "ym:2026-11"
SHARED_ENTITY = "Supplier Gamma"
GATE_ENTITY = "ent_probe_gate_nine"
TAG_MODES = ("any", "all", "any_strict", "all_strict", "exact")
TERMINAL = {"completed", "failed", "cancelled"}
STUB_LABEL = "mechanism verified with a loopback stub model; not real-model behaviour"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _leaves(node: Any) -> list:
    """Every scalar inside a JSON value (to compare stored values by equality)."""
    if isinstance(node, dict):
        return [x for v in node.values() for x in _leaves(v)]
    if isinstance(node, list):
        return [x for v in node for x in _leaves(v)]
    return [node]


class Probe:
    def __init__(self, base_url: str, key: str, prefix: str, stub: bool, stub_url: str) -> None:
        u = urllib.parse.urlsplit(base_url)
        self.cfg = HindsightConfig(host=u.hostname or "", port=u.port or 80, api_key=key,
                                   bank_id=f"{prefix}-cp", timeout_s=120.0)
        self.client = HindsightClient(self.cfg)
        self.prefix, self.stub, self.stub_url = prefix, stub, stub_url
        self.mode = "loopback_stub_model" if stub else "deployed_llm_none"
        self.docs: dict[str, dict[str, str]] = {}      # bank -> document id -> owner label
        self.items: dict[str, dict[str, dict]] = {}    # bank -> document id -> item as sent

    # ── transport ────────────────────────────────────────────────────────────
    def call(self, method: str, path: str, body: Any = None, params: Any = None,
             cfg: HindsightConfig | None = None) -> tuple[int, Any]:
        try:
            return 200, _request(cfg or self.cfg, method, path, body, params)
        except HindsightAPIError as exc:
            raw = getattr(exc, "response_body", b"") or b""
            try:
                detail = json.loads(raw)
            except ValueError:
                detail = raw.decode("utf-8", "replace")[:300]
            return exc.status_code or 0, detail

    def bp(self, bank: str, suffix: str = "") -> str:
        return f"/v1/default/banks/{urllib.parse.quote(bank, safe='')}{suffix}"

    def bank(self, name: str) -> str:
        return f"{self.prefix}-{name}"

    def stub_log(self) -> list[dict]:
        u = urllib.parse.urlsplit(self.stub_url)
        if u.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("stub URL must be loopback")
        conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=10)
        try:
            conn.request("GET", "/_probe/log")
            return json.loads(conn.getresponse().read()).get("requests") or []
        finally:
            conn.close()

    # ── operations ───────────────────────────────────────────────────────────
    def wait_op(self, bank: str, op: str | None, timeout: float = 180.0) -> dict:
        if not op:
            return {"status": "no_operation"}
        deadline = time.monotonic() + timeout
        last: dict = {}
        while time.monotonic() < deadline:
            code, last = self.call("GET", self.bp(bank, f"/operations/{op}"))
            if code == 200 and last.get("status") in TERMINAL:
                return {k: last.get(k) for k in ("status", "operation_type", "error_message")}
            time.sleep(0.5)
        return {"status": "timeout", "last": last}

    def ensure_bank(self, bank: str, olo_prepare: bool = False) -> dict:
        code, _ = self.call("PUT", self.bp(bank), {})
        out = {"put_status": code}
        if olo_prepare:
            out["olo_prepare_bank"] = prepare_bank(self.client, bank)
        self.docs.setdefault(bank, {})
        self.items.setdefault(bank, {})
        return out

    def retain(self, bank: str, owner: str, items: list[dict], timeout: float = 180.0) -> dict:
        """Async retain with an operation id, as Olo submits; waits for the operation.  An
        operation still running at *timeout* (a retain the server keeps retrying) is cancelled."""
        if not self.stub and any(it.get("strategy") == PROSE_STRATEGY for it in items):
            timeout = min(timeout, 20.0)     # LLM extraction cannot run with provider "none"
        for it in items:
            self.docs.setdefault(bank, {})[it["document_id"]] = owner
            self.items.setdefault(bank, {})[it["document_id"]] = it
        try:
            resp = self.client.retain(items, operation_id=str(uuid.uuid4()), async_=True, bank_id=bank)
        except HindsightAPIError as exc:
            return {"status": "rejected", "http": exc.status_code,
                    "detail": str(getattr(exc, "response_body", b""))[:300]}
        state = self.wait_op(bank, resp.get("operation_id"), timeout)
        if state.get("status") == "timeout":
            state["cancel_http"] = self.call("DELETE", self.bp(bank, f"/operations/{resp['operation_id']}"))[0]
            state.pop("last", None)
        return state

    def consolidate(self, bank: str, scopes: list[list[str]] | None) -> dict:
        code, resp = self.call("POST", self.bp(bank, "/consolidate"),
                               {"observation_scopes": scopes} if scopes is not None else None)
        if code != 200:
            return {"http": code, "detail": resp}
        return {"http": code, "deduplicated": resp.get("deduplicated"),
                **self.wait_op(bank, resp.get("operation_id"))}

    # ── reads ────────────────────────────────────────────────────────────────
    def units(self, bank: str) -> dict[str, dict]:
        """Every memory unit of the bank (facts and observations), with its owner set."""
        out: dict[str, dict] = {}
        offset = 0
        while True:
            code, page = self.call("GET", self.bp(bank, "/memories/list"),
                                   params=[("limit", "500"), ("offset", str(offset))])
            items = (page or {}).get("items") or [] if code == 200 else []
            for it in items:
                out[it["id"]] = it
            if len(items) < 500:
                break
            offset += 500
        docs = self.docs.get(bank, {})
        for it in out.values():
            if it.get("document_id"):
                it["owner"] = {docs.get(it["document_id"], "unknown_document")}
        for it in out.values():
            if not it.get("document_id"):
                srcs = it.get("source_memory_ids") or []
                it["owner"] = set().union(*[out.get(s, {}).get("owner", {"unknown_source"}) for s in srcs]) \
                    if srcs else {"no_source"}
        return out

    def owner_of(self, bank: str, r: dict, units: dict[str, dict]) -> set[str]:
        doc = r.get("document_id")
        if doc and doc in self.docs.get(bank, {}):
            return {self.docs[bank][doc]}
        if r.get("id") in units:
            return set(units[r["id"]]["owner"])
        srcs = r.get("source_fact_ids") or r.get("source_memory_ids") or []
        if srcs:
            return set().union(*[units.get(s, {}).get("owner", {"unknown_source"}) for s in srcs])
        tags = set(r.get("tags") or [])
        by_tag = {LABEL[c] for c in (A, B) if ENT[c] in tags}
        return by_tag or {"unknown"}

    def recall(self, bank: str, query: str, **kw: Any) -> tuple[int, dict]:
        body = {"query": query, "max_tokens": 4096, "budget": "mid", "trace": False,
                "include": {"entities": {"max_tokens": 500}, "chunks": {"max_tokens": 4096},
                            "source_facts": {"max_tokens": 4096}}}
        body.update({k: v for k, v in kw.items() if v is not None})
        return self.call("POST", self.bp(bank, "/memories/recall"), body)

    def classify(self, bank: str, resp: dict, units: dict[str, dict] | None = None) -> dict:
        """Who every returned item belongs to: results, source facts, chunks and entities."""
        units = units if units is not None else self.units(bank)
        chunk_owner: dict[str, set] = {}
        for u in units.values():
            if u.get("chunk_id"):
                chunk_owner.setdefault(u["chunk_id"], set()).update(u["owner"])
        rows = []
        for r in resp.get("results") or []:
            rows.append({"id": r.get("id"), "type": r.get("type"), "document_id": r.get("document_id"),
                         "tags": r.get("tags"), "entities": r.get("entities"),
                         "owner": sorted(self.owner_of(bank, r, units))})
        facts = [{"id": k, "document_id": v.get("document_id"),
                  "owner": sorted(self.owner_of(bank, v, units))}
                 for k, v in (resp.get("source_facts") or {}).items()]
        chunks = [{"chunk_id": k, "owner": sorted(chunk_owner.get(k, {"unknown_chunk"}))}
                  for k in (resp.get("chunks") or {})]
        ents = []
        for name, state in (resp.get("entities") or {}).items():
            owner = {LABEL[c] for c in (A, B) if name == c} or {"shared_or_other"}
            ents.append({"name": name, "owner": sorted(owner),
                         "entity_observations": len((state or {}).get("observations") or [])})
        seen = set()
        for group in (rows, facts, chunks, ents):
            for x in group:
                seen.update(x["owner"])
        return {"results": rows, "source_facts": facts, "chunks": chunks, "entities": ents,
                "owners_seen": sorted(seen)}

    # ── synthetic items (shape mirrors olo/projection.py _signal_item / ledger items) ──
    @staticmethod
    def signal_item(doc: str, cid: str | None, content: str, *, extra_entities: tuple = (),
                    strategy: str = STRUCTURED_STRATEGY, prose: bool = False,
                    tags: list[str] | None = None, metadata: dict | None = None) -> dict:
        item: dict = {"content": content, "timestamp": "2026-11-03T10:00:00Z", "document_id": doc,
                      "entities": [], "resolve_entities": False, "tags": [YM] if tags is None else tags,
                      "metadata": {"signal_id": doc, "source": "probe", "kind": "email.received",
                                   "content_sha256": _sha(content), "render_version": "1",
                                   "is_llm_eligible": str(prose), **(metadata or {})},
                      "strategy": strategy, "context": "Email received"}
        if cid:
            item["entities"] = [{"text": cid, "type": "person"},
                                *({"text": e, "type": "organization"} for e in extra_entities)]
            item["tags"] = [*item["tags"], ENT[cid], *([PROSE_SCOPE_TAG] if prose else [])]
            item["observation_scopes"] = [[ENT[cid], "ym:*"], [ENT[cid]]]
        return item

    @staticmethod
    def ledger_item(cid: str, commitment: str, version: int, status: str, date: str,
                    current: bool = True) -> dict:
        content = (f"Commitment ledger state (authoritative record: olo.db).\n"
                   f"Commitment {commitment} · calendar.event · key none · customer {cid}.\n"
                   f"Status as of version {version}: {status}, date {date}.")
        return {"content": content, "timestamp": "2026-11-05T09:00:00Z",
                "document_id": f"ledger:{commitment}:v{version}",
                "entities": [{"text": cid, "type": "person"}], "resolve_entities": False,
                "tags": [ENT[cid], YM, "kind:ledger.state", "ledger:current" if current else "ledger:superseded"],
                "observation_scopes": [[ENT[cid], "ym:*"], [ENT[cid]]],
                "metadata": {"kind": "ledger.state", "commitment_id": commitment, "version": str(version),
                             "status": status, "scheduled_date": date, "content_sha256": _sha(content),
                             "render_version": "3"},
                "strategy": STRUCTURED_STRATEGY}

    def result(self, check: str, verdict: str, summary: str, evidence: dict,
               stub_driven: bool = False) -> dict:
        out = {"check": check, "mode": self.mode, "verdict": verdict, "summary": summary,
               "evidence": evidence}
        if stub_driven:
            out["label"] = STUB_LABEL
        return out

    # ══ checks ═══════════════════════════════════════════════════════════════
    def check1_version(self) -> dict:
        code_v, version = self.call("GET", "/version")
        code_o, openapi = self.call("GET", "/openapi.json")
        routes: dict[str, list[str]] = {}
        for path, ops in (openapi.get("paths") or {}).items() if code_o == 200 else []:
            for method, op in ops.items():
                for tag in op.get("tags") or ["untagged"]:
                    routes.setdefault(tag, []).append(f"{method.upper()} {path}")
        bad = HindsightConfig(host=self.cfg.host, port=self.cfg.port, api_key="not-the-tenant-key")
        anon = HindsightConfig(host=self.cfg.host, port=self.cfg.port, api_key="")
        auth = {"wrong_key": self.call("GET", "/v1/default/banks", cfg=bad)[0],
                "no_key": self.call("GET", "/v1/default/banks", cfg=anon)[0],
                "tenant_key": self.call("GET", "/v1/default/banks")[0]}
        b1, b2 = self.bank("iso1"), self.bank("iso2")
        for b, cid, text in ((b1, A, "Counterparty Alpha stores pallets in bay 3."),
                             (b2, B, "Counterparty Beta stores pallets in bay 8.")):
            self.ensure_bank(b, olo_prepare=True)
            self.retain(b, LABEL[cid], [self.signal_item("sig:probe-same-id", cid, text)])
        _, banks = self.call("GET", "/v1/default/banks")
        listed = sorted(x["bank_id"] for x in banks.get("banks") or [] if x["bank_id"] in (b1, b2))
        per_bank = {}
        for b in (b1, b2):
            units = self.units(b)
            code, resp = self.recall(b, "pallets bay storage")
            per_bank[b] = {"documents": [(d["id"], d["content_hash"]) for d in
                                         (self.client.list_documents(bank_id=b).get("items") or [])],
                           "recall_owners": self.classify(b, resp, units)["owners_seen"]}
        code_del, _ = self.call("DELETE", self.bp(b2))
        after = self.client.list_documents(bank_id=b1).get("items") or []
        independent = (per_bank[b1]["recall_owners"] == ["A"] and per_bank[b2]["recall_owners"] == ["B"]
                       and per_bank[b1]["documents"][0][1] != per_bank[b2]["documents"][0][1]
                       and len(after) == 1)
        verdict = "PASS" if (code_v == 200 and independent and auth["wrong_key"] in (401, 403)
                             and auth["no_key"] in (401, 403)) else "FAIL"
        return self.result("1_version_and_capabilities", verdict,
                           f"api_version={version.get('api_version')}; two banks under one tenant key hold the "
                           f"same document id independently; deleting one bank leaves the other intact",
                           {"version": version, "auth_status": auth, "routes_by_openapi_tag": routes,
                            "route_count": sum(len(v) for v in routes.values()),
                            "banks_listed": listed, "per_bank": per_bank,
                            "delete_bank_http": code_del, "bank1_documents_after_bank2_delete": len(after)})

    def _seed_counterparties(self, bank: str) -> dict:
        out = {"bank": self.ensure_bank(bank, olo_prepare=True)}
        out["A"] = self.retain(bank, "A", [
            self.signal_item("sig:probe-a-1", A, "Counterparty Alpha requires deliveries at loading dock 47 "
                                                 "on Tuesday mornings."),
            self.signal_item("sig:probe-a-2", A, "Counterparty Alpha sources wooden crates from Supplier Gamma.",
                             extra_entities=(SHARED_ENTITY,)),
            self.ledger_item(A, "probe-cmt-a", 1, "CONFIRMED", "2026-11-20")])
        out["B"] = self.retain(bank, "B", [
            self.signal_item("sig:probe-b-1", B, "Counterparty Beta wants every invoice printed on "
                                                 "lavender paper."),
            self.signal_item("sig:probe-b-2", B, "Counterparty Beta sources steel pallets from Supplier Gamma.",
                             extra_entities=(SHARED_ENTITY,)),
            self.ledger_item(B, "probe-cmt-b", 1, "CONFIRMED", "2026-11-25")])
        out["untagged"] = self.retain(bank, "untagged", [
            self.signal_item("sig:probe-u-1", None, "Business-wide note: the warehouse closes at 18:00 on Fridays.",
                             tags=[])])
        out["unlinked"] = self.retain(bank, "unlinked", [
            self.signal_item("sig:probe-n-1", None, "Unverified sender asked about lavender paper stock.")])
        return out

    def check2_scoped(self) -> dict:
        bank = self.bank("cp")
        seed = self._seed_counterparties(bank)
        units = self.units(bank)
        queries = {"other_counterparty_fact": "lavender paper invoices",
                   "shared_entity": "Supplier Gamma steel pallets",
                   "generic": "customer requirements"}
        scoped: dict[str, dict] = {}
        leaks = []
        for qname, q in queries.items():
            for mode in TAG_MODES:
                code, resp = self.recall(bank, q, tags=[ENT[A]], tags_match=mode)
                c = self.classify(bank, resp, units) if code == 200 else {"http": code, "detail": resp}
                scoped[f"{qname}/{mode}"] = {"http": code, "owners_seen": c.get("owners_seen"),
                                            "result_count": len(c.get("results") or []),
                                            "result_owners": [r["owner"] for r in c.get("results") or []],
                                            "entities": c.get("entities")}
                if "B" in (c.get("owners_seen") or []):
                    leaks.append({"query": qname, "tags_match": mode, "detail": c})
            code, resp = self.recall(bank, q, tag_groups=[{"tags": [ENT[A]], "match": "all_strict"}])
            c = self.classify(bank, resp, units)
            scoped[f"{qname}/tag_groups_all_strict"] = {"http": code, "owners_seen": c["owners_seen"]}
            if "B" in c["owners_seen"]:
                leaks.append({"query": qname, "tags_match": "tag_groups", "detail": c})
        code, resp = self.recall(bank, "lavender paper invoices")
        unfiltered = self.classify(bank, resp, units)
        ents = {}
        for label, params in (("no_filter", []), ("ent_a_any_strict", [("tags", ENT[A]), ("tags_match", "any_strict")]),
                              ("ent_a_all_strict", [("tags", ENT[A]), ("tags_match", "all_strict")])):
            code, page = self.call("GET", self.bp(bank, "/entities"), params=params or None)
            ents[label] = [(e["canonical_name"], e["mention_count"]) for e in (page or {}).get("items") or []]
        code, graph = self.call("GET", self.bp(bank, "/entities/graph"),
                                params=[("tags", ENT[A]), ("tags_match", "all_strict")])
        graph_nodes = sorted(n["data"].get("label") for n in (graph or {}).get("nodes") or [])
        code, mgraph = self.call("GET", self.bp(bank, "/graph"), params=[("tags", ENT[A]), ("tags_match", "all_strict")])
        verdict = "FAIL" if leaks else "PASS"
        return self.result(
            "2_counterparty_scoped_retrieval", verdict,
            "no Beta item (result, document id, chunk, source fact, entity) in any Alpha-scoped recall"
            if not leaks else f"{len(leaks)} Alpha-scoped recalls returned a Beta item",
            {"seed": seed, "scoped_recalls_tags_ent_a": scoped, "leaks": leaks,
             "unfiltered_recall_owners": unfiltered["owners_seen"],
             "unfiltered_result_owners": [r["owner"] for r in unfiltered["results"]],
             "entities_endpoint": ents, "entity_graph_nodes_ent_a_all_strict": graph_nodes,
             "memory_graph_endpoint_http": code,
             "notes": "tags_match any/all also admit untagged memories (owner 'untagged'); "
                      "exact requires the memory's whole tag set to equal the filter"})

    def check3_replace(self) -> dict:
        bank = self.bank("cp")
        doc = "sig:probe-a-repl"
        v1 = "Counterparty Alpha's preferred carrier is Northwind Freight."
        v2 = "Counterparty Alpha's preferred carrier is Bluewater Logistics."
        it1 = self.signal_item(doc, A, v1, tags=[YM, "ledger:current"], metadata={"version": "1"})
        it2 = self.signal_item(doc, A, v2, tags=[YM, "ledger:superseded"], metadata={"version": "2"})
        r1 = self.retain(bank, "A", [it1])
        before = {k: v for k, v in self.units(bank).items() if v.get("document_id") == doc}
        _, ch1 = self.call("GET", self.bp(bank, f"/documents/{urllib.parse.quote(doc, safe='')}/chunks"))
        v1_chunks = {c.get("chunk_id"): c.get("chunk_text") for c in (ch1 or {}).get("items") or []}
        r2 = self.retain(bank, "A", [it2])
        units = self.units(bank)
        after = {k: v for k, v in units.items() if v.get("document_id") == doc}
        listed = [d for d in (self.client.list_documents(limit=500, bank_id=bank).get("items") or [])
                  if d["id"] == doc]
        _, got = self.call("GET", self.bp(bank, f"/documents/{urllib.parse.quote(doc, safe='')}"))
        _, ch2 = self.call("GET", self.bp(bank, f"/documents/{urllib.parse.quote(doc, safe='')}/chunks"))
        v2_chunk_texts = [c.get("chunk_text") for c in (ch2 or {}).get("items") or []]
        _, hist = self.call("GET", self.bp(bank, f"/documents/{urllib.parse.quote(doc, safe='')}/history"))
        stale_hits = []
        for q, tags in (("Northwind Freight carrier", [ENT[A]]), ("Northwind Freight carrier", None)):
            code, resp = self.recall(bank, q, tags=tags, tags_match="all_strict" if tags else None)
            for r in resp.get("results") or []:
                if r.get("id") in before or r.get("text") == v1:
                    stale_hits.append({"where": "result", "id": r.get("id")})
            for cid, ch in (resp.get("chunks") or {}).items():
                if ch.get("text") in v1_chunks.values() and ch.get("text") not in v2_chunk_texts:
                    stale_hits.append({"where": "chunk", "id": cid})
            for fid, f in (resp.get("source_facts") or {}).items():
                if fid in before or f.get("text") == v1:
                    stale_hits.append({"where": "source_fact", "id": fid})
        hist_items = hist if isinstance(hist, list) else (hist or {}).get("items") or []
        history_keeps_v1 = any(v == v1 for v in _leaves(hist_items))
        ok = (len(listed) == 1 and got.get("original_text") == v2 and not stale_hits
              and not (set(before) & set(after)) and all(u.get("text") == v2 for u in after.values())
              and set(listed[0].get("tags") or []) == set(it2["tags"])
              and {k: str(v) for k, v in (listed[0].get("document_metadata") or {}).items()} == it2["metadata"])
        return self.result(
            "3_stable_document_replacement", "PASS" if ok else "FAIL",
            "re-retaining the same document_id replaces content, units, chunks, tags and metadata; "
            "no V1 item is recallable" if ok else "V1 content survived replacement or the listing differs",
            {"retain_v1": r1, "retain_v2": r2, "v1_unit_ids": sorted(before), "v2_unit_ids": sorted(after),
             "v1_chunk_ids": sorted(v1_chunks), "v2_chunk_count": len(v2_chunk_texts),
             "v2_chunk_texts": v2_chunk_texts, "v1_chunk_texts": list(v1_chunks.values()),
             "history_kinds": [h.get("kind") for h in hist_items if isinstance(h, dict)],
             "listing_rows_for_document": len(listed),
             "listing": {k: listed[0].get(k) for k in ("content_hash", "tags", "document_metadata",
                                                       "created_at", "updated_at", "memory_unit_count")}
             if listed else None,
             "content_hash_is_sha256_of_v2": bool(listed) and listed[0].get("content_hash") == _sha(v2),
             "get_document_original_text_is_v2": got.get("original_text") == v2,
             "stale_v1_hits_in_recall": stale_hits,
             "history_endpoint_entries": len(hist_items) if isinstance(hist_items, list) else hist_items,
             "history_retains_v1_text": history_keeps_v1,
             "note": "chunk ids are '<bank>_<document_id>_<index>', so V1 and V2 share a chunk id; "
                     "V1/V2 are told apart by memory-unit ids and exact text equality"})

    def check4_delete(self) -> dict:
        bank = self.bank("cp")
        doc = "sig:probe-a-del"
        text = "Counterparty Alpha keeps a spare key at gate nine."
        r = self.retain(bank, "A", [self.signal_item(doc, A, text, extra_entities=(GATE_ENTITY,))])
        before = {k: v for k, v in self.units(bank).items() if v.get("document_id") == doc}
        _, ents0 = self.call("GET", self.bp(bank, "/entities"))
        qd = urllib.parse.quote(doc, safe="")
        _, ch0 = self.call("GET", self.bp(bank, f"/documents/{qd}/chunks"))
        chunk_texts = [c.get("chunk_text") for c in (ch0 or {}).get("items") or []]
        code_del, resp_del = self.call("DELETE", self.bp(bank, f"/documents/{qd}"))
        code_get, _ = self.call("GET", self.bp(bank, f"/documents/{qd}"))
        code_ch, ch = self.call("GET", self.bp(bank, f"/documents/{qd}/chunks"))
        code_hist, hist = self.call("GET", self.bp(bank, f"/documents/{qd}/history"))
        units = self.units(bank)
        left = [k for k in before if k in units]
        hits = []
        for tags in ([ENT[A]], None):
            code, resp = self.recall(bank, "spare key gate nine", tags=tags,
                                     tags_match="all_strict" if tags else None)
            hits += [x.get("id") for x in resp.get("results") or [] if x.get("id") in before or x.get("text") == text]
            hits += [k for k, c in (resp.get("chunks") or {}).items() if c.get("text") in chunk_texts]
        _, ents1 = self.call("GET", self.bp(bank, "/entities"))
        gate_before = [e for e in (ents0 or {}).get("items") or [] if e["canonical_name"] == GATE_ENTITY]
        gate_after = [e for e in (ents1 or {}).get("items") or [] if e["canonical_name"] == GATE_ENTITY]
        self.docs[bank].pop(doc, None)
        ok = code_del == 200 and code_get == 404 and not left and not hits
        return self.result(
            "4_document_removal", "PASS" if ok else "FAIL",
            "DELETE /documents/{id} removes the document, its units and chunks; nothing recallable"
            if ok else "something derived from the deleted document survived",
            {"retain": r, "delete_http": code_del, "delete_response": resp_del, "get_after_http": code_get,
             "chunks_after_http": code_ch, "chunks_after": (ch or {}).get("items") if code_ch == 200 else None,
             "history_after_http": code_hist,
             "history_after_entries": len(hist) if isinstance(hist, list) else hist,
             "units_before": len(before), "units_left": left, "recall_hits_after_delete": hits,
             "doc_only_entity_before": gate_before, "doc_only_entity_after": gate_after})

    def check5_reconcile(self) -> dict:
        bank = self.bank("cp")
        held = server_documents(self.client, bank)
        missing_bank = server_documents(self.client, self.bank("never-created"))
        rows = {}
        for doc, want in self.items.get(bank, {}).items():
            got = (held or {}).get(doc)
            if got is None:
                rows[doc] = {"present": False}
                continue
            rows[doc] = {"present": True, "olo_matches": _matches(got, want),
                         "fields": sorted(k for k in got if got.get(k) is not None),
                         "updated_at_present": bool(got.get("updated_at")),
                         "content_hash_is_sha256_of_content": got.get("content_hash") == _sha(want["content"])}
        expected_absent = {"sig:probe-a-del"}
        ok = (missing_bank is None and all(r.get("olo_matches") for d, r in rows.items() if r["present"])
              and all(r["present"] for d, r in rows.items() if d not in expected_absent))
        return self.result(
            "5_reconciliation_readback", "PASS" if ok else "FAIL",
            "the document listing returns id, tags, document_metadata, updated_at and content_hash; "
            "olo.hindsight_reconcile._matches holds for every retained document",
            {"server_documents": len(held or {}), "unknown_bank_returns": missing_bank, "documents": rows})

    def check6_observations(self) -> dict:
        bank = self.bank("obs")
        ev: dict[str, Any] = {"bank": self.ensure_bank(bank, olo_prepare=True)}
        prose = {A: ("sig:probe-a-p1", "Counterparty Alpha asked that all phone calls happen after 3pm."),
                 B: ("sig:probe-b-p1", "Counterparty Beta asked for weekly status emails every Monday.")}
        for cid, (doc, text) in prose.items():
            ev[f"retain_prose_{LABEL[cid]}"] = self.retain(bank, LABEL[cid], [self.signal_item(
                doc, cid, text, strategy=PROSE_STRATEGY, prose=True)])
            ev[f"retain_structured_{LABEL[cid]}"] = self.retain(bank, LABEL[cid], [
                self.ledger_item(cid, f"probe-cmt-{LABEL[cid].lower()}", 1, "CONFIRMED", "2026-11-20")])
        ev["pending_before"] = {
            "olo_prose": self.client.count_memories(consolidation_state="pending", tags=[PROSE_SCOPE_TAG], bank_id=bank),
            "kind_ledger_state": self.client.count_memories(consolidation_state="pending",
                                                            tags=["kind:ledger.state"], bank_id=bank)}
        ev["consolidation_1"] = self.consolidate(bank, [[PROSE_SCOPE_TAG]])
        ev["round_1"] = self._observations(bank)
        more = {A: ("sig:probe-a-p2", "Counterparty Alpha prefers to be invoiced in euros."),
                B: ("sig:probe-b-p2", "Counterparty Beta prefers to be invoiced in US dollars.")}
        for cid, (doc, text) in more.items():
            self.retain(bank, LABEL[cid], [self.signal_item(doc, cid, text, strategy=PROSE_STRATEGY, prose=True)])
        ev["consolidation_2"] = self.consolidate(bank, [[PROSE_SCOPE_TAG]])
        ev["round_2"] = self._observations(bank)
        if self.stub:
            ev["stub_consolidation_requests"] = self._stub_pools(bank)
        ev["scoped_observation_recall"] = self._scoped_obs_recall(bank)
        ev["replace_source"] = self._derived_after(bank, A, prose[A][0], replace_with=
                                                   "Counterparty Alpha asked that all phone calls happen before 10am.")
        ev["delete_source"] = self._derived_after(bank, B, prose[B][0], replace_with=None)
        ev["observation_scopes_endpoint"] = self.call("GET", self.bp(bank, "/observations/scopes"))[1]
        # A bank-wide consolidation (no scope): does it consume structured-no-llm memories,
        # whose strategy says enable_observations=False?
        ev["pending_structured_before_bankwide"] = self.client.count_memories(
            consolidation_state="pending", tags=["kind:ledger.state"], bank_id=bank)
        ev["bankwide_consolidation"] = self.consolidate(bank, None)
        units = self.units(bank)
        structured = {k for k, u in units.items() if (u.get("document_id") or "").startswith("ledger:")}
        ev["observations_citing_structured_memories"] = [
            {"id": k, "tags": u.get("tags"), "owner": sorted(u["owner"])} for k, u in units.items()
            if u.get("fact_type") == "observation" and set(u.get("source_memory_ids") or []) & structured]
        ev["pending_structured_after_bankwide"] = self.client.count_memories(
            consolidation_state="pending", tags=["kind:ledger.state"], bank_id=bank)
        obs_total = ev["round_2"]["observation_count"]
        ev["final"] = self._observations(bank)
        mixed = ev["round_2"]["mixed_owner_observations"] + ev["final"]["mixed_owner_observations"]
        leak = any("B" in (v.get("owners_seen") or []) for v in ev["scoped_observation_recall"].values())
        cross_pool = any(r.get("cross_counterparty") for r in ev.get("stub_consolidation_requests") or [])
        if not obs_total:
            verdict, summary = "OBSERVED", "no observations were produced in this mode"
        elif mixed or leak or cross_pool:
            verdict, summary = "FAIL", "an observation or consolidation request crossed counterparty scopes"
        else:
            verdict, summary = "PASS", ("observations stay within one counterparty scope; see replace/delete "
                                        "evidence for derived-memory lifecycle")
        return self.result("6_derived_memory_observations", verdict, summary, ev, stub_driven=self.stub)

    def _observations(self, bank: str) -> dict:
        units = self.units(bank)
        obs = [u for u in units.values() if u.get("fact_type") == "observation"]
        return {"observation_count": len(obs),
                "observations": [{"id": o["id"], "tags": o.get("tags"), "owner": sorted(o["owner"]),
                                  "source_count": len(o.get("source_memory_ids") or [])} for o in obs],
                "mixed_owner_observations": [o["id"] for o in obs if len(o["owner"] & {"A", "B"}) > 1],
                "world_units_by_owner": {lab: sum(1 for u in units.values() if u.get("fact_type") != "observation"
                                                  and lab in u["owner"]) for lab in ("A", "B")}}

    def _stub_pools(self, bank: str) -> list[dict]:
        """What each consolidation request the stub received contained, by owner (exact text
        equality between the prompt's fact/observation entries and this bank's units)."""
        units = self.units(bank)
        by_text: dict[str, set] = {}
        for u in units.values():
            by_text.setdefault(u.get("text") or "", set()).update(u["owner"])
        out = []
        for req in self.stub_log():
            if req.get("kind") != "consolidation":
                continue
            fact_owner: set = set()
            for line in (req.get("facts") or {}).values():
                for t, own in by_text.items():
                    if t and line.startswith(t):
                        fact_owner |= own
            pool_owner: set = set()
            for o in req.get("pool") or []:
                pool_owner |= by_text.get(o.get("text") or "", {"observation_not_found"})
            cp = (fact_owner | pool_owner) & {"A", "B"}
            out.append({"seq": req.get("seq"), "facts": len(req.get("facts") or {}),
                        "pool": len(req.get("pool") or []), "fact_owners": sorted(fact_owner),
                        "pool_owners": sorted(pool_owner), "cross_counterparty": len(cp) > 1})
        return out

    def _scoped_obs_recall(self, bank: str) -> dict:
        units = self.units(bank)
        out = {}
        for mode in ("any", "all", "any_strict", "all_strict"):
            for q in ("weekly status emails Monday", "invoiced in US dollars"):
                code, resp = self.recall(bank, q, tags=[ENT[A]], tags_match=mode, types=["observation"])
                c = self.classify(bank, resp, units) if code == 200 else {}
                out[f"{mode}/{q}"] = {"http": code, "owners_seen": c.get("owners_seen"),
                                      "result_owners": [r["owner"] for r in c.get("results") or []]}
        return out

    def _derived_after(self, bank: str, cid: str, doc: str, replace_with: str | None) -> dict:
        units = self.units(bank)
        src = {k for k, v in units.items() if v.get("document_id") == doc}
        derived = {k: v for k, v in units.items() if v.get("fact_type") == "observation"
                   and set(v.get("source_memory_ids") or []) & src}
        if replace_with is None:
            action = {"delete_http": self.call("DELETE", self.bp(bank, f"/documents/{urllib.parse.quote(doc, safe='')}"))[0]}
            self.docs[bank].pop(doc, None)
        else:
            action = {"retain_v2": self.retain(bank, LABEL[cid], [self.signal_item(
                doc, cid, replace_with, strategy=PROSE_STRATEGY, prose=True)])}

        def state() -> dict:
            now = self.units(bank)
            rows = {}
            for oid, o in derived.items():
                cur = now.get(oid)
                code, resp = self.recall(bank, o.get("text") or "observation", types=["observation"])
                recallable = any(r.get("id") == oid for r in resp.get("results") or [])
                rows[oid] = {"exists": cur is not None,
                             "sources_now": len((cur or {}).get("source_memory_ids") or []),
                             "still_cites_old_source": bool(set((cur or {}).get("source_memory_ids") or []) & src),
                             "text_unchanged": cur is not None and cur.get("text") == o.get("text"),
                             "recallable_unscoped": recallable}
            return rows

        after = state()
        pending = self.client.count_memories(consolidation_state="pending", tags=[PROSE_SCOPE_TAG], bank_id=bank)
        cons = self.consolidate(bank, [[PROSE_SCOPE_TAG]])
        return {"source_units": len(src), "derived_observations": len(derived), **action,
                "immediately_after": after, "pending_prose_after": pending,
                "consolidation_after": cons, "after_reconsolidation": state(),
                "observations_now": self._observations(bank)["observations"]}

    def check7_mental_models(self) -> dict:
        bank = self.bank("biz")
        ev: dict[str, Any] = {"bank": self.ensure_bank(bank)}
        self.docs[bank] = {}
        ev["retain_1"] = self.retain(bank, "business", [self.signal_item(
            "biz:offer-1", None, "The business offers same-day delivery inside the city.", tags=["scope:business"])])
        ev["consolidation_1"] = self.consolidate(bank, None)
        trig_auto = {"refresh_after_consolidation": True}
        made = {}
        for mid, trig in (("mm-auto", trig_auto), ("mm-manual", {"refresh_after_consolidation": False})):
            code, resp = self.call("POST", self.bp(bank, "/mental-models"), {
                "id": mid, "name": f"Business summary ({mid})", "source_query": "What does the business offer?",
                "tags": ["scope:business"], "max_tokens": 512, "trigger": trig})
            made[mid] = {"http": code, "response": resp,
                         "operation": self.wait_op(bank, (resp or {}).get("operation_id")) if code == 200 else None}
        ev["create"] = made
        ev["after_create"] = {m: self._mm(bank, m) for m in made}
        code, resp = self.call("POST", self.bp(bank, "/mental-models"), {
            "id": "mm-verbatim", "name": "Verbatim attempt", "source_query": "What does the business offer?",
            "content": "VERBATIM CONTENT SET BY CALLER"})
        ev["create_with_content_field"] = {"http": code, "detail": resp if code != 200 else None,
                                           "stored": self._mm(bank, "mm-verbatim") if code == 200 else None}
        code, resp = self.call("PATCH", self.bp(bank, "/mental-models/mm-manual"),
                               {"content": "VERBATIM CONTENT SET BY CALLER"})
        ev["patch_with_content_field"] = {"http": code, "detail": resp if code != 200 else None,
                                          "content_now_verbatim": self._mm(bank, "mm-manual").get("content")
                                          == "VERBATIM CONTENT SET BY CALLER"}
        code, resp = self.call("PATCH", self.bp(bank, "/mental-models/mm-manual"),
                               {"name": "Business summary (mm-manual, renamed)",
                                "content": "VERBATIM CONTENT SET BY CALLER"})
        now = self._mm(bank, "mm-manual")
        ev["patch_with_name_and_content_field"] = {
            "http": code, "content_now_verbatim": now.get("content") == "VERBATIM CONTENT SET BY CALLER",
            "content_unchanged": now.get("content_sha") == ev["after_create"]["mm-manual"].get("content_sha")}
        ev["retain_2"] = self.retain(bank, "business", [self.signal_item(
            "biz:offer-2", None, "The business closes for inventory on the last Friday of each month.",
            tags=["scope:business"])])
        ev["consolidation_2"] = self.consolidate(bank, None)
        before = ev["after_create"]
        deadline = time.monotonic() + 60
        auto_now = self._mm(bank, "mm-auto")
        while time.monotonic() < deadline and auto_now.get("last_refreshed_at") == before["mm-auto"].get("last_refreshed_at"):
            time.sleep(1)
            auto_now = self._mm(bank, "mm-auto")
        ev["after_consolidation_2"] = {"mm-auto": auto_now, "mm-manual": self._mm(bank, "mm-manual")}
        code, resp = self.call("POST", self.bp(bank, "/mental-models/mm-manual/refresh"), {})
        ev["explicit_refresh"] = {"http": code, "operation": self.wait_op(bank, (resp or {}).get("operation_id"))
                                  if code == 200 else resp}
        ev["after_explicit_refresh"] = {"mm-manual": self._mm(bank, "mm-manual")}
        _, ops = self.call("GET", self.bp(bank, "/operations"), params=[("limit", "50")])
        ev["operations"] = [{k: o.get(k) for k in ("operation_type", "status", "created_at")}
                            for o in (ops or {}).get("operations") or []]
        ev["scoped_model_in_counterparty_bank"] = self._scoped_mm()
        a0, a1 = before["mm-auto"], ev["after_consolidation_2"]["mm-auto"]
        m1, m2 = ev["after_consolidation_2"]["mm-manual"], ev["after_explicit_refresh"]["mm-manual"]
        facts = {
            "auto_refreshed_after_consolidation": bool(a0.get("last_refreshed_at")) and
            a1.get("last_refreshed_at") != a0.get("last_refreshed_at"),
            "auto_content_changed": a1.get("content_sha") != a0.get("content_sha"),
            "manual_untouched_by_consolidation": m1.get("last_refreshed_at") == before["mm-manual"].get("last_refreshed_at"),
            "manual_stale_flag_after_new_data": m1.get("is_stale"),
            "manual_refreshed_on_request": bool(m2.get("last_refreshed_at")) and
            m2.get("last_refreshed_at") != m1.get("last_refreshed_at"),
            "manual_content_changed_on_request": m2.get("content_sha") != m1.get("content_sha"),
            "verbatim_content_accepted": bool(ev["create_with_content_field"].get("stored") and
                                              ev["create_with_content_field"]["stored"].get("content")
                                              == "VERBATIM CONTENT SET BY CALLER")
            or ev["patch_with_content_field"]["content_now_verbatim"]
            or ev["patch_with_name_and_content_field"]["content_now_verbatim"]}
        ev["facts"] = facts
        if not any(v.get("http") == 200 for v in made.values()) or not before["mm-auto"].get("last_refreshed_at"):
            verdict = "OBSERVED"
        else:
            verdict = "PASS" if (facts["auto_refreshed_after_consolidation"] and facts["manual_refreshed_on_request"]
                                 and not facts["verbatim_content_accepted"]) else "OBSERVED"
        return self.result("7_mental_models", verdict,
                           "; ".join(f"{k}={v}" for k, v in facts.items()), ev, stub_driven=self.stub)

    def _mm(self, bank: str, mid: str) -> dict:
        code, m = self.call("GET", self.bp(bank, f"/mental-models/{mid}"))
        if code != 200:
            return {"http": code}
        based = ((m.get("reflect_response") or {}).get("based_on") or {})
        return {"http": code, "content": m.get("content"), "content_sha": _sha(m.get("content") or ""),
                "tags": m.get("tags"), "trigger": m.get("trigger"),
                "last_refreshed_at": m.get("last_refreshed_at"), "last_memory_seen_at": m.get("last_memory_seen_at"),
                "last_refresh_failed_at": m.get("last_refresh_failed_at"), "is_stale": m.get("is_stale"),
                "based_on_counts": {k: len(v) for k, v in based.items() if isinstance(v, list)},
                "based_on": based}

    def _scoped_mm(self) -> dict:
        """A mental model scoped to Alpha's tag in a bank holding both counterparties: which
        owners' memories did its refresh read?"""
        bank = self.bank("obs") if self.stub else self.bank("cp")
        code, resp = self.call("POST", self.bp(bank, "/mental-models"), {
            "id": "mm-alpha", "name": "Alpha summary", "source_query": "What does this customer require?",
            "tags": [ENT[A]], "max_tokens": 512})
        op = self.wait_op(bank, (resp or {}).get("operation_id")) if code == 200 else resp
        m = self._mm(bank, "mm-alpha")
        units = self.units(bank)
        owners: set = set()
        cited = []
        for kind, items in (m.get("based_on") or {}).items():
            for x in items if isinstance(items, list) else []:
                own = self.owner_of(bank, x, units) if isinstance(x, dict) else {"unknown"}
                owners |= own
                cited.append({"kind": kind, "id": x.get("id") if isinstance(x, dict) else None, "owner": sorted(own)})
        return {"bank": bank, "create_http": code, "operation": op, "tags": m.get("tags"),
                "based_on_owners": sorted(owners), "based_on": cited,
                "content_present": bool(m.get("content"))}

    def check8_bank_config(self) -> dict:
        fresh = self.bank("fresh")
        ev: dict[str, Any] = {"create": self.ensure_bank(fresh)}
        _, cfg0 = self.call("GET", self.bp(fresh, "/config"))
        _, cfg_cp = self.call("GET", self.bp(self.bank("cp"), "/config"))
        keys = ("enable_observations", "enable_auto_consolidation", "retain_extraction_mode",
                "retain_strategies", "default_observation_scopes", "consolidation_strategies")
        ev["fresh_bank_resolved"] = {k: (cfg0.get("config") or {}).get(k) for k in keys}
        ev["fresh_bank_overrides"] = cfg0.get("overrides")
        ev["olo_prepared_bank_overrides"] = cfg_cp.get("overrides")
        code, r = self.call("PATCH", self.bp(fresh, "/config"), {"updates": {"enable_observations": True}})
        ev["patch_enable_observations_true"] = {"http": code,
                                                "resolved_after": (r.get("config") or {}).get("enable_observations")
                                                if code == 200 else r}
        code, r = self.call("PATCH", self.bp(fresh, "/config"), {"updates": {"llm_provider": "openai"}})
        ev["patch_static_llm_provider"] = {"http": code, "detail": r if code != 200 else "accepted"}
        code, r = self.call("PATCH", self.bp(fresh, "/config"), {"updates": {"retain_strategies": {
            "probe-a": {"retain_extraction_mode": "chunks", "enable_observations": False}}}})
        code2, r2 = self.call("PATCH", self.bp(fresh, "/config"), {"updates": {"retain_strategies": {
            "probe-b": {"retain_extraction_mode": "chunks"}}}})
        ev["retain_strategies_patch_is_wholesale"] = {
            "http": [code, code2], "after_second_patch": sorted(((r2.get("config") or {}).get("retain_strategies") or {}))
            if code2 == 200 else r2}
        ev["retain_with_unregistered_strategy"] = self.retain(fresh, "A", [self.signal_item(
            "sig:probe-unreg", A, "Counterparty Alpha probe for an unregistered strategy name.",
            strategy="never-registered")])
        doc_listing = [d for d in self.client.list_documents(bank_id=fresh).get("items") or []
                       if d["id"] == "sig:probe-unreg"]
        ev["unregistered_strategy_document"] = doc_listing[0].get("retain_params") if doc_listing else None
        code, r = self.call("DELETE", self.bp(fresh, "/config"))
        ev["delete_config_http"] = code
        _, cfg1 = self.call("GET", self.bp(fresh, "/config"))
        ev["overrides_after_delete"] = cfg1.get("overrides")
        ev["structured_pending_consolidation"] = self.client.count_memories(
            consolidation_state="pending", tags=["kind:ledger.state"], bank_id=self.bank("cp"))
        return self.result("8_bank_level_config", "OBSERVED",
                           "observations, auto-consolidation and retain strategies are per-bank config "
                           "overrides (PATCH /config); see evidence for what the server resolves", ev)

    def run(self) -> list[dict]:
        out = []
        for fn in (self.check1_version, self.check2_scoped, self.check3_replace, self.check4_delete,
                   self.check5_reconcile, self.check6_observations, self.check7_mental_models,
                   self.check8_bank_config):
            try:
                res = fn()
            except Exception as exc:  # a failing check is a result, not the end of the probe
                res = self.result(fn.__name__, "ERROR", f"{type(exc).__name__}: {str(exc)[:300]}", {})
            print(json.dumps(res, default=list), flush=True)
            out.append(res)
        return out


def main() -> int:
    ap = argparse.ArgumentParser(description="X1 Hindsight behaviour probe (synthetic data only)")
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--key-file", required=True)
    ap.add_argument("--bank-prefix", default="x1probe")
    ap.add_argument("--stub-llm", action="store_true")
    ap.add_argument("--stub-url", default="http://[::1]:18932")
    ap.add_argument("--json-out")
    a = ap.parse_args()
    with open(a.key_file, encoding="utf-8") as fh:
        key = fh.read().strip()
    probe = Probe(a.base_url, key, a.bank_prefix, a.stub_llm, a.stub_url)
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    results = probe.run()
    if a.json_out:
        with open(a.json_out, "w", encoding="utf-8") as fh:
            json.dump({"mode": probe.mode, "started_utc": started, "bank_prefix": a.bank_prefix,
                       "stub_llm": a.stub_llm, "checks": results}, fh, indent=2, default=list)
    return 0


if __name__ == "__main__":
    sys.exit(main())
