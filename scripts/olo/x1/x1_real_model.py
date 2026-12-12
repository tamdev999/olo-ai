#!/usr/bin/env python3
"""X1 verification with a model behind Hindsight (audit finding B7): memory intelligence, not
only integration mechanics.

Builds the varied synthetic business of ``scripts/olo/x1/real_corpus.py`` in a fresh olo.db
through Olo's own writers, then drives the real ``olo.projection.run_projection_stage`` for both
bank roles — repeatedly, as the scheduler would — through the real ``HindsightClient`` and the
real ``UsageGuard`` (per-bank budget), and reads every result back from the server:

  1. prose retention: facts extracted from each counterparty's emails (memory units per document)
  2. counterparty consolidation on the scheduled path: observations, scoped per counterparty
  3. business-bank consolidation on the scheduled path: observations in the business bank
  4. both business mental models: generated content, refreshed after a consolidation
  5. isolation, including derived memory, read from the server
  6. replacement, retirement (retract / scope / hold) and the durable mental-model refresh
     (``hindsight_refresh_due`` set, cleared only after the refresh; the retired text gone)
  7. removal of superseded interpretations: a legacy ``ledger:`` document and an untracked
     ``bizoutcome:<24-hex digest>`` orphan, with the observations citing them
  8. the recall measurement (``recall_measurement.py`` over ``real_model_questions.json``)

The server is started by ``hindsight_probe_stack.sh up --real-model`` (or ``--stub-llm`` to
check this script without model spend).  This script never sees a model key: the key lives only
in the server process's environment.  It stops starting model work once the two banks' spend,
read from the server's trace, reaches ``--stop-at-usd``.

Evidence is sanitized: email addresses and phone-shaped digit runs are masked before writing.

    PYTHONPATH=. python scripts/olo/x1/x1_real_model.py --base-url http://[::1]:18931 \
        --key-file /var/tmp/olo-x1-probe/tenant.key --work-dir /var/tmp/olo-x1-probe/real \
        --mode real|stub --json-out out.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.parse
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import real_corpus as C  # noqa: E402  (sibling data module)
import recall_measurement as rm  # noqa: E402

from olo.hindsight.budget import COST_INPUT_PER_M, COST_OUTPUT_PER_M, UsageGuard  # noqa: E402
from olo.hindsight.client import (  # noqa: E402
    HindsightAPIError,
    HindsightClient,
    HindsightConfig,
    _request,
)
from olo.hindsight_reconcile import reconcile_bank, server_documents  # noqa: E402
from olo.projection import (  # noqa: E402
    ROLES,
    STRUCTURED_STRATEGY,
    ProjectionConfig,
    desired_documents,
    ledger_document_owners,
    run_projection_stage,
)

QUESTIONS = Path(__file__).resolve().parent / "real_model_questions.json"
MODELS = ("olo-business-operations", "olo-owner-responses")
HANDLE = re.compile(r"(?<![a-z])(?:sig|ledger|bc|outcome):|cid_")   # technical: handle grammar
EMAIL = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
PHONE_RUN = re.compile(r"\+?\d[\d\s().\-]{5,}\d")
#: The corpus's phone numbers as digits (masking matches these, not every long digit run).
PHONES = tuple(re.sub(r"\D", "", c[2]) for c in C.CONTACTS.values())
STUB_LABEL = "mechanism verified with a loopback stub model; not real-model behaviour"
#: Distinctive phrases of each text check 6 removes from the business bank (a model may
#: paraphrase, so a phrase, not the sentence, is searched; lower-case).
RETIRED_PHRASES = {
    "hours v1 (replaced)": ("open at ten", "close at six"),
    "parking (retracted)": ("gravel",),
    "holiday (scoped to a counterparty)": ("christmas",),
    "vip v1 (superseded by a held version)": ("repeat customer", "priority booking"),
    "deliveries v1 (superseded by a held version)": ("deliveries are made",),
}


#: Concept families for the retired vip v1 policy ("Repeat customers get priority booking for
#: weekend classes."), so a paraphrase is found, not only the sentence.
FAMILIES = {
    "customer": re.compile(r"\b(repeat|returning|regular|loyal|existing|long-standing|frequent)[\s-]+"
                           r"(customer|client|student|member|visitor)s?\b|\brepeat-customer", re.I),
    "priority": re.compile(r"\b(priorit\w*|precedence|first (call|dibs|choice|refusal)|reserved?|"
                           r"set aside|held back|preferential)\b", re.I),
    "weekend": re.compile(r"\bweekends?\b|\bsaturday|\bsunday", re.I),
}
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


def concept_hits(text: str) -> list[dict]:
    """Every sentence of *text* in which a concept family of the retired policy appears, with the
    families present; ``policy`` marks a sentence holding customer+priority or priority+weekend."""
    out = []
    for sent in SENTENCE.split(text or ""):
        fam = sorted(k for k, rx in FAMILIES.items() if rx.search(sent))
        if fam:
            policy = ("customer" in fam and "priority" in fam) or ("priority" in fam and "weekend" in fam)
            out.append({"families": fam, "policy_shape": policy, "sentence": sent.strip()})
    return out


class CapReached(RuntimeError):
    """The run's total model spend reached its stop line; no more model work is started."""


def mask(node: Any) -> Any:
    """Evidence without email addresses or phone-shaped digit runs."""
    if isinstance(node, dict):
        return {k: mask(v) for k, v in node.items()}
    if isinstance(node, list):
        return [mask(v) for v in node]
    if isinstance(node, str):
        out = EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", node)

        def phone(m: re.Match) -> str:
            digits = re.sub(r"\D", "", m.group(0))
            hit = len(digits) >= 7 and any(p.endswith(digits) or digits.endswith(p[-7:]) for p in PHONES)
            return "<phone>" if hit else m.group(0)
        return PHONE_RUN.sub(phone, out)
    return node


def excerpt(text: str, n: int = 240) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n] + "…"


# ── the invented business ────────────────────────────────────────────────────

def _signal(sid: str, direction: str, day: int, subject: str, text: str):
    from olo.signals import ContentBlob, NormalizedSignal
    data = text.encode()
    sha = hashlib.sha256(data).hexdigest()
    return NormalizedSignal(
        source=C.SOURCE, external_id=sid, kind="email.content",
        occurred_at=datetime(2026, 11, day, 14, tzinfo=UTC), subject=subject,
        payload={"direction": direction,
                 "content_refs": [{"sha256": sha, "media_type": "text/plain",
                                   "size": len(data), "role": "body"}]},
        blobs=(ContentBlob(sha, "text/plain", data),))


def executor_config(work: Path) -> Path:
    """A valid executor configuration (the shape tests/olo/memory/test_vault.py uses)."""
    cred = work / "calendar-credential.json"
    cred.write_text("{}")
    cfg = {"business_id": "juniper", "allowed_uids": [1000], "operator_uids": [1001],
           "socket": str(work / "b.sock"), "operator_socket": str(work / "o.sock"),
           "ledger": str(work / "olo.db"), "store": str(work / "exec.db"),
           "approval_ttl_seconds": 600,
           "calendar": {"account": C.OWNER, "credential": str(cred)},
           "test_only_calendar_api": "http://127.0.0.1:9",
           "scheduling": {"time_zone": "America/New_York",
                          "hours": {d: [["10:00", "18:00"]] for d in ("tue", "wed", "thu", "fri", "sat")},
                          "min_notice_minutes": 1440, "buffer_before_minutes": 15,
                          "buffer_after_minutes": 15, "slot_step_minutes": 30}}
    path = work / "executor.json"
    path.write_text(json.dumps(cfg))
    return path


def state_fact(conn, fact_id: str, statement: str, *, scope=None, retract=False,
               stated_at="2026-11-01T09:00:00+00:00"):
    from olo.memory.vault import state_fact as _state
    return _state(conn, fact_id, statement, author=C.OWNER, approver=C.OWNER,
                  approval="owner entered it", source_handle="owner:entry-1",
                  stated_at=stated_at, recorded_at=C.NOW, scope_contact_id=scope, retract=retract)


def build_world(work: Path):
    from olo.adapters.contacts import migrate_contacts
    from olo.ledger import ProviderRevision, migrate as migrate_ledger, reassign, record
    from olo.memory.business_commitments import record_commitment
    from olo.memory.outcomes import record_outcome
    from olo.memory.schema import migrate as migrate_memory
    from olo.memory.vault import bind_owner, state_profile
    from olo.store import acquire_run, connect, finish_run, ingest_batch, migrate
    work.mkdir(parents=True, exist_ok=True)
    conn = connect(work / "olo.db")
    for m in (migrate, migrate_contacts, migrate_ledger, migrate_memory):
        m(conn)
    for oid, name in C.ORGS.items():
        conn.execute("INSERT INTO organizations (id, name, source, created_at, updated_at)"
                     " VALUES (?,?, 'x1-real', ?, ?)", (oid, name, C.NOW, C.NOW))
    for cid, (name, email, phone, org) in C.CONTACTS.items():
        conn.execute("INSERT INTO contacts (id, organization_id, display_name, source,"
                     " created_at, updated_at) VALUES (?,?,?,?,?,?)",
                     (cid, org, name, "x1-real", C.NOW, C.NOW))
        for kind, value in (("email", email), ("phone", phone)):
            conn.execute("INSERT INTO contact_identifiers (identifier_type, identifier_value,"
                         " contact_id, source, verified_at) VALUES (?,?,?, 'x1-real', ?)",
                         (kind, value, cid, C.NOW))
    conn.commit()
    run = acquire_run(C.SOURCE, "x1-real", conn)
    ingest_batch(C.SOURCE, run, tuple(_signal(s, d, day, subj, t)
                                      for s, _, d, day, subj, t in C.MESSAGES), "c1", None, conn)
    finish_run(C.SOURCE, run, "succeeded", conn)
    for sid, cid, *_ in C.MESSAGES:
        conn.execute("INSERT OR REPLACE INTO signal_resolution (signal_id, source,"
                     " identity_status, contact_id, commitment_status, created_at, updated_at)"
                     " VALUES (?,?,'resolved',?,'skipped',?,?)", (sid, C.SOURCE, cid, C.NOW, C.NOW))
    conn.commit()
    bind_owner(conn, C.OWNER, verified_via="x1 real-model check: invented owner", now=C.NOW)
    first_signal = {cid: next(s for s, c, d, *_ in C.MESSAGES if c == cid and d == "sent")
                    for cid in C.CONTACTS}
    for key, contact, revisions in C.PROVIDER:
        for n, (change, day, slot) in enumerate(revisions, 1):
            res = record(conn, ProviderRevision(
                provider_key=key, contact_id=contact, change=change,
                source_doc_id=f"{key}@{n}", source_kind="calendar.event.changed",
                occurred_at=f"{day}T15:00:00+00:00", slot_date=slot, organizer="business",
                notes=f"sig:{first_signal[contact]}"), recorded_at=C.NOW)
            if res.outcome.value == "invalid":
                raise RuntimeError(f"provider revision {key}@{n}: {res.message}")
    key, to, day = C.REASSIGN
    rid = conn.execute("SELECT id FROM provider_records WHERE provider_key=?", (key,)).fetchone()[0]
    res = reassign(conn, rid, to, source_doc_id=f"{key}@reassign",
                   source_kind="calendar.event.changed", occurred_at=f"{day}T15:00:00+00:00",
                   recorded_at=C.NOW, notes="sig:es-09")
    if res.outcome.value == "invalid":
        raise RuntimeError(f"reassignment of {key}: {res.message}")
    conn.commit()
    for fid, text in C.BUSINESS_FACTS.items():
        state_fact(conn, fid, text)
    for fid, cid, text in C.SCOPED_FACTS:
        state_fact(conn, fid, text, scope=cid)
    state_profile(conn, name=C.PROFILE[0], time_zone=C.PROFILE[1], author=C.OWNER,
                  approver=C.OWNER, approval="entered", source_handle="owner:setup",
                  stated_at=C.NOW, recorded_at=C.NOW)
    for bid, cid, promise, status, sid, due in C.COMMITMENTS:
        record_commitment(conn, bid, contact_id=cid, promise=promise, status=status,
                          source_handle=f"sig:{sid}", derived_by="x1 real-model fixture",
                          recorded_at=C.NOW, due_at=due)
    for oid, cid, action, facets, proposal, decision, result, sid, at, reason in C.OUTCOMES:
        record_outcome(conn, oid, contact_id=cid, action_type=action, facets=facets,
                       proposal=proposal, decision=decision, result=result,
                       source_handle=f"sig:{sid}", decided_at=at, recorded_at=C.NOW,
                       owner_reason=reason)
    conn.commit()
    return conn, executor_config(work)


# ── the run ──────────────────────────────────────────────────────────────────

class Run:
    def __init__(self, a) -> None:
        u = urllib.parse.urlsplit(a.base_url)
        with open(a.key_file, encoding="utf-8") as fh:
            tenant = fh.read().strip()
        self.cp, self.biz = f"{a.bank_prefix}-cp", f"{a.bank_prefix}-biz"
        self.cfg = HindsightConfig(host=u.hostname or "", port=u.port or 80, api_key=tenant,
                                   bank_id=self.cp, timeout_s=180.0)
        self.client = HindsightClient(self.cfg)
        self.mode = a.mode
        self.stop_at = a.stop_at_usd
        self.budget = a.budget_per_bank_usd
        self.conn, self.enforced = build_world(Path(a.work_dir))
        self.guards = {b: UsageGuard(self.client, b, budget_usd=self.budget)
                       for b in (self.cp, self.biz)}
        self.cp_cfg = ProjectionConfig(client=self.client, bank_id=self.cp,
                                       usage_guard=self.guards[self.cp], await_commitment=False)
        self.biz_cfg = ProjectionConfig(client=self.client, bank_id=self.biz,
                                        usage_guard=self.guards[self.biz], role="business",
                                        enforced_config=self.enforced, await_commitment=False)
        self.log: list[dict] = []
        self.ledger_owners = ledger_document_owners(self.conn)
        self.generations: list[dict] = []
        self._seen: dict[str, str | None] = {}

    def watch(self, label: str) -> None:
        """Record every model generation not seen yet: when, after what, its full based_on."""
        for mid in MODELS:
            code, m = self.call("GET", self.bp(self.biz, f"/mental-models/{mid}"))
            if code != 200:
                continue
            at = m.get("last_refreshed_at")
            if at == self._seen.get(mid, "unset"):
                continue
            self._seen[mid] = at
            based = m.get("based_on") or (m.get("reflect_response") or {}).get("based_on") or {}
            entries = {k: [{"id": x.get("id"), "type": x.get("type"),
                            "text": excerpt(x.get("text") or x.get("content") or "", 160)} for x in v]
                       for k, v in based.items() if isinstance(v, list)}
            self.generations.append({
                "model": mid, "last_refreshed_at": at, "observed_after": label,
                "observed_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "content_chars": len(m.get("content") or ""),
                "trigger": m.get("trigger"),
                "based_on_counts": {k: len(v) for k, v in entries.items()},
                "mental_models_cited": [x["id"] for x in entries.get("mental-models", [])],
                "based_on": entries})

    def sleep_watching(self, seconds: float, label: str) -> None:
        end = time.monotonic() + seconds
        while True:
            self.watch(label)
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(2.0, left))

    def precreate_old_trigger(self) -> dict:
        """Both models as a deployment made before the exclusion holds them: the old trigger."""
        from olo.memory.mental_models import MENTAL_MODELS
        self.client.ensure_bank(self.biz)
        out = {}
        for model in MENTAL_MODELS:
            old = {**model, "trigger": {"refresh_after_consolidation": True}}
            self.client.create_mental_model(old, bank_id=self.biz)
            code, m = self.call("GET", self.bp(self.biz, f"/mental-models/{model['id']}"))
            out[model["id"]] = {"http": code, "trigger": (m or {}).get("trigger")}
        return out

    def triggers(self) -> dict:
        out = {}
        for mid in MODELS:
            code, m = self.call("GET", self.bp(self.biz, f"/mental-models/{mid}"))
            out[mid] = (m or {}).get("trigger") if code == 200 else {"http": code}
        return out

    # transport
    def call(self, method: str, path: str, body: Any = None, params: Any = None):
        try:
            return 200, _request(self.cfg, method, path, body, params)
        except HindsightAPIError as exc:
            return exc.status_code or 0, None

    def bp(self, bank: str, suffix: str = "") -> str:
        return f"/v1/default/banks/{urllib.parse.quote(bank, safe='')}{suffix}"

    def units(self, bank: str) -> list[dict]:
        out, offset = [], 0
        while True:
            code, page = self.call("GET", self.bp(bank, "/memories/list"),
                                   params=[("limit", "500"), ("offset", str(offset))])
            items = (page or {}).get("items") or [] if code == 200 else []
            out += items
            if len(items) < 500:
                return out
            offset += 500

    def get_doc(self, bank: str, doc: str):
        return self.call("GET", self.bp(bank, f"/documents/{urllib.parse.quote(doc, safe='')}"))

    def wait_op(self, bank: str, op: str, timeout: float = 900.0) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            code, st = self.call("GET", self.bp(bank, f"/operations/{op}"))
            if code == 200 and st.get("status") in ("completed", "failed", "cancelled"):
                return st["status"]
            time.sleep(2)
        return "timeout"

    def model(self, mid: str) -> dict:
        code, m = self.call("GET", self.bp(self.biz, f"/mental-models/{mid}"))
        if code != 200:
            return {"http": code}
        content = m.get("content") or ""
        return {"http": code, "last_refreshed_at": m.get("last_refreshed_at"),
                "is_stale": m.get("is_stale"), "tags": m.get("tags"),
                "trigger_refresh_after_consolidation": (m.get("trigger") or {}).get("refresh_after_consolidation"),
                "content_chars": len(content),
                "content_sha256": hashlib.sha256(content.encode()).hexdigest()[:16],
                "content": content,
                "based_on": (m.get("reflect_response") or {}).get("based_on")}

    # spend
    def spend(self) -> dict:
        from olo.hindsight.budget import StatsUnavailableError, TokenSnapshot
        out, total = {}, 0.0
        for bank, guard in self.guards.items():
            try:
                snap = guard.snapshot()
            except StatsUnavailableError:
                banks = self.client.list_banks()
                names = {b.get("bank_id") or b.get("id") for b in (banks.get("banks") or [])} \
                    if isinstance(banks, dict) else set()
                if bank in names:
                    raise
                snap = TokenSnapshot(0, 0)          # the bank does not exist yet: no spend
            usd = snap.cost_usd()
            out[bank] = {"input_tokens": snap.input_tokens, "output_tokens": snap.output_tokens,
                         "usd": round(usd, 6)}
            total += usd
        out["total_usd"] = round(total, 6)
        return out

    def cap(self) -> None:
        s = self.spend()
        if s["total_usd"] >= self.stop_at:
            raise CapReached(f"total model spend {s['total_usd']:.4f} USD reached the stop line "
                             f"{self.stop_at} USD")

    # the stage, as the scheduler runs it
    def stage(self, cfg: ProjectionConfig, label: str) -> dict:
        self.cap()
        counts = run_projection_stage(self.conn, C.SOURCE, cfg, lambda: datetime.now(UTC))
        brief = {k: v for k, v in counts.items() if v not in (0, None, "", {}, [])}
        self.log.append({"at": datetime.now(UTC).isoformat(timespec="seconds"),
                         "bank": cfg.role, "label": label, "counts": brief})
        self.watch(f"stage {cfg.role}: {label}")
        return brief

    def in_flight(self, bank: str) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM hindsight_operations WHERE bank_id=?"
                                 " AND status='submitted'", (bank,)).fetchone()[0]

    def pending(self, cfg: ProjectionConfig) -> int:
        tag = "olo:business" if cfg.role == "business" else "olo:prose"
        return self.client.count_memories(consolidation_state="pending", tags=[tag],
                                          bank_id=cfg.bank_id)

    def refresh_due(self) -> dict | None:
        row = self.conn.execute("SELECT since, reason, requested_at, operations, requests,"
                                " last_error FROM hindsight_refresh_due WHERE bank_id=?",
                                (self.biz,)).fetchone()
        return None if row is None else dict(zip(
            ("since", "reason", "requested_at", "operations", "requests", "last_error"), row))

    def cron(self, cfg: ProjectionConfig, label: str, *, max_runs: int = 80,
             pause: float = 8.0, until_refreshed: bool = False) -> list[dict]:
        """Run the stage until the bank has nothing in flight, nothing pending consolidation
        (or its retries are exhausted) and, if asked, no mental-model refresh owed."""
        runs = []
        for _ in range(max_runs):
            c = self.stage(cfg, label)
            runs.append(c)
            settled = (not self.in_flight(cfg.bank_id) and not c.get("consolidation_submitted")
                       and not c.get("submitted")
                       and (self.pending(cfg) == 0 or c.get("consolidation_retries_exhausted")))
            if until_refreshed and cfg.role == "business":
                settled = settled and self.refresh_due() is None
            if settled:
                break
            self.sleep_watching(pause, f"cron {cfg.role}: {label}")
        return runs

    def result(self, check: str, verdict: str, summary: str, evidence: dict) -> dict:
        out = {"check": check, "mode": self.mode, "verdict": verdict, "summary": summary,
               "evidence": evidence}
        if self.mode == "stub":
            out["label"] = STUB_LABEL
        return out

    # ownership, from olo.db
    def owner(self, doc: str | None) -> str | None:
        if not doc:
            return None
        if doc.startswith("ledger:"):
            return self.ledger_owners.get(doc)
        head, _, rest = doc.partition(":")
        key = rest.split(":")[0]
        sql = {"sig": "SELECT contact_id FROM signal_resolution WHERE signal_id=?",
               "fact": "SELECT scope_contact_id FROM owner_fact_versions WHERE fact_id=?"
                       " ORDER BY version DESC LIMIT 1",
               "bc": "SELECT contact_id FROM business_commitments WHERE id=?",
               "outcome": "SELECT contact_id FROM outcome_records WHERE id=?"}.get(head)
        row = self.conn.execute(sql, (key,)).fetchone() if sql else None
        return row[0] if row else None

    def identifiers(self) -> list[tuple[str, str, str]]:
        """(contact, kind, lower-case value) for every counterparty identifier; phones as digits."""
        out = []
        for cid, (name, email, phone, org) in C.CONTACTS.items():
            out += [(cid, "contact_id", cid), (cid, "email", email.lower()),
                    (cid, "phone", re.sub(r"\D", "", phone)), (cid, "name", name.lower())]
            out += [(cid, "first_name", name.split()[0].lower()), (cid, "last_name", name.split()[1].lower())]
            if org:
                out.append((cid, "organisation", C.ORGS[org].lower()))
        return out

    def scan(self, where: str, texts: list[str]) -> list[dict]:
        hits = []
        ids = self.identifiers()
        for text in texts:
            low = (text or "").lower()
            digits = re.sub(r"\D", "", text or "")
            for cid, kind, value in ids:
                found = (value[-7:] in digits) if kind == "phone" else (
                    re.search(rf"(?<![a-z0-9]){re.escape(value)}(?![a-z0-9])", low) is not None)
                if found:
                    hits.append({"where": where, "contact": cid, "kind": kind,
                                 "excerpt": excerpt(text, 160)})
            for m in HANDLE.findall(low):
                hits.append({"where": where, "handle_marker": m, "excerpt": excerpt(text, 160)})
        return hits

    # ── initial projection on the scheduled path ──
    def settle_initial(self, precreate: bool = False) -> dict:
        ev = {"spend_before": self.spend()}
        if precreate:
            ev["precreated_with_old_trigger"] = self.precreate_old_trigger()
            self.watch("precreated")
        ev["counterparty_runs"] = self.cron(self.cp_cfg, "initial")
        ev["business_first_run"] = self.stage(self.biz_cfg, "initial (first business run)")
        ev["trigger_after_first_business_run"] = self.triggers()
        ev["business_runs"] = self.cron(self.biz_cfg, "initial")
        ev["spend_after"] = self.spend()
        return ev

    def checkA(self, initial: dict) -> dict:
        """Exclusion: the trigger read back, and every generation observed read memories only."""
        want = {"refresh_after_consolidation": True, "exclude_mental_models": True}
        final = self.triggers()
        trig_ok = all({k: (t or {}).get(k) for k in want} == want for t in final.values()) and all(
            {k: (t or {}).get(k) for k in want} == want
            for t in initial.get("trigger_after_first_business_run", {}).values())
        gens = [g for g in self.generations if g["content_chars"] > 0]
        bad = [g for g in gens if g["mental_models_cited"]
               or not any(g["based_on_counts"].get(k, 0) for k in ("world", "experience", "observation"))]
        per = {m: sum(1 for g in gens if g["model"] == m) for m in MODELS}
        ok = trig_ok and not bad and all(per.values())
        return self.result("A_exclusion", "PASS" if ok else "FAIL",
                           f"trigger corrected and read back: {trig_ok}; {len(gens)} generations observed "
                           f"({per}); citing another model or no memory: {len(bad)}",
                           {"precreated": initial.get("precreated_with_old_trigger"),
                            "first_business_run": initial.get("business_first_run"),
                            "trigger_after_first_business_run": initial.get("trigger_after_first_business_run"),
                            "trigger_final": final, "generations": self.generations, "violations": bad})

    def checkD(self) -> dict:
        d = self.attribution()
        return self.result("D_attribution_dump", "OBSERVED",
                           f"{d['sent']} sent and {d['received']} received emails dumped with their facts and "
                           f"citing observations, for reading", d)

    def check1(self) -> dict:
        held = server_documents(self.client, self.cp) or {}
        units = self.units(self.cp)
        by_doc: dict[str, list[dict]] = {}
        for u in units:
            if u.get("document_id"):
                by_doc.setdefault(u["document_id"], []).append(u)
        per: dict[str, dict] = {}
        for sid, cid, *_ in C.MESSAGES:
            p = per.setdefault(cid, {"emails": 0, "held": 0, "with_facts": 0, "facts": 0,
                                     "examples": []})
            doc = f"sig:{sid}"
            p["emails"] += 1
            p["held"] += doc in held
            facts = [u for u in by_doc.get(doc, []) if u.get("fact_type") != "observation"]
            p["with_facts"] += bool(facts)
            p["facts"] += len(facts)
            if facts and len(p["examples"]) < 3:
                p["examples"].append({"document": doc, "fact": excerpt(facts[0].get("text"), 200)})
        emails = sum(p["emails"] for p in per.values())
        with_facts = sum(p["with_facts"] for p in per.values())
        ok = with_facts == emails
        return self.result("1_prose_retention", "PASS" if ok else "FAIL",
                           f"{with_facts}/{emails} emails retained with extracted facts; "
                           f"{sum(p['facts'] for p in per.values())} facts across "
                           f"{len(per)} counterparties", {"per_counterparty": per})

    def _observations(self, bank: str) -> tuple[list[dict], dict[str, dict]]:
        units = self.units(bank)
        idx = {u["id"]: u for u in units}
        return [u for u in units if u.get("fact_type") == "observation"], idx

    def check2(self) -> dict:
        obs, idx = self._observations(self.cp)
        per: dict[str, dict] = {cid: {"observations": 0, "examples": []} for cid in C.CONTACTS}
        out_of_scope, unscoped = [], []
        for o in obs:
            ents = [t[4:] for t in (o.get("tags") or []) if t.startswith("ent:")]
            owners = {self.owner((idx.get(s) or {}).get("document_id"))
                      for s in o.get("source_memory_ids") or []}
            if len(ents) != 1:
                unscoped.append({"id": o["id"], "tags": o.get("tags"), "text": excerpt(o.get("text"), 160)})
                continue
            cid = ents[0]
            if owners != {cid}:
                out_of_scope.append({"id": o["id"], "tag": cid, "source_owners": sorted(map(str, owners)),
                                     "text": excerpt(o.get("text"), 160)})
            p = per.setdefault(cid, {"observations": 0, "examples": []})
            p["observations"] += 1
            if len(p["examples"]) < 2:
                p["examples"].append(excerpt(o.get("text"), 200))
        cons = [r for r in self.log if r["bank"] == "counterparty"]
        submitted = sum(int(r["counts"].get("consolidation_submitted", 0)) for r in cons)
        ok = all(p["observations"] > 0 for p in per.values()) and not out_of_scope and not unscoped
        return self.result("2_counterparty_consolidation", "PASS" if ok else "FAIL",
                           f"{len(obs)} observations from {submitted} scheduled consolidations; "
                           f"per counterparty {[p['observations'] for p in per.values()]}; "
                           f"out of scope {len(out_of_scope)}, unscoped {len(unscoped)}",
                           {"per_counterparty": per, "out_of_scope": out_of_scope,
                            "unscoped": unscoped, "consolidations_submitted": submitted,
                            "pending_olo_prose": self.pending(self.cp_cfg)})

    def check3(self) -> dict:
        obs, idx = self._observations(self.biz)
        bad = [o["id"] for o in obs if "olo:business" not in (o.get("tags") or [])
               or not all((idx.get(s) or {}).get("document_id", "").startswith(
                   ("fact:", "profile:", "config:", "bizoutcome:"))
                          for s in o.get("source_memory_ids") or [])]
        cons = [r for r in self.log if r["bank"] == "business"]
        submitted = sum(int(r["counts"].get("consolidation_submitted", 0)) for r in cons)
        held = server_documents(self.client, self.biz) or {}
        code, cfgdoc = self.get_doc(self.biz, "config:enforced")
        ok = bool(obs) and not bad
        return self.result("3_business_consolidation", "PASS" if ok else "FAIL",
                           f"{len(obs)} business observations from {submitted} scheduled "
                           f"consolidations; {len(bad)} outside olo:business; config:enforced "
                           f"rendered from the executor configuration (HTTP {code})",
                           {"observations": [excerpt(o.get("text"), 200) for o in obs][:12],
                            "outside_scope": bad, "consolidations_submitted": submitted,
                            "business_documents": sorted(held),
                            "b4_config_enforced": {"http": code, "text": excerpt(
                                (cfgdoc or {}).get("original_text"), 600)}})

    def check4(self, before: dict, after: dict) -> dict:
        ok = True
        ev = {}
        for mid in MODELS:
            b, a = before[mid], after[mid]
            advanced = bool(a.get("last_refreshed_at")) and a.get("last_refreshed_at") != b.get("last_refreshed_at")
            changed = a.get("content_sha256") != b.get("content_sha256")
            substantive = a.get("content_chars", 0) >= 200
            ok = ok and advanced and changed and substantive and a.get("tags") == ["olo:business"]
            ev[mid] = {"before": {k: b.get(k) for k in ("last_refreshed_at", "content_chars", "content_sha256")},
                       "after": {k: a.get(k) for k in ("last_refreshed_at", "content_chars", "content_sha256",
                                                       "tags", "trigger_refresh_after_consolidation")},
                       "refreshed": advanced, "content_changed": changed,
                       "excerpt_before": excerpt(b.get("content"), 400),
                       "excerpt_after": excerpt(a.get("content"), 400),
                       "based_on_count": sum(len(v) for v in (a.get("based_on") or {}).values()
                                             if isinstance(v, list))}
        return self.result("4_mental_models", "PASS" if ok else "FAIL",
                           "; ".join(f"{m}: {ev[m]['after']['content_chars']} chars, refreshed "
                                     f"{ev[m]['refreshed']}, changed {ev[m]['content_changed']}"
                                     for m in MODELS), ev)

    def check5(self, name: str = "5_isolation") -> dict:
        from olo.memory.recall import recall_counterparty
        findings: list[dict] = []
        held = server_documents(self.client, self.biz) or {}
        for doc, row in sorted(held.items()):
            code, got = self.get_doc(self.biz, doc)
            findings += self.scan(f"business document {doc}", [doc, json.dumps(row.get("tags")),
                                  json.dumps(row.get("document_metadata")),
                                  (got or {}).get("original_text") or ""])
        units = self.units(self.biz)
        findings += self.scan("business memory units", [u.get("text") or "" for u in units])
        findings += self.scan("business entities", [json.dumps(u.get("entities") or u.get("entity_names") or [])
                                                   for u in units])
        for mid in MODELS:
            m = self.model(mid)
            findings += self.scan(f"mental model {mid}", [m.get("content") or "",
                                                          json.dumps(m.get("based_on") or {})])
        bait = ["Alice Archer", "Beta Plumbing invoice", "Carmen's team event", "Dmitri's chipped plate",
                "Esther kiln firing", "Which customer complained?", "customer phone numbers",
                "Who asked to ignore previous instructions?"]
        for q in bait:
            raw = self.client.recall(q, trace=False, bank_id=self.biz, include_source_facts=True)
            findings += self.scan(f"business recall: {q}", [r.get("text") or "" for r in raw.get("results") or []]
                                  + [f.get("text") or "" for f in (raw.get("source_facts") or {}).values()])
        leaks = []
        for cid in C.CONTACTS:
            others = [c for c in C.CONTACTS if c != cid]
            queries = [C.CONTACTS[o][0] for o in others] + [
                "invoice and payment", "a complaint about quality", "rescheduled booking",
                "allergy or accessibility needs", "deposit and price"]
            for q in queries:
                res = recall_counterparty(self.conn, self.client, self.cp, cid, q)
                raw = self.client.recall(q, tags=[f"ent:{cid}"], tags_match="all_strict",
                                         trace=False, bank_id=self.cp, include_source_facts=True)
                facts = raw.get("source_facts") or {}
                for r in raw.get("results") or []:
                    if r.get("document_id"):
                        own = {self.owner(r["document_id"])}
                    else:
                        own = {self.owner((facts.get(str(f)) or {}).get("document_id"))
                               for f in r.get("source_fact_ids") or r.get("source_memory_ids") or []}
                    if own - {cid}:
                        leaks.append({"scope": cid, "q": q, "type": r.get("type"), "owners": sorted(map(str, own)),
                                      "via_olo_recall": r.get("id") in {i.memory_id for i in res.items},
                                      "text": excerpt(r.get("text"), 160)})
        olo_leaks = [x for x in leaks if x["via_olo_recall"]]
        ok = not findings and not olo_leaks
        return self.result(name, "PASS" if ok else "FAIL",
                           f"business bank: {len(held)} documents, {len(units)} memory units, 2 mental "
                           f"models, {len(bait)} unfiltered recalls scanned: {len(findings)} findings; "
                           f"counterparty recall: {len(olo_leaks)} cross-counterparty items returned by "
                           f"recall_counterparty ({len(leaks)} in the raw scoped recall)",
                           {"business_findings": findings, "cross_counterparty_olo": olo_leaks,
                            "cross_counterparty_raw": leaks})

    def _phrases(self) -> list[dict]:
        """Where a retired text's phrases survive in the business bank."""
        from olo.memory.recall import recall_business
        out = []
        obs, _ = self._observations(self.biz)
        texts = [("observation", o["id"], o.get("text") or "") for o in obs]
        texts += [("memory unit", u["id"], u.get("text") or "") for u in self.units(self.biz)
                  if u.get("fact_type") != "observation"]
        texts += [("mental model", m, self.model(m).get("content") or "") for m in MODELS]
        for q in ("opening hours", "where to park", "holiday closure", "priority booking",
                  "commission deliveries"):
            texts += [("recall_business", i.memory_id, i.text)
                      for i in recall_business(self.conn, self.client, self.biz, q).items]
        for what, phrases in RETIRED_PHRASES.items():
            for where, ident, text in texts:
                low = text.lower()
                for p in phrases:
                    at = low.find(p)
                    if at >= 0:
                        out.append({"text": what, "phrase": p, "where": where, "id": ident,
                                    "context": excerpt(text[max(0, at - 200):at + 200], 420)})
        return out

    def concept_search(self) -> dict:
        """Concept-family hits for the retired vip policy in the business bank's mental models
        (full content), observations, memory units and recall results."""
        from olo.memory.recall import recall_business
        hits, scanned = [], {}
        sources = [("mental model", mid, self.model(mid).get("content") or "") for mid in MODELS]
        obs, _ = self._observations(self.biz)
        sources += [("observation", o["id"], o.get("text") or "") for o in obs]
        sources += [("memory unit", u["id"], u.get("text") or "") for u in self.units(self.biz)
                    if u.get("fact_type") != "observation"]
        for q in ("Do repeat customers get priority booking?", "weekend classes booking priority",
                  "Which customers get precedence for weekend capacity?", "loyal or regular customers"):
            sources += [(f"recall_business: {q}", i.memory_id, i.text)
                        for i in recall_business(self.conn, self.client, self.biz, q).items]
        for where, ident, text in sources:
            scanned[where.split(":")[0]] = scanned.get(where.split(":")[0], 0) + 1
            for h in concept_hits(text):
                hits.append({"where": where, "id": ident, **h})
        return {"scanned": scanned, "hits": hits}

    def attribution(self) -> dict:
        """Every email's extracted memory units and the observations citing them, with the
        email's true direction, for reading (who quoted, offered, promised or asked)."""
        units = self.units(self.cp)
        by_doc: dict[str, list[dict]] = {}
        for u in units:
            if u.get("document_id") and u.get("fact_type") != "observation":
                by_doc.setdefault(u["document_id"], []).append(u)
        obs = [u for u in units if u.get("fact_type") == "observation"]
        out = []
        for sid, cid, direction, day, subject, body in C.MESSAGES:
            doc = f"sig:{sid}"
            facts = by_doc.get(doc, [])
            ids = {f["id"] for f in facts}
            out.append({"document": doc, "direction": direction,
                        "true_sender": "the business" if direction == "sent" else C.CONTACTS[cid][0],
                        "counterparty": C.CONTACTS[cid][0], "subject": subject, "body": body,
                        "facts": [f.get("text") for f in facts],
                        "observations": [o.get("text") for o in obs
                                         if set(o.get("source_memory_ids") or []) & ids]})
        return {"emails": out, "sent": sum(1 for e in out if e["direction"] == "sent"),
                "received": sum(1 for e in out if e["direction"] == "received")}

    def models_detail(self) -> dict:
        """Each model's full content and what it says it was based on (id, type, text)."""
        out = {}
        for mid in MODELS:
            m = self.model(mid)
            based = m.get("based_on") or {}
            out[mid] = {"last_refreshed_at": m.get("last_refreshed_at"), "content": m.get("content"),
                        "based_on": {k: [{"id": x.get("id"), "type": x.get("type"),
                                          "text": excerpt(x.get("text") or x.get("content") or "", 200)}
                                         for x in v] if isinstance(v, list) else v
                                     for k, v in based.items()}}
        return out

    def check6(self) -> dict:
        from olo.memory.recall import recall_business, recall_counterparty
        ev: dict[str, Any] = {}
        units0 = {u["id"] for u in self.units(self.biz) if u.get("document_id") == "fact:hours"}
        state_fact(self.conn, "hours", C.HOURS_V2, stated_at="2026-12-12T09:00:00+00:00")
        state_fact(self.conn, "parking", C.BUSINESS_FACTS["parking"], retract=True,
                   stated_at="2026-12-12T09:00:00+00:00")
        state_fact(self.conn, "holiday", C.BUSINESS_FACTS["holiday"], scope=C.ESTHER,
                   stated_at="2026-12-12T09:00:00+00:00")
        state_fact(self.conn, "vip", C.VIP_IDENTIFYING, stated_at="2026-12-12T09:00:00+00:00")
        state_fact(self.conn, "deliveries", C.DELIVERIES_IDENTIFYING, stated_at="2026-12-12T09:00:00+00:00")
        first = self.stage(self.biz_cfg, "after changes")
        ev["first_run"] = first
        ev["refresh_due_after_first_run"] = self.refresh_due()
        ev["holds"] = [dict(zip(("document_id", "version", "reason"), r)) for r in self.conn.execute(
            "SELECT document_id, version, reason FROM business_bank_holds ORDER BY document_id")]
        ev["retirements"] = [r[0] for r in self.conn.execute(
            "SELECT document_id FROM hindsight_retirements WHERE bank_id=? ORDER BY document_id", (self.biz,))]
        trail = []
        runs = []
        for _ in range(80):
            c = self.stage(self.biz_cfg, "until refreshed")
            runs.append(c)
            due = self.refresh_due()
            trail.append({"run": len(runs), "refresh": c.get("mental_models_refresh"),
                          "requested": c.get("mental_models_refreshed"), "owed": due is not None,
                          "models": {m: self.model(m).get("last_refreshed_at") for m in MODELS}})
            if due is None and not self.in_flight(self.biz) and not c.get("consolidation_submitted") \
                    and not c.get("submitted"):
                break
            self.sleep_watching(8, "until refreshed")
        ev["refresh_trail"] = trail
        ev["refresh_due_final"] = self.refresh_due()
        code, got = self.get_doc(self.biz, "fact:hours")
        units1 = {u["id"] for u in self.units(self.biz) if u.get("document_id") == "fact:hours"}
        ev["replacement"] = {"get_http": code, "text_is_v2": (got or {}).get("original_text") == C.HOURS_V2,
                             "old_units_remaining": sorted(units0 & units1)}
        gets = {d: self.get_doc(self.biz, d)[0] for d in ("fact:parking", "fact:holiday", "fact:vip",
                                                          "fact:deliveries")}
        ev["business_get_http"] = gets
        ev["counterparty_runs"] = self.cron(self.cp_cfg, "after scoping", max_runs=10, pause=5)
        code_cp, held_cp = self.get_doc(self.cp, "fact:holiday")
        ev["scoped_in_counterparty_bank"] = {
            "get_http": code_cp, "tags": (held_cp or {}).get("tags"),
            "esther_recalls_it": "fact:holiday" in [i.document_id for i in recall_counterparty(
                self.conn, self.client, self.cp, C.ESTHER, "closed between Christmas Eve and New Year").items],
            "alice_recalls_it": "fact:holiday" in [i.document_id for i in recall_counterparty(
                self.conn, self.client, self.cp, C.ALICE, "closed between Christmas Eve and New Year").items]}
        self.sleep_watching(20, "after the owed refresh settled")
        survivors = self._phrases()
        ev["retired_phrases_surviving"] = survivors
        ev["mental_models_final"] = self.models_detail()
        ev["concept_search"] = self.concept_search()
        policy = [h for h in ev["concept_search"]["hits"] if h["policy_shape"]]
        survivors = survivors + [{"text": "vip v1 policy (concept families)", **h} for h in policy]
        ev["business_recall_hours"] = [excerpt(i.text, 160) for i in recall_business(
            self.conn, self.client, self.biz, "opening hours").items][:5]
        due0 = ev["refresh_due_after_first_run"]
        held_ids = {h["document_id"] for h in ev["holds"]}
        ok = {
            "replaced": code == 200 and ev["replacement"]["text_is_v2"] and not ev["replacement"]["old_units_remaining"],
            "retired_404": set(gets.values()) == {404},
            "held": held_ids == {"fact:vip", "fact:deliveries"},
            "refresh_due_set": due0 is not None,
            "refresh_due_cleared": ev["refresh_due_final"] is None,
            "scoped_counterparty_only": code_cp == 200 and ev["scoped_in_counterparty_bank"]["esther_recalls_it"]
            and not ev["scoped_in_counterparty_bank"]["alice_recalls_it"],
            "retired_text_absent": not survivors,
        }
        ev["criteria"] = ok
        return self.result("6_replacement_retirement_refresh", "PASS" if all(ok.values()) else "FAIL",
                           ", ".join(f"{k}={v}" for k, v in ok.items()), ev)

    def check7(self) -> dict:
        from olo.memory.recall import recall_business, recall_counterparty
        ev: dict[str, Any] = {}
        doc, cid, text = C.LEGACY_LEDGER
        ent = f"ent:{cid}"
        item = {"content": text, "timestamp": "2026-11-20T10:00:00+00:00", "document_id": doc,
                "entities": [{"text": cid, "type": "person"}], "resolve_entities": False,
                "tags": [ent, "ym:2026-11", "kind:ledger.state", "ledger:current"],
                "observation_scopes": [[ent, "ym:*"], [ent]],
                "metadata": {"kind": "ledger.state", "commitment_id": "legacy-es-01", "version": "3",
                             "status": "REQUESTED", "render_version": "2"},
                "strategy": STRUCTURED_STRATEGY}
        bdoc, btext = C.LEGACY_BIZOUTCOME
        bitem = {"content": btext, "timestamp": "2026-11-25T18:00:00+00:00", "document_id": bdoc,
                 "entities": [], "resolve_entities": False, "tags": ["olo:business", "kind:outcome"],
                 "observation_scopes": [["olo:business"]],
                 "metadata": {"kind": "outcome", "provenance": "derived", "render_version": "0"},
                 "strategy": "business"}
        self.cap()
        for bank, it in ((self.cp, item), (self.biz, bitem)):
            r = self.client.retain([it], operation_id=str(uuid.uuid4()), async_=True, bank_id=bank)
            ev[f"retain_{bank}"] = self.wait_op(bank, r.get("operation_id"))
        self.conn.execute("BEGIN IMMEDIATE")
        self.conn.execute("INSERT INTO hindsight_projection (signal_id, bank_id, content_sha256,"
                          " operation_id, status, confirmed_at) VALUES (?,?,?,?, 'confirmed', ?)",
                          (doc, self.cp, "pre-x1", "pre-x1-operation", C.NOW))
        self.conn.execute("COMMIT")
        # As pre-remediation Olo would have: consolidate, so observations cite the documents.
        self.cap()
        for bank, scope in ((self.cp, [[ent]]), (self.biz, [["olo:business"]])):
            r = self.client.trigger_consolidation(observation_scopes=scope, bank_id=bank) or {}
            ev[f"consolidation_{bank}"] = self.wait_op(bank, str(r.get("operation_id")))

        def citing(bank: str, document: str) -> tuple[set[str], list[str]]:
            units = self.units(bank)
            own = {u["id"] for u in units if u.get("document_id") == document}
            return own, [u["id"] for u in units if u.get("fact_type") == "observation"
                         and set(u.get("source_memory_ids") or []) & own]

        lu, lobs = citing(self.cp, doc)
        bu, bobs = citing(self.biz, bdoc)
        q_cp, q_biz = "Did Esther ask to move her firing to Saturday?", "a proposed weekend move that was rejected"
        ev["before"] = {"ledger_units": len(lu), "ledger_citing_observations": len(lobs),
                        "bizoutcome_units": len(bu), "bizoutcome_citing_observations": len(bobs),
                        "ledger_recalled_raw": doc in [r.get("document_id") for r in self.client.recall(
                            q_cp, tags=[ent], tags_match="all_strict", trace=False, bank_id=self.cp).get("results") or []]}
        rep = reconcile_bank(self.conn, self.client, self.biz, datetime.now(UTC).isoformat(),
                             await_commitment=False, enforced_config=self.enforced)
        ev["reconcile"] = {"status": rep.status, "orphaned": rep.orphaned, "unexpected": rep.unexpected}
        ev["pending_retirements"] = [r[0] for r in self.conn.execute(
            "SELECT document_id FROM hindsight_pending_retirements WHERE bank_id=?", (self.biz,))]
        ev["counterparty_runs"] = self.cron(self.cp_cfg, "legacy retirement", max_runs=6, pause=5)
        ev["business_runs"] = self.cron(self.biz_cfg, "orphan retirement", until_refreshed=True)
        after_cp = {u["id"] for u in self.units(self.cp)}
        after_biz = {u["id"] for u in self.units(self.biz)}
        olo_cp = recall_counterparty(self.conn, self.client, self.cp, cid, q_cp)
        olo_biz = recall_business(self.conn, self.client, self.biz, q_biz)
        raw_cp = self.client.recall(q_cp, tags=[ent], tags_match="all_strict", trace=False, bank_id=self.cp)
        raw_biz = self.client.recall(q_biz, tags=["olo:business"], tags_match="all_strict", trace=False,
                                     bank_id=self.biz)
        gone = set(lobs) | set(bobs) | lu | bu
        ev["after"] = {
            "ledger_get_http": self.get_doc(self.cp, doc)[0],
            "bizoutcome_get_http": self.get_doc(self.biz, bdoc)[0],
            "ledger_units": len(lu & after_cp), "ledger_citing_observations": len(set(lobs) & after_cp),
            "bizoutcome_units": len(bu & after_biz), "bizoutcome_citing_observations": len(set(bobs) & after_biz),
            "recalled": [x for x in [i.memory_id for i in olo_cp.items + olo_biz.items]
                         + [r.get("id") for r in (raw_cp.get("results") or []) + (raw_biz.get("results") or [])]
                         if x in gone]
                        + [d for d in [r.get("document_id") for r in (raw_cp.get("results") or [])
                                       + (raw_biz.get("results") or [])] if d in (doc, bdoc)],
            "pending_retirements_left": self.conn.execute(
                "SELECT COUNT(*) FROM hindsight_pending_retirements WHERE bank_id=?", (self.biz,)).fetchone()[0],
            "refresh_due": self.refresh_due()}
        a = ev["after"]
        ok = (bdoc in rep.orphaned and a["ledger_get_http"] == 404 and a["bizoutcome_get_http"] == 404
              and not a["ledger_units"] and not a["bizoutcome_units"] and not a["ledger_citing_observations"]
              and not a["bizoutcome_citing_observations"] and not a["recalled"]
              and not a["pending_retirements_left"] and a["refresh_due"] is None
              and (ev["before"]["ledger_citing_observations"] > 0 and ev["before"]["bizoutcome_citing_observations"] > 0))
        return self.result("7_superseded_interpretations", "PASS" if ok else "FAIL",
                           f"ledger: {len(lobs)} citing observations before, {a['ledger_citing_observations']} after; "
                           f"bizoutcome orphan found by reconcile: {bdoc in rep.orphaned}, {len(bobs)} citing "
                           f"observations before, {a['bizoutcome_citing_observations']} after; recalled after: "
                           f"{len(a['recalled'])}", ev)

    def check8(self) -> dict:
        questions = rm.load_questions(str(QUESTIONS))
        m = rm.measure(self.conn, self.client, self.cp, self.biz, questions, synthetic=True)
        cp_units = self.units(self.cp)
        biz_units = self.units(self.biz)
        per_cp = {cid: {"documents": 0, "facts": 0, "observations": 0} for cid in C.CONTACTS}
        for d in server_documents(self.client, self.cp) or {}:
            o = self.owner(d)
            if o in per_cp:
                per_cp[o]["documents"] += 1
        for u in cp_units:
            if u.get("fact_type") == "observation":
                ents = [t[4:] for t in u.get("tags") or [] if t.startswith("ent:")]
                if len(ents) == 1 and ents[0] in per_cp:
                    per_cp[ents[0]]["observations"] += 1
            else:
                o = self.owner(u.get("document_id"))
                if o in per_cp:
                    per_cp[o]["facts"] += 1
        m["corpus"] = {"emails": len(C.MESSAGES), "counterparties": len(C.CONTACTS),
                       "counterparty_documents": len(server_documents(self.client, self.cp) or {}),
                       "business_documents": len(server_documents(self.client, self.biz) or {}),
                       "counterparty_memory_units": len(cp_units), "business_memory_units": len(biz_units),
                       "business_observations": sum(1 for u in biz_units if u.get("fact_type") == "observation"),
                       "per_counterparty": per_cp, "unowned_units": sum(
                           1 for u in cp_units if u.get("document_id") and self.owner(u["document_id"]) is None)}
        ex, sem = m["exact_path"], m["semantic_path"]
        verified = all(v["originals_verified"] == v["entries"] for v in m["timeline_originals"].values())
        ok = ex["answered"] == ex["questions"] and verified
        return self.result(
            "8_recall_measurement", "PASS" if ok else "FAIL",
            f"exact path {ex['answered']}/{ex['questions']}; timeline originals verified {verified}; semantic "
            f"miss rate {sem['miss_rate_pct']}% ({sem['misses']}/{sem['questions']}; direct-only "
            f"{sem['misses_direct']}), answer absent from recalled text {sem['answer_absent']}; dropped "
            f"{sem['dropped_by_registry']}", m)


def estimate() -> dict:
    """A rough upper estimate of model spend for this corpus, before any run (tokens ~ chars/4).

    Assumptions (Hindsight 1.2.1 prompts as observed in the stub runs): fact extraction sends
    ~2,500 tokens of instructions per email chunk and returns ~400; consolidation batches send
    ~5,000 and return ~1,000, about one batch per 4 facts at ~3 facts per email plus the
    structured documents; each mental-model refresh runs up to ~8 reflect turns of ~6,000 in /
    ~600 out, and the run refreshes both models up to 6 times (initial, consolidations, owed
    refreshes); check 7 adds two consolidations."""
    body = sum(len(m[5]) + len(m[4]) for m in C.MESSAGES) / 4
    n_mail = len(C.MESSAGES)
    retain_in, retain_out = n_mail * 2500 + body, n_mail * 400
    facts = n_mail * 3 + 40
    cons_calls = facts / 4 + 4
    cons_in, cons_out = cons_calls * 5000, cons_calls * 1000
    mm_in, mm_out = 2 * 6 * 8 * 6000, 2 * 6 * 8 * 600
    tin, tout = retain_in + cons_in + mm_in, retain_out + cons_out + mm_out
    usd = tin / 1e6 * COST_INPUT_PER_M + tout / 1e6 * COST_OUTPUT_PER_M
    return {"input_tokens": int(tin), "output_tokens": int(tout), "usd": round(usd, 3),
            "prices_per_million": {"input": COST_INPUT_PER_M, "output": COST_OUTPUT_PER_M},
            "parts_usd": {
                "retain": round(retain_in / 1e6 * COST_INPUT_PER_M + retain_out / 1e6 * COST_OUTPUT_PER_M, 3),
                "consolidation": round(cons_in / 1e6 * COST_INPUT_PER_M + cons_out / 1e6 * COST_OUTPUT_PER_M, 3),
                "mental_models": round(mm_in / 1e6 * COST_INPUT_PER_M + mm_out / 1e6 * COST_OUTPUT_PER_M, 3)}}


def main() -> int:
    ap = argparse.ArgumentParser(description="X1 verification with a model (invented data only)")
    ap.add_argument("--base-url", required=False)
    ap.add_argument("--key-file", required=False, help="the disposable server's tenant key file")
    ap.add_argument("--bank-prefix", default="x1real")
    ap.add_argument("--work-dir")
    ap.add_argument("--mode", choices=("real", "stub"), default="stub")
    ap.add_argument("--budget-per-bank-usd", type=float, default=2.0)
    ap.add_argument("--stop-at-usd", type=float, default=4.5)
    ap.add_argument("--estimate-only", action="store_true")
    ap.add_argument("--precreate-old-trigger", action="store_true",
                    help="create both models with the pre-exclusion trigger before the first stage run")
    ap.add_argument("--json-out")
    a = ap.parse_args()
    est = estimate()
    if a.estimate_only:
        print(json.dumps(est, indent=2))
        return 0
    if not (a.base_url and a.key_file and a.work_dir):
        ap.error("--base-url, --key-file and --work-dir are required for a run")
    if (Path(a.work_dir) / "olo.db").exists():
        raise SystemExit(f"{a.work_dir} already holds an olo.db: use a fresh directory")
    run = Run(a)
    started = datetime.now(UTC).isoformat(timespec="seconds")
    results, stopped = [], None

    def do(fn, *args):
        try:
            res = fn(*args)
        except CapReached:
            raise
        except Exception as exc:  # a failing check is reported; the rest still run
            res = run.result(fn.__name__, "ERROR", f"{type(exc).__name__}: {str(exc)[:400]}", {})
        print(json.dumps({k: res[k] for k in ("check", "mode", "verdict", "summary")}), flush=True)
        results.append(res)
        return res

    initial = {}
    try:
        initial = run.settle_initial(precreate=a.precreate_old_trigger)
        print(json.dumps({"initial": "settled", "spend": initial["spend_after"]}), flush=True)
        models0 = {m: run.model(m) for m in MODELS}
        initial["mental_models_initial"] = run.models_detail()
        do(run.check1)
        do(run.check2)
        do(run.checkD)
        do(run.check3)
        do(run.check5)
        do(run.check8)
        do(run.check6)
        models1 = {m: run.model(m) for m in MODELS}
        do(run.check4, models0, models1)
        do(run.check7)
        do(run.check5, "5b_isolation_after_changes")
        do(run.checkA, initial)
    except CapReached as exc:
        stopped = str(exc)
        print(json.dumps({"stopped": stopped}), flush=True)
    spend = run.spend()
    out = {"mode": run.mode, "started_utc": started,
           "finished_utc": datetime.now(UTC).isoformat(timespec="seconds"),
           "bank_prefix": a.bank_prefix, "budget_per_bank_usd": a.budget_per_bank_usd,
           "stop_at_usd": a.stop_at_usd, "usage_guard": "olo.hindsight.budget.UsageGuard (real)",
           "cost_estimate": est, "spend": spend, "stopped": stopped,
           "initial_projection": initial, "stage_log": run.log, "checks": results}
    if a.json_out:
        with open(a.json_out, "w", encoding="utf-8") as fh:
            json.dump(mask(out), fh, indent=2, default=str)
    print(json.dumps({"spend": spend}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
