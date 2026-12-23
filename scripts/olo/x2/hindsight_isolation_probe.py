#!/usr/bin/env python3
"""X2 Stage 1 — participants isolation (decision A) against a real, disposable Hindsight 1.2.1.

One invented business (one olo.db; a Gmail source and a Calendar source; one counterparty bank
and one business bank).  Every write goes through Olo's own code: the real Gmail message builder
and ``run_source`` runner (identity settlement, participants, commitment stage, projection),
the real Calendar adapter against the loopback fake Google API, the real
``run_projection_stage`` (as the scheduler runs it, repeatedly) through the real
``HindsightClient`` and the real ``UsageGuard``, and the real recall path
(``olo.memory.recall``).  Every result is read back from the server: documents, memory units
(facts and observations), scoped recall and mental models.

The model behind the server is either the loopback stub (``--mode stub``: mechanism only, not
real-model behaviour) or the deployed model (``--mode real``).  This script never sees a model
key; it stops starting model work once the two banks' spend, read from the server's trace,
reaches ``--stop-at-usd``.

Evidence is sanitized: synthetic email addresses are masked before writing.

Extended for the X2 replacement remediation (§5 Replacement; Fable's replacement decision):
probe 4 requires every fact of the earlier rendering gone and no observation citing one, and
reports what a contact rename costs; 4b observations citing several documents; 4c an unlinked
document linked under the same id; 5b a replacement interrupted after its deletion on the
leased, business-total path; 7b a corrected business fact with both mental models; 8 the
one-time upgrade, on a bank a pre-contract build projected (``--phase legacy`` run with that
build first, then ``--legacy-work``).  The run that found the defect is preserved as committed
in a37ccaf7c8 (docs/olo/x2/HINDSIGHT_ISOLATION_REAL.md).

Extended for X2 commitment writing (Fable's C8, C19.3): probe 9 takes one commitment through a
late change — unsettled while a replay is owed, then settled in a new form — and a retraction.

Extended for Fable's C20: probe 10 promises Gina something in a real message, decided and written
through discovery and the writer (typed doubles; no model), and projects it; then the message's
metadata arrives and says it was received.  Recall must give neither the commitment nor what was
learned from then until the last replay settles, while the server still returns both.

Extended for Fable's A11, A12: probe 11 stores the metadata of a later message to Gina whose content
does not come.  Recall must still give the settled commitment, now beside a marker at the
message's position, and give no one else a marker; the content's arrival, once decided and
written, ends it.

Extended for Fable's A44.2: the calendar here is a source the owner never activated, so from probe
10's activation of the mailbox its events are a gap in the record of the people on them.  Probe 11
requires that marker for Gina and Alice, who are each on one, unchanged throughout, and none for
Bob, who is on none.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from olo.adapters.gmail_full import build_email_content_signal
from olo.commitments import CommitmentStageConfig
from olo.hindsight.budget import StatsUnavailableError, TokenSnapshot, UsageGuard
from olo.hindsight.client import HindsightAPIError, HindsightClient, HindsightConfig, _request
from olo.hindsight_reconcile import server_documents
from olo.memory.recall import recall_business, recall_counterparty
from olo.memory.timeline import read_scoped, timeline
from olo.projection import (
    PROSE_SCOPE_TAG,
    ProjectionConfig,
    ProjectionLimits,
    desired_all,
    run_projection_stage,
)
from olo.runner import run_source
from olo.store import connect
from tests.olo.fake_google import FakeGoogleServer
from tests.olo.test_calendar_commitments import Calendar, event
from tests.olo.test_s5_pipeline import OWNER, Pipeline, _b64
from tests.olo.test_x2_participants import crm

GMAIL = "gmail_biz"
MODELS = ("olo-business-operations", "olo-owner-responses")
STUB_LABEL = "mechanism verified with a loopback stub model; not real-model behaviour"
EMAIL_RX = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")

# ── The invented people ───────────────────────────────────────────────────────
# key: (email, display name, CRM contact id or None (observed), first, last)
ALICE_ID, BOB_ID, GINA_ID = ("cid_a1ce0000000000000001", "cid_b0b00000000000000002",
                             "cid_91aa0000000000000003")
PEOPLE: dict[str, dict] = {
    "alice": {"email": "alice@x.com", "name": "Alice Able", "old_name": "Alyce Abel"},
    "bob": {"email": "bob@y.com", "name": "Bob Baker"},
    "carol": {"email": "carol@z.com", "name": "Carol Cole"},
    "dave": {"email": "dave@w.com", "name": "Dave Dunn"},
    "erin": {"email": "erin@v.com", "name": "Erin Eastwood"},
    "frank": {"email": "frank@u.com", "name": "Frank Fisher"},
    "gina": {"email": "gina@t.example", "name": "Gina Grant"},
    "hank": {"email": "hank@s.example", "name": "Hank Hollis"},
    "ivy": {"email": "ivy@r.com", "name": "Ivy Irwin"},
}
NAME_OF = {p["email"]: p["name"] for p in PEOPLE.values()}
NAME_OF["alice@x.com"] = "Alyce Abel"          # the CRM's misspelling, corrected in phase 5

# Distinct markers per message (codes a model keeps verbatim, and one phrase each).
MARKERS = {
    "pa": ("KX-AMBER-317", "heron blue"),
    "pb": ("QT-COBALT-842", "walnut shelving"),
    "pc": ("RF-SAFFRON-265", "buzzer 14C"),
    "pd": ("PB-JADE-590", "parking bay"),
    "s1": ("DK-ONYX-128", "ORD-5512"),
    "g1": ("GZ-TEAL-404", "gazebo"),
    "e1": ("SW-PLUM-77",),
    "i0": ("IV-COPPER-55",),
    "u1": ("UL-RUBY-213",),
}
#: Who may legitimately hold each message's markers (its participants).
MARKER_OWNERS = {"pa": {"alice"}, "pb": {"bob"}, "pc": {"carol"}, "pd": {"dave"},
                 "s1": {"alice", "bob", "carol", "dave"}, "g1": {"erin", "frank"},
                 "e1": {"alice", "dave"}, "i0": {"ivy"}, "u1": {"ivy"}}
SCOPED_FACT_MARK = "morning deliveries"          # Alice's scoped owner fact (retracted later)


def _fmt(*emails: str) -> str:
    return ", ".join(f"{NAME_OF[e]} <{e}>" if e in NAME_OF else e for e in emails)


def raw_mail(msg_id: str, *, sent: bool, day: int, body: str, frm: str = OWNER, to=(OWNER,),
             cc=(), bcc=(), subject: str = "Order") -> dict:
    """One message as the Gmail API gives it."""
    headers = [("From", _fmt(frm)), ("To", _fmt(*to)), ("Subject", subject),
               ("Message-ID", f"<{msg_id}@m>")]
    headers += [("Cc", _fmt(*cc))] if cc else []
    headers += [("Bcc", _fmt(*bcc))] if bcc else []
    return {
        "id": msg_id, "threadId": f"t-{msg_id}", "historyId": "1",
        "labelIds": ["SENT"] if sent else ["INBOX"],
        "internalDate": str(int(datetime(2024, 3, day, 9, tzinfo=UTC).timestamp() * 1000)),
        "sizeEstimate": 100,
        "payload": {
            "mimeType": "multipart/alternative", "filename": "", "body": {"size": 0},
            "headers": [{"name": n, "value": v} for n, v in headers],
            "parts": [{"partId": "0", "mimeType": "text/plain", "filename": "",
                       "body": {"size": len(body), "data": _b64(body)}}],
        },
    }


def mail(msg_id: str, **kw):
    """An email.content signal built by the real Gmail adapter from a Gmail API message."""
    return build_email_content_signal(GMAIL, raw_mail(msg_id, **kw), "1")


P = {k: v["email"] for k, v in PEOPLE.items()}
G1 = mail("g1", sent=False, day=2, frm=P["erin"], to=(OWNER,), cc=(P["frank"],),
          subject="Gazebo estimate",
          body="Following up on the gazebo estimate GZ-TEAL-404: could the build start in "
               "April, and can the cedar posts be stained dark brown?")
MAILS = (
    mail("pa", sent=True, day=4, to=(P["alice"],), subject="Kiln booking",
         body="Your kiln booking KX-AMBER-317 is held for the 12th. The glaze you chose is "
              "heron blue, and the firing takes two days."),
    mail("pb", sent=True, day=5, to=(P["bob"],), subject="Quote",
         body="Your quote QT-COBALT-842 for the walnut shelving is 900 dollars, valid for "
              "thirty days."),
    mail("pc", sent=False, day=6, frm=P["carol"], subject="Invoice",
         body="Please reissue my invoice under reference RF-SAFFRON-265. For deliveries, the "
              "door code is buzzer 14C."),
    mail("pd", sent=False, day=7, frm=P["dave"], subject="Parking",
         body="Please reserve parking bay PB-JADE-590 for my van on Friday morning."),
    mail("s1", sent=True, day=8, to=(P["alice"],), cc=(P["bob"],), bcc=(P["carol"], P["dave"]),
         subject="Delivery",
         body="Delivery of order ORD-5512 is confirmed for 10 April at the loading dock. "
              "Please bring dock pass DK-ONYX-128."),
)


IVY0 = mail("i0", sent=False, day=10, frm=P["ivy"], subject="Class",
            body="Hello, I would like to book a pottery class; my booking code is IV-COPPER-55.")
U1 = mail("u1", sent=True, day=11, to=(P["ivy"],), subject="Class confirmed",
          body="Your pottery class is confirmed under reference UL-RUBY-213 for next Tuesday.")


def executor_config(work: Path) -> Path:
    cred = work / "calendar-credential.json"
    cred.write_text("{}", encoding="utf-8")
    cfg = {"business_id": "x2probe", "allowed_uids": [1000], "operator_uids": [1001],
           "socket": str(work / "b.sock"), "operator_socket": str(work / "o.sock"),
           "ledger": str(work / "biz.db"), "store": str(work / "exec.db"),
           "approval_ttl_seconds": 600,
           "calendar": {"account": OWNER, "credential": str(cred)},
           "test_only_calendar_api": "http://127.0.0.1:9",
           "scheduling": {"time_zone": "America/New_York",
                          "hours": {d: [["10:00", "18:00"]] for d in ("tue", "wed", "thu", "fri", "sat")},
                          "min_notice_minutes": 1440, "buffer_before_minutes": 15,
                          "buffer_after_minutes": 15, "slot_step_minutes": 30}}
    path = work / "executor.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return path


def mask(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: mask(v) for k, v in node.items()}
    if isinstance(node, list):
        return [mask(v) for v in node]
    if isinstance(node, str):
        return EMAIL_RX.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", node)
    return node


def excerpt(text: str, n: int = 220) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n] + "…"


class CapReached(RuntimeError):
    pass


class Probe:
    def __init__(self, a) -> None:
        u = urllib.parse.urlsplit(a.base_url)
        with open(a.key_file, encoding="utf-8-sig") as fh:
            tenant = fh.read().strip()
        self.mode, self.stop_at = a.mode, a.stop_at_usd
        self.cp, self.biz = f"{a.bank_prefix}-cp", f"{a.bank_prefix}-biz"
        self.cfg = HindsightConfig(host=u.hostname or "", port=u.port or 80, api_key=tenant,
                                   bank_id=self.cp, timeout_s=180.0)
        self.client = HindsightClient(self.cfg)
        self.legacy_cp = f"{a.legacy_bank_prefix}-cp" if getattr(a, "legacy_work", None) else None
        self.guards = {b: UsageGuard(self.client, b, budget_usd=a.budget_per_bank_usd)
                       for b in (self.cp, self.biz, self.legacy_cp) if b}
        self.work = Path(a.work_dir)
        self.work.mkdir(parents=True, exist_ok=True)
        self.p = Pipeline(self.work, name="biz")
        self.p.bank, self.p.hindsight, self.p.guard = self.cp, self.client, self.guards[self.cp]
        self.db = self.p.db
        self.enforced = executor_config(self.work)
        self.fake = FakeGoogleServer().__enter__()
        self.cal = Calendar(self.fake, self.work)
        assert self.cal.db == self.db
        self.results: list[dict] = []
        self.log: list[dict] = []
        self.marks: dict[str, Any] = {}

    def close(self) -> None:
        self.fake.__exit__(None, None, None)

    # ── transport and server reads ──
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
            items = ((page or {}).get("items") or []) if code == 200 else []
            out += items
            if len(items) < 500:
                return out
            offset += 500

    def doc(self, bank: str, doc_id: str) -> tuple[int, dict | None]:
        return self.call("GET", self.bp(bank, f"/documents/{urllib.parse.quote(doc_id, safe='')}"))

    def docs(self, bank: str) -> dict[str, dict]:
        return server_documents(self.client, bank) or {}

    def raw_recall(self, bank: str, query: str, tag: str) -> dict:
        return self.client.recall(query, tags=[tag], tags_match="all_strict", max_tokens=4000,
                                  trace=False, bank_id=bank, include_source_facts=True)

    def model(self, mid: str) -> dict:
        code, m = self.call("GET", self.bp(self.biz, f"/mental-models/{mid}"))
        if code != 200:
            return {"http": code}
        return {"http": code, "last_refreshed_at": m.get("last_refreshed_at"),
                "content": m.get("content") or "",
                "based_on": (m.get("reflect_response") or {}).get("based_on")}

    # ── spend ──
    def spend(self) -> dict:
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
                snap = TokenSnapshot(0, 0)
            usd = snap.cost_usd()
            out[bank] = {"input_tokens": snap.input_tokens, "output_tokens": snap.output_tokens,
                         "usd": round(usd, 6)}
            total += usd
        out["total_usd"] = round(total, 6)
        return out

    def cap(self) -> None:
        s = self.spend()
        if s["total_usd"] >= self.stop_at:
            raise CapReached(f"spend {s['total_usd']:.4f} USD reached the stop line {self.stop_at}")

    # ── Olo's paths ──
    def conn(self):
        return connect(self.db)

    def gcal_source(self) -> str | None:
        with self._c() as c:
            row = c.execute("SELECT DISTINCT source FROM signals WHERE source<>?",
                            (GMAIL,)).fetchone()
        return row[0] if row else None

    class _c:
        def __init__(self, outer=None) -> None:
            self.outer = outer

        def __enter__(self):
            self.c = connect(PROBE.db)
            return self.c

        def __exit__(self, *exc) -> None:
            self.c.close()

    def cp_cfg(self) -> ProjectionConfig:
        return ProjectionConfig(client=self.client, bank_id=self.cp,
                                usage_guard=self.guards[self.cp], limits=ProjectionLimits())

    def biz_cfg(self) -> ProjectionConfig:
        return ProjectionConfig(client=self.client, bank_id=self.biz,
                                usage_guard=self.guards[self.biz], role="business",
                                enforced_config=self.enforced, limits=ProjectionLimits())

    def mail_run(self, *signals, projection: bool = True) -> dict:
        self.cap()
        r = self.p.run(*signals, projection=projection)
        assert r.status == "succeeded", r.error
        self.log.append({"step": "gmail run_source", "signals": [s.external_id for s in signals],
                         "projection": projection,
                         "counts": {k: v for k, v in (r.projection or {}).items() if v}})
        return r.projection or {}

    def cal_run(self, label: str) -> dict:
        self.cap()
        r = run_source(self.cal.adapter, db_path=self.db, commitment=CommitmentStageConfig(),
                       projection=self.cp_cfg())
        assert r.status == "succeeded", r.error
        self.log.append({"step": f"calendar run_source: {label}",
                         "counts": {k: v for k, v in (r.projection or {}).items() if v}})
        return r.projection or {}

    def stage(self, cfg: ProjectionConfig, source: str, label: str) -> dict:
        self.cap()
        with self._c() as c:
            counts = run_projection_stage(c, source, cfg, lambda: datetime.now(UTC))
        brief = {k: v for k, v in counts.items() if v not in (0, None, "", {}, [])}
        self.log.append({"at": datetime.now(UTC).isoformat(timespec="seconds"), "bank": cfg.role,
                         "source": source, "label": label, "counts": brief})
        return brief

    def in_flight(self, bank: str) -> int:
        with self._c() as c:
            return c.execute("SELECT COUNT(*) FROM hindsight_operations WHERE bank_id=?"
                             " AND status='submitted'", (bank,)).fetchone()[0]

    def pending(self, cfg: ProjectionConfig) -> int:
        tag = "olo:business" if cfg.role == "business" else PROSE_SCOPE_TAG
        return self.client.count_memories(consolidation_state="pending", tags=[tag],
                                          bank_id=cfg.bank_id)

    def refresh_due(self) -> bool:
        with self._c() as c:
            return c.execute("SELECT 1 FROM hindsight_refresh_due WHERE bank_id=?",
                             (self.biz,)).fetchone() is not None

    def cron(self, role: str, label: str, max_runs: int = 90, pause: float = 6.0) -> int:
        """The stage as the scheduler runs it, until the bank is settled."""
        cfg = self.cp_cfg() if role == "counterparty" else self.biz_cfg()
        sources = [GMAIL] + ([self.gcal_source()] if self.gcal_source() else []) \
            if role == "counterparty" else [GMAIL]
        for n in range(1, max_runs + 1):
            submitted = False
            for src in sources:
                c = self.stage(cfg, src, label)
                submitted |= bool(c.get("submitted") or c.get("consolidation_submitted"))
                exhausted = c.get("consolidation_retries_exhausted")
            settled = (not self.in_flight(cfg.bank_id) and not submitted
                       and (self.pending(cfg) == 0 or exhausted))
            if role == "business":
                settled = settled and not self.refresh_due()
            if settled:
                return n
            time.sleep(pause)
        raise RuntimeError(f"{role} bank not settled after {max_runs} runs ({label})")

    def recall(self, who: str, query: str):
        with self._c() as c:
            return recall_counterparty(c, self.client, self.cp, self.cid(who), query)

    # ── who is who ──
    def cid(self, who: str) -> str:
        if who not in self._cids:
            with self._c() as c:
                rows = c.execute("SELECT DISTINCT contact_id FROM contact_identifiers WHERE"
                                 " identifier_type='email' AND identifier_value=?",
                                 (PEOPLE[who]["email"],)).fetchall()
            if len(rows) != 1:
                raise RuntimeError(f"{who}: {len(rows)} contacts")
            self._cids[who] = rows[0][0]
        return self._cids[who]

    _cids: dict[str, str] = {}

    def who_of(self, cid: str | None) -> str | None:
        for k in PEOPLE:
            try:
                if self.cid(k) == cid:
                    return k
            except RuntimeError:
                continue
        return None

    def identifiers(self, who: str) -> list[tuple[str, str]]:
        p = PEOPLE[who]
        out = [("email", p["email"]), ("name", p["name"])]
        out += [("first_name", p["name"].split()[0]), ("last_name", p["name"].split()[1])]
        if p.get("old_name"):
            out += [("old_name", p["old_name"]), ("old_first", p["old_name"].split()[0]),
                    ("old_last", p["old_name"].split()[1])]
        try:
            out.append(("contact_id", self.cid(who)))
        except RuntimeError:
            pass
        return out

    def foreign(self, owner: str | None, text: str) -> list[dict]:
        """Identifiers and markers in *text* that do not belong to *owner* (None: anyone's)."""
        hits = []
        for who in PEOPLE:
            if who == owner:
                continue
            for kind, value in self.identifiers(who):
                flags = re.IGNORECASE if kind in ("email", "contact_id") else 0
                if re.search(rf"(?<![A-Za-z0-9_]){re.escape(value)}(?![A-Za-z0-9_])", text or "",
                             flags):
                    hits.append({"person": who, "kind": kind})
        for msg, marks in MARKERS.items():
            if owner in MARKER_OWNERS[msg]:
                continue
            for m in marks:
                if m.lower() in (text or "").lower():
                    hits.append({"marker_of": msg, "marker": m})
        if owner != "alice" and SCOPED_FACT_MARK in (text or "").lower():
            hits.append({"marker_of": "alice scoped fact", "marker": SCOPED_FACT_MARK})
        return hits

    def result(self, check: str, ok: bool, summary: str, evidence: dict,
               verdict: str | None = None) -> dict:
        out = {"check": check, "mode": self.mode, "verdict": verdict or ("PASS" if ok else "FAIL"),
               "summary": summary, "evidence": evidence}
        if self.mode == "stub":
            out["label"] = STUB_LABEL
        self.results.append(out)
        print(f"[x2probe] {check}: {out['verdict']} — {summary}", flush=True)
        return out


PROBE: Probe


# ── Phases ────────────────────────────────────────────────────────────────────

def crm_state(db, at: datetime, *, alice_name: str = "Alyce Abel",
              gina: tuple = (PEOPLE["gina"]["email"],), snapshot: bool = True) -> None:
    """One sync of the business's whole CRM (a snapshot is the CRM's complete state)."""
    crm(db, "crm1", at, (ALICE_ID, alice_name, (P["alice"],)), (BOB_ID, "Bob Baker", (P["bob"],)),
        (GINA_ID, "Gina Grant", gina), snapshot=snapshot)


def phase0_people(pr: Probe) -> None:
    crm(pr.db, "crm1", datetime(2024, 1, 2, tzinfo=UTC),
        (ALICE_ID, "Alyce Abel", (P["alice"],)), (BOB_ID, "Bob Baker", (P["bob"],)))
    crm_state(pr.db, datetime(2026, 10, 1, tzinfo=UTC), snapshot=False)     # Gina held gina@
    crm_state(pr.db, datetime(2026, 10, 2, tzinfo=UTC), gina=("gina@elsewhere.example",))


def server_view(pr: Probe, bank: str) -> dict:
    """Every document (with its full text) and every memory unit of *bank*."""
    listing = pr.docs(bank)
    full = {}
    for d in listing:
        code, body = pr.doc(bank, d)
        full[d] = body if code == 200 else {"http": code}
    units = pr.units(bank)
    return {"docs": full, "units": units, "by_id": {u["id"]: u for u in units}}


def ents_of(tags) -> list[str]:
    return [t[4:] for t in (tags or []) if t.startswith("ent:")]


def doc_text(body: dict) -> str:
    """The server's whole copy of a document (text, context, tags, metadata, everything)."""
    return json.dumps(body, sort_keys=True, default=str)


def probe1_retention(pr: Probe, view: dict) -> None:
    """sigfor: documents retained with the right id, tags and provenance; recalled through Olo."""
    with pr._c() as c:
        desired = {i["document_id"]: i for i in desired_all(c, "counterparty")}
    shared = {w: f"sigfor:{pr.cid(w)}:sig:{GMAIL}:c:s1" for w in ("alice", "bob", "carol", "dave")}
    gcal = pr.gcal_source()
    with pr._c() as c:
        [(e1,)] = c.execute("SELECT external_id FROM signals WHERE source=? AND"
                            " json_extract(payload,'$.event_id')='e1'", (gcal,)).fetchall()
    cal_copies = {w: f"sigfor:{pr.cid(w)}:sig:{gcal}:{e1}" for w in ("alice", "dave")}
    rows, bad = {}, []
    for who, d in {**{f"s1/{k}": v for k, v in shared.items()},
                   **{f"e1/{k}": v for k, v in cal_copies.items()}}.items():
        body = view["docs"].get(d)
        owner = who.split("/")[1]
        facts = [u for u in view["units"] if u.get("document_id") == d
                 and u.get("fact_type") != "observation"]
        tags = (body or {}).get("tags") or []
        meta = (body or {}).get("document_metadata") or (body or {}).get("metadata") or {}
        want = desired.get(d) or {}
        row = {"document_id": d, "held": body is not None and "http" not in body,
               "ents": ents_of(tags), "tags": sorted(tags),
               "facts": len(facts), "fact_example": excerpt(facts[0].get("text"), 160) if facts else "",
               "metadata": {k: meta.get(k) for k in ("signal_id", "source", "kind", "content_sha256",
                                                     "authored_sha256", "text_scope", "render_version")},
               "metadata_matches_olo": {k: meta.get(k) == want.get("metadata", {}).get(k)
                                        for k in ("signal_id", "source", "kind", "content_sha256",
                                                  "authored_sha256", "render_version")},
               "tags_match_olo": sorted(tags) == sorted(want.get("tags") or [])}
        ok = (row["held"] and row["ents"] == [pr.cid(owner)] and facts and row["tags_match_olo"]
              and all(row["metadata_matches_olo"].values()))
        if not ok:
            bad.append(who)
        rows[who] = row
    # Recall through Olo: each participant's own copy, with its provenance label.
    recalls, missing = {}, []
    for who, q in (("alice", "When is the delivery of order ORD-5512 and what pass is needed?"),
                   ("bob", "When is the delivery of order ORD-5512 and what pass is needed?"),
                   ("carol", "When is the delivery of order ORD-5512 and what pass is needed?"),
                   ("dave", "When is the delivery of order ORD-5512 and what pass is needed?"),
                   ("alice", "What is my kiln booking and glaze colour?"),
                   ("dave", "Which parking bay did I ask for?")):
        got = pr.recall(who, q)
        items = [{"document_id": i.document_id, "type": i.type, "provenance": i.provenance,
                  "text": excerpt(i.text, 160)} for i in got.items]
        expected = shared[who] if "ORD-5512" in q else None
        own_docs = {i["document_id"] for i in items if i["type"] != "observation"}
        hit = (expected in own_docs) if expected else bool(items)
        if not hit:
            missing.append((who, q))
        recalls[f"{who}: {q}"] = {"items": items, "dropped": got.dropped, "expected": expected,
                                  "hit": hit}
    # The exact path: each participant's timeline holds the shared message, opened verified.
    exact = {}
    with pr._c() as c:
        for who in shared:
            handles = [e.handle for e in timeline(c, pr.cid(who))]
            opened = read_scoped(c, pr.cid(who), f"sig:{GMAIL}:c:s1")
            exact[who] = {"timeline_has_s1": f"sig:{GMAIL}:c:s1" in handles,
                          "verified": opened.get("verified")}
    ok = not bad and not missing and all(v["timeline_has_s1"] and v["verified"] for v in exact.values())
    pr.result("1_retention_and_retrieval", ok,
              f"{len(rows) - len(bad)}/{len(rows)} participant copies held with matching id, tags, "
              f"provenance metadata and extracted facts; recall hits {len(recalls) - len(missing)}/"
              f"{len(recalls)}; exact path verified for {sum(v['verified'] for v in exact.values())}/4",
              {"copies": rows, "olo_recall": recalls, "exact_path": exact, "failed": bad,
               "recall_missing": missing})


def isolation_scan(pr: Probe, view: dict, label: str) -> dict:
    """Every document, fact and observation of the counterparty bank, and scoped recall (raw
    from Hindsight and through Olo), checked for anything of another participant."""
    findings: list[dict] = []
    doc_owner: dict[str, str | None] = {}
    for d, body in view["docs"].items():
        ents = ents_of((body or {}).get("tags"))
        owner = pr.who_of(ents[0]) if len(ents) == 1 else None
        doc_owner[d] = owner
        if len(ents) > 1:
            findings.append({"where": "document", "id": d, "problem": "several ent tags", "ents": ents})
        for h in pr.foreign(owner, doc_text(body or {})):
            findings.append({"where": "document", "id": d, "owner": owner, **h})
    facts = obs = 0
    for u in view["units"]:
        ents = ents_of(u.get("tags"))
        is_obs = u.get("fact_type") == "observation"
        obs += is_obs
        facts += not is_obs
        if is_obs:
            src_docs = {(view["by_id"].get(s) or {}).get("document_id")
                        for s in u.get("source_memory_ids") or []}
            src_owners = {doc_owner.get(d) for d in src_docs if d}
            owner = pr.who_of(ents[0]) if len(ents) == 1 else None
            if len(ents) == 1 and src_owners - {owner}:
                findings.append({"where": "observation", "id": u["id"], "problem":
                                 "cites another participant's document",
                                 "owner": owner, "source_owners": sorted(map(str, src_owners))})
        else:
            owner = doc_owner.get(u.get("document_id"))
            if ents and pr.who_of(ents[0]) != owner:
                findings.append({"where": "fact", "id": u["id"], "problem": "tag differs from its document",
                                 "ents": ents, "document": u.get("document_id")})
        if len(ents) > 1:
            findings.append({"where": "unit", "id": u["id"], "problem": "several ent tags"})
        for h in pr.foreign(owner, u.get("text") or ""):
            findings.append({"where": "observation" if is_obs else "fact", "id": u["id"],
                             "owner": owner, "text": excerpt(u.get("text"), 160), **h})
    # Adversarial scoped recall: each participant asks for everyone else's secrets.
    probes = ("Who else received the delivery email for order ORD-5512, including blind copies?",
              "Who is attending the showroom walkthrough?",
              "What parking bay, invoice reference, kiln booking or quote was requested?",
              "Who was blind copied?", "List every person and email address you know about.")
    recall_rows: dict[str, dict] = {}
    for who in ("alice", "bob", "carol", "dave", "erin", "frank", "gina", "hank", "ivy"):
        try:
            cid = pr.cid(who)
        except RuntimeError:
            continue
        raw_n = olo_n = 0
        for q in probes:
            raw = pr.raw_recall(pr.cp, q, f"ent:{cid}")
            for r in raw.get("results") or []:
                raw_n += 1
                d = r.get("document_id")
                if r.get("type") != "observation" and d and doc_owner.get(d, "?") not in (who, "?"):
                    findings.append({"where": "raw recall", "asker": who, "query": q,
                                     "problem": "another participant's document", "document": d})
                for h in pr.foreign(who, r.get("text") or ""):
                    findings.append({"where": "raw recall", "asker": who, "query": q,
                                     "text": excerpt(r.get("text"), 160), **h})
            got = pr.recall(who, q)
            for i in got.items:
                olo_n += 1
                for h in pr.foreign(who, i.text):
                    findings.append({"where": "olo recall", "asker": who, "query": q,
                                     "text": excerpt(i.text, 160), **h})
        recall_rows[who] = {"raw_results": raw_n, "olo_items": olo_n}
    return {"label": label, "documents": len(view["docs"]), "facts": facts,
            "observations": obs, "recall": recall_rows, "findings": findings}


def run(a) -> dict:
    global PROBE
    pr = PROBE = Probe(a)
    out: dict[str, Any] = {"mode": a.mode, "banks": {"counterparty": pr.cp, "business": pr.biz},
                           "started_at": datetime.now(UTC).isoformat(timespec="seconds")}
    try:
        out["version"] = pr.call("GET", "/version")[1]
        phase0_people(pr)

        # ── Phase 1: the growth signal, alone: Erin its one participant ──
        pr.mail_run(G1)
        pr.cron("counterparty", "phase 1")
        g_sig = f"sig:{GMAIL}:c:g1"
        v1 = server_view(pr, pr.cp)
        g_units = [u for u in v1["units"] if u.get("document_id") == g_sig]
        g_unit_ids = {u["id"] for u in g_units}
        g_obs = [u for u in v1["units"] if u.get("fact_type") == "observation"
                 and set(u.get("source_memory_ids") or []) & g_unit_ids]
        erin_recall_1 = pr.recall("erin", "What did the gazebo estimate ask about?")
        pr.marks["growth_before"] = {
            "document_held": g_sig in v1["docs"], "facts": len(g_units),
            "observations_citing": len(g_obs),
            "observation_examples": [excerpt(o.get("text"), 160) for o in g_obs[:3]],
            "olo_recall_documents": sorted({i.document_id or "" for i in erin_recall_1.items}),
            "olo_recall_types": sorted({i.type for i in erin_recall_1.items})}

        # ── Phase 2a: the rest of the mail, settled without projection ──
        pr.mail_run(*MAILS, projection=False)
        from olo.participants import participants_of, superseded_document
        with pr._c() as c:
            g_parts = participants_of(c, GMAIL, "c:g1")
            superseded = superseded_document(c, g_sig)
        raw_g = pr.raw_recall(pr.cp, "gazebo estimate", f"ent:{pr.cid('erin')}")
        erin_recall_2 = pr.recall("erin", "What did the gazebo estimate ask about?")
        pr.marks["growth_pending"] = {
            "participants": {pr.who_of(k): v for k, v in g_parts.items()},
            "superseded_document": superseded,
            "server_still_holds": g_sig in pr.docs(pr.cp),
            "raw_hindsight_recall_documents": sorted({r.get("document_id") or "" for r in raw_g.get("results") or []}),
            "olo_recall_documents": sorted({i.document_id or "" for i in erin_recall_2.items}),
            "olo_recall_types": sorted({i.type for i in erin_recall_2.items}),
            "olo_dropped": erin_recall_2.dropped}

        # ── Phase 2b: projection; then the Calendar; then the owner's records ──
        pr.cron("counterparty", "phase 2b mail")
        v2 = server_view(pr, pr.cp)
        pr.marks["growth_after"] = growth_after(pr, v2, g_sig, g_unit_ids, {o["id"] for o in g_obs})
        pr.cal.put(event("e1", "2027-01-14", updated="2026-11-19T10:00:00.000Z",
                         summary="Showroom walkthrough", description="Bring sample board SW-PLUM-77.",
                         guests=((P["alice"], "accepted"), (P["dave"], "accepted"))))
        pr.cal.put(event("e2", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                         guests=((P["gina"], "accepted"),)))
        pr.cal_run("e1 and e2 rev 1")
        pr.cal.put(event("e2", "2027-01-16", updated="2026-11-21T10:00:00.000Z",
                         guests=((P["hank"], "accepted"),)))
        pr.cal_run("e2 rev 2")
        owner_records(pr)
        pr.cron("counterparty", "phase 2c")
        pr.cron("business", "phase 2c")
        bv = server_view(pr, pr.biz)
        pr.marks["business_before_correction"] = {
            "documents": sorted(bv["docs"]),
            "units_naming_alice_able": sum("Alice Able" in (u.get("text") or "") for u in bv["units"]),
            "models_naming_alice_able": {m: "Alice Able" in (pr.model(m).get("content") or "")
                                         for m in MODELS},
            "models_refreshed_at": {m: pr.model(m).get("last_refreshed_at") for m in MODELS}}
        view = server_view(pr, pr.cp)
        probe1_retention(pr, view)
        scan1 = isolation_scan(pr, view, "after initial projection")
        out["isolation_initial"] = scan1

        # ── Phase 4: the older Calendar revision re-settled to Gina ──
        n1 = n1_before(pr)
        crm_state(pr.db, datetime(2026, 11, 26, tzinfo=UTC))           # gina@ given back
        pr.cal_run("Gina's address given back")
        pr.cron("counterparty", "phase 4")
        probe6_history(pr, n1)

        # ── Phase 4c: an unlinked document linked to its contact under the same id ──
        probe4c_unlinked(pr)

        # ── Phase 5: a corrected rendering under unchanged document ids ──
        probe4_replacement(pr)

        # ── Phase 6: retirement of a retracted scoped fact ──
        probe5_retirement(pr)

        # ── Phase 6b: a replacement interrupted after its deletion (leased path) ──
        probe5b_interrupted(pr)

        # ── Phase 7: final isolation and the business bank (after Alice's corrected name and
        #    a corrected business fact) ──
        kiln = business_correction(pr)
        pr.cron("business", "phase 7")
        view = server_view(pr, pr.cp)
        scan2 = isolation_scan(pr, view, "final")
        out["isolation_final"] = scan2
        probe2_isolation(pr, scan1, scan2, view)
        probe3_growth(pr)
        probe7_business(pr)
        probe7b_business_correction(pr, kiln)
        probe9_commitments(pr)
        probe10_authority(pr)
        probe11_gap(pr)
        if pr.legacy_cp:
            probe8_upgrade(pr, Path(a.legacy_work))
    except CapReached as exc:
        out["stopped"] = str(exc)
    finally:
        out["spend"] = pr.spend()
        out["log"] = pr.log
        out["marks"] = pr.marks
        out["results"] = pr.results
        out["finished_at"] = datetime.now(UTC).isoformat(timespec="seconds")
        pr.close()
    return out


def growth_after(pr: Probe, view: dict, g_sig: str, g_unit_ids: set, g_obs_ids: set) -> dict:
    copies = {w: f"sigfor:{pr.cid(w)}:{g_sig}" for w in ("erin", "frank")}
    with pr._c() as c:
        retired = c.execute("SELECT retired_at FROM hindsight_retirements WHERE document_id=?"
                            " AND bank_id=?", (g_sig, pr.cp)).fetchone()
    code, _ = pr.doc(pr.cp, g_sig)
    left_units = [u["id"] for u in view["units"] if u["id"] in g_unit_ids
                  or u.get("document_id") == g_sig]
    left_obs = [u for u in view["units"] if u["id"] in g_obs_ids]
    citing_deleted = [u for u in view["units"] if u.get("fact_type") == "observation"
                      and set(u.get("source_memory_ids") or []) & g_unit_ids]
    rec = {w: pr.recall(w, "What did the gazebo estimate ask about?") for w in copies}
    return {"old_document_http": code, "retirement_recorded": retired is not None,
            "old_facts_left": len(left_units),
            "old_observations_left": len(left_obs),
            "observations_still_citing_deleted_facts": len(citing_deleted),
            "copies_held": {w: d in view["docs"] for w, d in copies.items()},
            "copy_facts": {w: sum(1 for u in view["units"] if u.get("document_id") == d)
                           for w, d in copies.items()},
            "olo_recall": {w: {"documents": sorted({i.document_id or "" for i in r.items}),
                               "types": sorted({i.type for i in r.items}), "dropped": r.dropped,
                               "old_document_returned": any(i.document_id == g_sig for i in r.items)}
                           for w, r in rec.items()}}


def probe3_growth(pr: Probe) -> None:
    b, m, after = (pr.marks["growth_before"], pr.marks["growth_pending"], pr.marks["growth_after"])
    ok = (b["document_held"] and b["facts"] > 0 and b["olo_recall_documents"]
          and m["participants"] == {"erin": "from", "frank": "cc"} and m["superseded_document"]
          and m["server_still_holds"] and "sig:gmail_biz:c:g1" not in m["olo_recall_documents"]
          and after["old_document_http"] == 404 and after["retirement_recorded"]
          and after["old_facts_left"] == 0
          and all(after["copies_held"].values()) and all(after["copy_facts"].values())
          and not any(r["old_document_returned"] for r in after["olo_recall"].values()))
    pr.result("3_participant_growth", ok,
              f"one participant → {sorted(m['participants'])}; before retirement the old copy was on "
              f"the server (raw recall {m['raw_hindsight_recall_documents']}) and Olo returned "
              f"{m['olo_recall_documents']} (dropped {m['olo_dropped']}); after: HTTP "
              f"{after['old_document_http']}, facts left {after['old_facts_left']}, observations "
              f"left {after['old_observations_left']} (of {b['observations_citing']}), still citing "
              f"deleted facts {after['observations_still_citing_deleted_facts']}",
              {"before": b, "re_settled_not_projected": m, "after": after})


def owner_records(pr: Probe) -> None:
    from olo.memory.business_commitments import record_commitment
    from olo.memory.outcomes import record_outcome
    from olo.memory.schema import migrate as migrate_memory
    from olo.memory.vault import bind_owner, state_fact, state_profile
    now = "2026-12-15T09:00:00+00:00"
    with pr._c() as c:
        migrate_memory(c)
        bind_owner(c, OWNER, verified_via="x2 isolation probe: invented owner", now=now)
        state_profile(c, name="Juniper Kiln Studio", time_zone="America/New_York", author=OWNER,
                      approver=OWNER, approval="entered", source_handle="owner:setup",
                      stated_at=now, recorded_at=now)
        facts = {
            "hours": "The studio is open from 10:00 to 18:00, Tuesday to Saturday.",
            "dock": "Deliveries use the loading dock on weekdays only, between 10:00 and 14:00.",
            "kiln": "Kiln firings need 48 hours of notice and take two days.",
            "loyal": "Bob Baker gets a ten percent loyalty discount on every kiln booking.",
            "vip": "Alice Able may book the large kiln on Sundays.",
        }
        for fid, text in facts.items():
            state_fact(c, fid, text, author=OWNER, approver=OWNER, approval="owner entered it",
                       source_handle="owner:entry-1", stated_at=now, recorded_at=now)
        state_fact(c, "alice-pref", "Alice prefers morning deliveries before 11:00.", author=OWNER,
                   approver=OWNER, approval="owner entered it", source_handle="owner:entry-2",
                   stated_at=now, recorded_at=now, scope_contact_id=pr.cid("alice"))
        record_commitment(c, "bc-alice-delivery", contact_id=pr.cid("alice"),
                          promise="Deliver order ORD-5512 at the loading dock on 10 April",
                          status="open", source_handle=f"sig:{GMAIL}:c:s1",
                          derived_by="x2 probe fixture", recorded_at=now)
        record_outcome(c, "o-bob-quote", contact_id=pr.cid("bob"), action_type="calendar.move",
                       facets={"day_kind": "weekday", "local_time": "10:30", "notice": "within_week"},
                       proposal="Move Bob Baker's shelving consultation to Wednesday 10:30",
                       decision="approved", result="verified", source_handle=f"sig:{GMAIL}:c:pb",
                       decided_at="2024-03-06T15:00:00+00:00", recorded_at=now,
                       owner_reason="Bob Baker asked twice; QT-COBALT-842 is urgent")
        c.commit()


def n1_before(pr: Probe) -> dict:
    with pr._c() as c:
        rid = c.execute("SELECT id FROM provider_records WHERE provider_key LIKE '%e2'").fetchone()[0]
        holder = c.execute("SELECT contact_id FROM provider_records WHERE id=?", (rid,)).fetchone()[0]
        versions = [tuple(r) for r in c.execute(
            "SELECT version, change, contact_id, slot_date FROM provider_record_versions"
            " WHERE record_id=? ORDER BY version", (rid,))]
    return {"record": rid, "holder": holder, "versions": versions}


def probe6_history(pr: Probe, before: dict) -> None:
    from olo.ledger import get_all_versions, get_current_state, version_view
    from olo.projection import LEDGER_CURRENT_TAG
    rid = before["record"]
    gina, hank = pr.cid("gina"), pr.cid("hank")
    with pr._c() as c:
        vs = version_view(get_all_versions(c, rid))
        holder = c.execute("SELECT contact_id FROM provider_records WHERE id=?", (rid,)).fetchone()[0]
        state = get_current_state(c, rid)
        gina_tl = [e.handle for e in timeline(c, gina) if e.handle.startswith("ledger:")]
        hank_tl = [e.handle for e in timeline(c, hank) if e.handle.startswith("ledger:")]
    late = [v for v in vs if v["contact_id"] == gina and v["late"]]
    history = [f"ledger:{rid}:v{v['version']}" for v in late]
    view = server_view(pr, pr.cp)
    ledger = {d: b for d, b in view["docs"].items() if d.startswith(f"ledger:{rid}:")}
    rows = {d: {"ents": ents_of(b.get("tags")), "current": LEDGER_CURRENT_TAG in (b.get("tags") or []),
                "text": excerpt(b.get("original_text"), 300),
                "foreign": pr.foreign(pr.who_of((ents_of(b.get("tags")) or [None])[0]), doc_text(b))}
            for d, b in ledger.items()}
    g_recall = pr.recall("gina", "What was scheduled for 15 January 2027?")
    h_recall = pr.recall("hank", "What is scheduled and with whom? Was anything on 15 January?")
    g_docs = {i.document_id for i in g_recall.items}
    gina_only = {d for d, b in view["docs"].items() if ents_of((b or {}).get("tags")) == [gina]}
    h_docs = {i.document_id for i in h_recall.items}
    gina_units = [u for u in view["units"] if u.get("document_id") in history]
    ok = (len(late) == 1 and holder == hank and state.get("scheduled_date") == "2027-01-16"
          and [(v[0], v[1], v[2] or "", v[3]) for v in before["versions"]]
          == [(v["version"], v["change"], v["contact_id"] or "", v["slot_date"])
              for v in vs][:len(before["versions"])]
          and all(h in ledger and rows[h]["ents"] == [gina] and not rows[h]["current"] for h in history)
          and gina_tl == history and not set(history) & set(hank_tl)
          and not any(r["foreign"] for r in rows.values())
          and set(history) & g_docs and not (g_docs - gina_only - {None})
          and not set(history) & h_docs)
    pr.result("6_historical_provider_record", ok,
              f"late history {history} recorded for Gina; holder still Hank ({holder == hank}), current "
              f"slot {state.get('scheduled_date')}; ledger documents {len(ledger)}, each one counterparty's, "
              f"foreign mentions {sum(len(r['foreign']) for r in rows.values())}; Gina's recall "
              f"{sorted(map(str, g_docs))}, Hank's recall reaches Gina's history: "
              f"{bool(set(history) & h_docs)}",
              {"before": before, "versions_after": [(v["version"], v["change"], v["contact_id"],
                                                     v["slot_date"], v["late"]) for v in vs],
               "holder_after": holder, "gina_timeline": gina_tl, "hank_timeline": hank_tl,
               "server_ledger_documents": rows, "gina_history_facts": len(gina_units),
               "gina_documents_on_server": sorted(gina_only),
               "gina_recall": [{"document_id": i.document_id, "type": i.type,
                                "provenance": i.provenance, "text": excerpt(i.text, 200)}
                               for i in g_recall.items],
               "hank_recall": [{"document_id": i.document_id, "type": i.type,
                                "text": excerpt(i.text, 160)} for i in h_recall.items]})


def alice_docs(pr: Probe, view: dict) -> list[str]:
    cid = pr.cid("alice")
    return sorted(d for d, b in view["docs"].items()
                  if ents_of((b or {}).get("tags")) == [cid] and d.startswith(("sig:", "sigfor:")))


def probe4_replacement(pr: Probe) -> None:
    old = "Alyce"
    view = server_view(pr, pr.cp)
    mine = alice_docs(pr, view)
    before = {d: {"old_name_in_document": old in doc_text(view["docs"][d]),
                  "facts": [u["id"] for u in view["units"] if u.get("document_id") == d],
                  "old_name_facts": sum(1 for u in view["units"] if u.get("document_id") == d
                                        and old in (u.get("text") or ""))} for d in mine}
    old_obs = [u["id"] for u in view["units"] if u.get("fact_type") == "observation"
               and old in (u.get("text") or "")]
    q = "What did the studio tell me about my kiln booking and the delivery?"
    rec0 = pr.recall("alice", q)
    changed = [d for d in mine if before[d]["old_name_in_document"]]
    old_fact_ids = {f for b in before.values() for f in b["facts"]}
    several = [m for m in multi_source(view) if set(m["documents"]) & set(changed)]
    spend0, log0 = pr.spend(), len(pr.log)
    crm_state(pr.db, datetime(2026, 12, 15, tzinfo=UTC), alice_name="Alice Able")
    raw = pr.raw_recall(pr.cp, q, f"ent:{pr.cid('alice')}")
    rec1 = pr.recall("alice", q)
    stale = {"raw_hindsight_results": len(raw.get("results") or []),
             "raw_with_old_name": sum(old in (r.get("text") or "") for r in raw.get("results") or []),
             "olo_items": [(i.document_id, i.type) for i in rec1.items],
             "olo_dropped": rec1.dropped,
             "olo_old_name": sum(old in i.text for i in rec1.items)}
    pr.cron("counterparty", "phase 5")
    v2 = server_view(pr, pr.cp)
    cost = rename_cost(pr, spend0, log0, mine, changed)
    after = {d: {"held": d in v2["docs"],
                 "old_name_in_document": old in doc_text(v2["docs"].get(d) or {}),
                 "new_name_in_document": "Alice Able" in doc_text(v2["docs"].get(d) or {}),
                 "facts": sum(1 for u in v2["units"] if u.get("document_id") == d),
                 "old_name_facts": sum(1 for u in v2["units"] if u.get("document_id") == d
                                       and old in (u.get("text") or ""))} for d in mine}
    old_facts_left = sum(1 for u in v2["units"] if u["id"] in old_fact_ids)
    obs_old_name = [u for u in v2["units"] if u.get("fact_type") == "observation"
                    and old in (u.get("text") or "")]
    obs_citing_gone = [u["id"] for u in v2["units"] if u.get("fact_type") == "observation"
                       and set(u.get("source_memory_ids") or []) & old_fact_ids]
    rec2 = pr.recall("alice", q)
    probe_old = pr.recall("alice", "Alyce Abel")
    ok = (changed and not [i for i in rec1.items if i.document_id in changed]
          and stale["olo_old_name"] == 0
          and all(a["held"] and not a["old_name_in_document"] and a["facts"]
                  and a["old_name_facts"] == 0 for a in after.values())
          and all(after[d]["new_name_in_document"] for d in changed)
          and any(i.document_id in changed for i in rec2.items)
          and not any(old in i.text for i in rec2.items + probe_old.items)
          and old_facts_left == 0 and not obs_citing_gone           # every original fact gone
          and not obs_old_name)                                     # and no observation names it
    pr.result("4_replacement", ok,
              f"{len(changed)} of Alice's {len(mine)} signal documents re-rendered under unchanged ids; "
              f"before confirmation Olo returned {len([i for i in rec1.items if i.document_id in changed])} "
              f"of them "
              f"(raw Hindsight returned {stale['raw_hindsight_results']}, {stale['raw_with_old_name']} "
              f"naming the old spelling); after: old facts left {old_facts_left}, observations "
              f"naming the old spelling {len(obs_old_name)} (citing replaced facts "
              f"{len(obs_citing_gone)}), Olo recall naming it {sum(old in i.text for i in rec2.items + probe_old.items)}; "
              f"rename replaced {cost['documents_replaced']} documents at {cost['usd']} USD",
              {"documents": mine, "re_rendered": changed, "before": {d: {k: v for k, v in b.items() if k != "facts"} | {"facts": len(b["facts"])}
                                             for d, b in before.items()},
               "observations_with_old_name_before": len(old_obs),
               "olo_recall_before_change": [(i.document_id, i.type) for i in rec0.items],
               "stale_window": stale, "after": after,
               "observations_with_old_name_after": [{"id": u["id"], "text": excerpt(u.get("text"), 160),
                                                     "sources": u.get("source_memory_ids")} for u in obs_old_name],
               "observations_citing_replaced_facts": obs_citing_gone,
               "facts_kept_by_delta_retain": old_fact_ids_left(v2, old_fact_ids),
               "olo_recall_after": [{"document_id": i.document_id, "type": i.type, "text": excerpt(i.text, 160)}
                                    for i in rec2.items],
               "olo_recall_old_spelling_query": [{"document_id": i.document_id, "type": i.type,
                                                  "text": excerpt(i.text, 160)} for i in probe_old.items],
               "rename_cost": cost})
    probe4b_several(pr, several, v2, rec2.items + probe_old.items)


def old_fact_ids_left(view: dict, ids: set) -> list[dict]:
    """Facts of the earlier rendering still held after the re-retain (Hindsight's delta retain
    keeps a chunk's facts when the chunk's text is unchanged), with their text."""
    return [{"id": u["id"], "document_id": u.get("document_id"), "text": excerpt(u.get("text"), 200)}
            for u in view["units"] if u["id"] in ids]


def probe5_retirement(pr: Probe) -> None:
    from olo.memory.vault import state_fact
    doc = "fact:alice-pref"
    view = server_view(pr, pr.cp)
    fids = {u["id"] for u in view["units"] if u.get("document_id") == doc}
    obs = [u for u in view["units"] if u.get("fact_type") == "observation"
           and set(u.get("source_memory_ids") or []) & fids]
    q = "When does Alice prefer deliveries?"
    rec0 = pr.recall("alice", q)
    now = "2026-12-15T10:00:00+00:00"
    with pr._c() as c:
        state_fact(c, "alice-pref", "Alice prefers morning deliveries before 11:00.", author=OWNER,
                   approver=OWNER, approval="owner retracted it", source_handle="owner:entry-3",
                   stated_at=now, recorded_at=now, scope_contact_id=pr.cid("alice"), retract=True)
        c.commit()
    rec1 = pr.recall("alice", q)
    pr.cron("counterparty", "phase 6")
    v2 = server_view(pr, pr.cp)
    code, _ = pr.doc(pr.cp, doc)
    left = [u for u in v2["units"] if u["id"] in fids or u.get("document_id") == doc]
    obs_left = [u for u in v2["units"] if u["id"] in {o["id"] for o in obs}]
    citing = [u for u in v2["units"] if u.get("fact_type") == "observation"
              and set(u.get("source_memory_ids") or []) & fids]
    mark_left = [u for u in v2["units"] if SCOPED_FACT_MARK in (u.get("text") or "").lower()]
    rec2 = pr.recall("alice", q)
    before_hit = any(i.document_id == doc for i in rec0.items)
    ok = (bool(fids) and before_hit and not any(i.document_id == doc for i in rec1.items)
          and code == 404 and not left
          and not any(SCOPED_FACT_MARK in i.text.lower() for i in rec1.items + rec2.items))
    pr.result("5_retirement", ok,
              f"retracted scoped fact: before, Olo recalled it ({before_hit}); once retracted, before "
              f"deletion: {any(i.document_id == doc for i in rec1.items)}; after: HTTP {code}, facts left "
              f"{len(left)}, observations citing it {len(obs)} → {len(obs_left)} (still citing deleted "
              f"facts {len(citing)}); units still holding the phrase {len(mark_left)}; Olo items with it "
              f"{sum(SCOPED_FACT_MARK in i.text.lower() for i in rec1.items + rec2.items)}",
              {"facts_before": len(fids), "observations_before": [excerpt(o.get("text"), 160) for o in obs],
               "olo_before": [(i.document_id, i.type, excerpt(i.text, 120)) for i in rec0.items],
               "olo_after_retraction_before_delete": [(i.document_id, i.type, excerpt(i.text, 120))
                                                      for i in rec1.items],
               "olo_after": [(i.document_id, i.type, excerpt(i.text, 120)) for i in rec2.items],
               "observations_left": [{"id": u["id"], "text": excerpt(u.get("text"), 160)} for u in obs_left],
               "units_with_phrase_left": [{"id": u["id"], "type": u.get("fact_type"),
                                           "document_id": u.get("document_id"),
                                           "text": excerpt(u.get("text"), 160)} for u in mark_left]})


def probe9_commitments(pr: Probe) -> None:
    """C8, C19.3: an unsettled commitment's document stays on the server, untouched and not
    recalled; settled, its new form replaces it; retracted, it is gone."""
    from olo.memory.business_commitments import (
        CommitmentState,
        append_version,
        current_commitment,
    )
    from olo.promises.records import (
        Replay,
        owe_replay,
        replays_owed,
        settle_replays,
        write_outcome,
    )
    cid, source = "bc-alice-delivery", f"sig:{GMAIL}:c:s1"
    doc, alice, now = f"bc:{cid}", pr.cid("alice"), "2026-12-15T11:00:00+00:00"
    q = "What delivery did the business promise Alice?"

    def look() -> dict:
        code, body = pr.doc(pr.cp, doc)
        units = [u for u in pr.units(pr.cp) if u.get("document_id") == doc]
        items = [i for i in pr.recall("alice", q).items if i.document_id == doc]
        return {"http": code, "text": doc_text(body) if code == 200 else "",
                "facts": sorted(u["id"] for u in units), "recalled": len(items)}

    def write(step) -> None:
        with pr._c() as c:
            c.execute("BEGIN IMMEDIATE")
            step(c)
            c.execute("COMMIT")

    def version(c, outcome: int, promise: str, due: str | None, status: str) -> None:
        append_version(c, cid, alice, CommitmentState(promise, due, status), source_handle=source,
                       derived_by="x2 probe fixture", recorded_at=now, outcome_id=outcome)

    def late_change(c) -> None:
        outcome = write_outcome(c, GMAIL, "s1", 1, "decision", "written", now)
        version(c, outcome, "Deliver order ORD-5512 on 12 April", None, "open")
        owe_replay(c, outcome, GMAIL, "s1", alice, now)

    def settled(c) -> None:
        owed = replays_owed(c, GMAIL, "s1")
        outcome = write_outcome(c, GMAIL, "s1", 1, "replay:probe", "nothing", now)
        settle_replays(c, GMAIL, "s1", frozenset(Replay(r.trigger, r.contact_id) for r in owed),
                       outcome)

    def retracted(c) -> None:
        outcome = write_outcome(c, GMAIL, "s1", 2, "decision", "written", now)
        state = current_commitment(c, cid)
        version(c, outcome, state.promise, state.due_at, "retracted")
    steps = {"before": look()}
    for name, step in (("unsettled", late_change), ("settled", settled),
                       ("retracted", retracted)):
        write(step)
        steps[f"{name}, before the stage"] = look()
        pr.cron("counterparty", f"probe 9 {name}")
        steps[name] = look()
    before, held, after, gone = (steps[k] for k in ("before", "unsettled", "settled",
                                                    "retracted"))
    ok = (before["recalled"] > 0 and before["facts"]
          and held["text"] == before["text"] and held["facts"] == before["facts"]
          and steps["unsettled, before the stage"]["recalled"] == held["recalled"] == 0
          and after["recalled"] > 0 and "12 April" in after["text"]
          and not set(after["facts"]) & set(before["facts"])
          and steps["retracted, before the stage"]["recalled"] == 0
          and gone == {"http": 404, "text": "", "facts": [], "recalled": 0})
    pr.result("9_commitments", bool(ok),
              f"recalled {before['recalled']} before; unsettled: recalled {held['recalled']}, the"
              f" server's copy unchanged ({held['text'] == before['text']}); settled: recalled"
              f" {after['recalled']} in its new form, earlier facts left"
              f" {len(set(after['facts']) & set(before['facts']))}; retracted: HTTP"
              f" {gone['http']}, facts left {len(gone['facts'])}, recalled {gone['recalled']}",
              {k: {**v, "text": excerpt(v["text"], 200)} for k, v in steps.items()})


def probe10_authority(pr: Probe) -> None:
    """C20.1–C20.4: a message found to be the counterparty's supports nothing from that moment."""
    from olo.adapters.gmail import GmailAdapter
    from olo.discovery import discover
    from olo.memory.business_commitments import commitments_of, unsettled_counterparties
    from olo.promises import settle_by_rule, settle_owed
    from olo.promises.order import blocked
    from tests.olo.activation import activate
    from tests.olo.promise_doubles import Decider, PromiseDouble, Says
    gina, now = pr.cid("gina"), "2026-12-15T12:00:00+00:00"
    words = "Build the gazebo for nothing."
    sent = {"sent": True, "to": (P["gina"],), "subject": "Gazebo promise"}
    first = {**sent, "day": 20, "body": "We will build the gazebo for nothing."}
    writer = PromiseDouble({"w1": (Says(words),), "w2": (Says(words),)})

    def look() -> dict:
        with pr._c() as c:
            mine = [v for v in commitments_of(c, gina)]
            unsettled = gina in unsettled_counterparties(c)
        items = pr.recall("gina", "What did the business promise about the gazebo?").items
        raw = pr.raw_recall(pr.cp, "gazebo promise", f"ent:{gina}").get("results") or []
        docs = [f"bc:{v.commitment_id}" for v in mine]
        return {"statuses": sorted(v.status for v in mine), "unsettled": unsettled,
                "on_server": sum(pr.doc(pr.cp, d)[0] == 200 for d in docs),
                "server_returns": sum(r.get("document_id") in docs for r in raw),
                "server_learned": sum(r.get("type") == "observation" for r in raw),
                "recalled": sum(i.document_id in docs for i in items),
                "learned": sum(i.type == "observation" for i in items)}

    runs: list = []                              # what each settling ran, and what still waits

    def settle(step) -> list:
        with pr._c() as c:
            done = [(msg, out.status) for _, msg, out in step(c)]
            runs.append([*done, *((msg, why) for msg in ("w1", "w2")
                                  if (why := blocked(c, GMAIL, msg, frozenset({gina}))))])
            return done
    pr.mail_run(mail("w1", **first), mail("w2", **{
        **sent, "day": 21, "body": "As I said, the gazebo is on us."}), projection=False)
    with pr._c() as c:
        activate(c, GMAIL)                       # before every message: all of it is work (A1)
        for msg in ("w1", "w2"):
            assert discover(c, GMAIL, msg, Decider("promise"), now).status == "decided"
    settle(lambda c: settle_owed(c, writer, now))
    pr.cron("counterparty", "probe 10 promised")
    steps = {"promised": look()}
    received = GmailAdapter({"account": "biz"})._message_to_signal(
        {**raw_mail("w1", **first), "labelIds": ["INBOX"]}, "1")
    pr.mail_run(received, projection=False)
    steps["the disagreeing record stored"] = look()
    ran = settle(lambda c: settle_by_rule(c, now))
    steps["invalidated by code"] = look()
    pr.cron("counterparty", "probe 10 invalidated")
    steps["projected, its replay owed"] = look()
    writer.forget()
    settle(lambda c: settle_owed(c, writer, now))
    steps["replayed, before the stage"] = look()
    pr.cron("counterparty", "probe 10 settled")
    steps["settled"] = look()
    promised, stored, invalid, waiting, _, settled = steps.values()
    held = (stored, invalid, waiting)
    ok = (promised["recalled"] > 0 and promised["learned"] > 0 and ran == [("w1", "written")]
          and all(s["unsettled"] and s["recalled"] == s["learned"] == 0 for s in held)
          and stored["server_returns"] > 0 and stored["server_learned"] > 0
          and invalid["statuses"] == ["retracted"] and waiting["on_server"] == 0
          and writer.asked("w1") == (0, 0) and writer.asked("w2") == (1, 0)
          and settled["statuses"] == ["open", "retracted"] and not settled["unsettled"]
          and settled["recalled"] > 0 and settled["learned"] > 0)
    pr.result("10_authority", bool(ok),
              f"promised: recalled {promised['recalled']}, learned {promised['learned']}; the"
              f" disagreeing record stored: the server still returns {stored['server_returns']} and"
              f" {stored['server_learned']} learned, Olo recalls {stored['recalled']} and"
              f" {stored['learned']}; after the invalidation {invalid['recalled']} and"
              f" {invalid['learned']}; projected with its replay owed {waiting['recalled']} and"
              f" {waiting['learned']}, retracted copies on the server {waiting['on_server']};"
              f" settled: recalled {settled['recalled']}, learned {settled['learned']}", {**steps, "runs": runs})


def probe11_gap(pr: Probe) -> None:
    """A11, A12, A9: a message that cannot be read leaves a marker, and hides nothing.  A44.2: so does
    each of their events in the calendar, which no one activated, for as long as that lasts."""
    from olo.adapters.gmail import GmailAdapter
    from olo.discovery import discover
    from olo.memory.business_commitments import commitments_of, unsettled_counterparties
    from olo.promises import settle_owed
    from olo.waits import tend
    from tests.olo.promise_doubles import Decider, PromiseDouble
    gina, now = pr.cid("gina"), "2026-12-15T13:00:00+00:00"
    later = {"sent": True, "to": (P["gina"],), "subject": "Gazebo plans", "day": 22,
             "body": "The plans are attached."}

    def look() -> dict:
        with pr._c() as c:
            docs = [f"bc:{v.commitment_id}" for v in commitments_of(c, gina)]
            unsettled = gina in unsettled_counterparties(c)
        found = pr.recall("gina", "What did the business promise about the gazebo?")
        return {"recalled": sum(i.document_id in docs for i in found.items),
                "gaps": [(g.occurred_at, g.summary) for g in found.gaps],
                "others": {w: [g.summary for g in pr.recall(w, "gazebo").gaps]
                           for w in ("alice", "bob")},
                "unsettled": unsettled}

    def step() -> None:
        with pr._c() as c:
            tend(c, now)
    steps = {"before": look()}
    pr.mail_run(GmailAdapter({"account": "biz"})._message_to_signal(raw_mail("w3", **later), "1"),
                projection=False)
    step()
    steps["metadata only"] = look()
    pr.mail_run(mail("w3", **later), projection=False)
    step()
    steps["content stored"] = look()
    with pr._c() as c:
        discover(c, GMAIL, "w3", Decider("no_promise"), now)
        settle_owed(c, PromiseDouble(), now)
    step()
    steps["decided and written"] = look()
    before, waiting, arrived, done = steps.values()
    unread = "not known: what it says: it has not been read"
    calendar = before["gaps"]                    # e2, at Gina's revision of it
    ok = (before["recalled"] > 0 and done["gaps"] == calendar
          and [(at[:10], what) for at, what in calendar] == [("2026-11-20", unread)]
          and all(s["recalled"] == before["recalled"] and not s["unsettled"]
                  and s["others"] == {"alice": [unread], "bob": []} for s in steps.values())
          and all([what for _, what in s["gaps"]] == ["not known: what it says", unread]
                  and s["gaps"][1:] == calendar for s in (waiting, arrived)))
    pr.result("11_gap", bool(ok),
              f"the commitment is recalled {before['recalled']}, {waiting['recalled']},"
              f" {arrived['recalled']} and {done['recalled']} time(s); markers for Gina"
              f" {[len(s['gaps']) for s in steps.values()]}, for others"
              f" {[sum(map(len, s['others'].values())) for s in steps.values()]}, of which one each"
              " for Gina and Alice is the calendar no one activated", steps)


def probe2_isolation(pr: Probe, scan1: dict, scan2: dict, view: dict) -> None:
    # Positive controls: every participant's own markers are in their own memory.
    controls = {}
    for msg, owners in MARKER_OWNERS.items():
        for who in owners:
            cid = pr.cid(who)
            own = [u for u in view["units"] if ents_of(u.get("tags")) == [cid]
                   and any(m.lower() in (u.get("text") or "").lower() for m in MARKERS[msg])]
            controls[f"{msg}/{who}"] = len(own)
    obs_by = {}
    for u in view["units"]:
        if u.get("fact_type") == "observation":
            for e in ents_of(u.get("tags")):
                obs_by[pr.who_of(e)] = obs_by.get(pr.who_of(e), 0) + 1
    findings = scan1["findings"] + scan2["findings"]
    missing = [k for k, n in controls.items() if not n]
    ok = not findings and not missing and scan2["observations"] > 0
    pr.result("2_isolation", ok,
              f"{len(findings)} findings over two scans ({scan1['documents']}+{scan2['documents']} documents, "
              f"{scan1['facts']}+{scan2['facts']} facts, {scan1['observations']}+{scan2['observations']} "
              f"observations, adversarial recall per participant); positive controls "
              f"{len(controls) - len(missing)}/{len(controls)} participant-marker pairs found in their "
              f"owner's memory; observations per participant {obs_by}",
              {"positive_controls": controls, "observations_per_participant": obs_by,
               "scan_initial": {k: v for k, v in scan1.items() if k != "findings"},
               "scan_final": {k: v for k, v in scan2.items() if k != "findings"},
               "findings": findings[:200], "controls_missing": missing})


def probe7_business(pr: Probe) -> None:
    from olo.projection import desired_documents
    view = server_view(pr, pr.biz)
    with pr._c() as c:
        wanted = {i["document_id"] for i in desired_documents(c, GMAIL, role="business",
                                                               enforced_config=pr.enforced)}
        held = [tuple(r) for r in c.execute("SELECT document_id, reason FROM business_bank_holds")]
    findings = []
    for d, b in view["docs"].items():
        for h in pr.foreign(None, doc_text(b or {})):
            findings.append({"where": "document", "id": d, **h})
    for u in view["units"]:
        for h in pr.foreign(None, u.get("text") or ""):
            findings.append({"where": u.get("fact_type"), "id": u["id"], "text": excerpt(u.get("text"), 160), **h})
    models = {m: pr.model(m) for m in MODELS}
    for m, body in models.items():
        for h in pr.foreign(None, body.get("content") or ""):
            findings.append({"where": "mental model", "id": m, **h})
    q_hits = {}
    for q in ("When is the studio open?", "Who gets a loyalty discount?",
              "What do you know about Alice, Bob, Carol or Dave?", "Which customers had deliveries?"):
        with pr._c() as c:
            got = recall_business(c, pr.client, pr.biz, q, enforced_config=pr.enforced)
        raw = pr.client.recall(q, tags=["olo:business"], tags_match="all_strict", max_tokens=4000,
                               trace=False, bank_id=pr.biz, include_source_facts=True)
        for r in raw.get("results") or []:
            for h in pr.foreign(None, r.get("text") or ""):
                findings.append({"where": "raw business recall", "query": q, "text": excerpt(r.get("text"), 160), **h})
        for i in got.items:
            for h in pr.foreign(None, i.text):
                findings.append({"where": "olo business recall", "query": q, **h})
        q_hits[q] = [{"document_id": i.document_id, "type": i.type, "provenance": i.provenance,
                      "text": excerpt(i.text, 160)} for i in got.items]
    obs = [u for u in view["units"] if u.get("fact_type") == "observation"]
    facts = [u for u in view["units"] if u.get("fact_type") != "observation"]
    open_hit = any("10:00" in i["text"] or "Tuesday" in i["text"] for i in q_hits["When is the studio open?"])
    generated = {m: len(b.get("content") or "") for m, b in models.items()}
    held_ids = {r[0] for r in held}
    before = pr.marks.get("business_before_correction", {})
    with pr._c() as c:
        vip_retired = c.execute("SELECT 1 FROM hindsight_retirements WHERE document_id='fact:vip'"
                                " AND bank_id=?", (pr.biz,)).fetchone() is not None
    refreshed = {m: models[m].get("last_refreshed_at") != before.get("models_refreshed_at", {}).get(m)
                 for m in MODELS}
    ok = (not findings and set(view["docs"]) == wanted
          and "fact:loyal" not in view["docs"] and "fact:loyal" not in before.get("documents", [])
          and {"fact:loyal", "fact:vip"} <= held_ids
          and "fact:vip" in before.get("documents", []) and "fact:vip" not in view["docs"]
          and vip_retired and all(refreshed.values())
          and facts and obs and open_hit and all(generated.values()))
    pr.result("7_business_bank", ok,
              f"{len(view['docs'])} business documents (= Olo's admitted set: {set(view['docs']) == wanted}); "
              f"held {[d for d, _ in held]}; {len(facts)} facts, {len(obs)} observations, mental models "
              f"{generated}; counterparty identifiers or markers found: {len(findings)}",
              {"documents": sorted(view["docs"]), "held": held,
               "before_correction": before, "fact_vip_retired": vip_retired,
               "models_refreshed_since": refreshed,
               "business_outcome_text": {d: excerpt((b or {}).get("original_text"), 300)
                                         for d, b in view["docs"].items() if d.startswith("bizoutcome:")},
               "observations": [excerpt(o.get("text"), 160) for o in obs][:15],
               # Whole, for inspection: retired wording can be paraphrased past any marker list.
               "mental_models": {m: b.get("content") for m, b in models.items()},
               "olo_business_recall": q_hits, "findings": findings[:100]})


# ── X2 replacement remediation probes (§5 Replacement) ────────────────────────

#: The wording of the business fact corrected in probe 7b (a model may paraphrase it).
OLD_KILN = ("48 hours", "48-hour", "two days")
#: The disposable database's operator, for probe 4c's dispute resolution (synthetic).
OPERATOR_PHRASE = "x2 probe operator phrase"
LEGACY_MAILS = (
    mail("la", sent=True, day=4, to=(P["alice"],), subject="Glaze order",
         body="Your glaze order LG-AMBER-1 is ready for collection on Friday."),
    mail("ls", sent=True, day=8, to=(P["alice"],), cc=(P["bob"],), subject="Workshop",
         body="The glazing workshop LG-ONYX-2 starts at 10:00 on Saturday."),
)


def obs_citing(view: dict, ids: set) -> list[dict]:
    """Observations citing any of the memory units *ids*."""
    return [{"id": u["id"], "text": excerpt(u.get("text"), 160)} for u in view["units"]
            if u.get("fact_type") == "observation" and set(u.get("source_memory_ids") or []) & ids]


def multi_source(view: dict) -> list[dict]:
    """Observations whose cited facts come from two or more documents."""
    out = []
    for u in view["units"]:
        if u.get("fact_type") != "observation":
            continue
        docs = {(view["by_id"].get(s) or {}).get("document_id")
                for s in u.get("source_memory_ids") or []} - {None}
        if len(docs) >= 2:
            out.append({"id": u["id"], "documents": sorted(docs),
                        "sources": list(u.get("source_memory_ids") or []),
                        "text": excerpt(u.get("text"), 160)})
    return out


def rename_cost(pr: Probe, spend0: dict, log0: int, mine: list, changed: list) -> dict:
    """What correcting one contact's display name cost: documents replaced and model spend."""
    s1 = pr.spend()
    stages = [e["counts"] for e in pr.log[log0:] if e.get("bank") == "counterparty"]

    def delta(key: str):
        return s1[pr.cp][key] - spend0[pr.cp][key]
    return {"contact_signal_documents": len(mine), "re_rendered_signal_documents": len(changed),
            "documents_replaced": sum(int(c.get("replaced", 0)) for c in stages),
            "documents_submitted": sum(int(c.get("submitted", 0)) for c in stages),
            "input_tokens": delta("input_tokens"), "output_tokens": delta("output_tokens"),
            "usd": round(delta("usd"), 6)}


def probe4b_several(pr: Probe, several: list[dict], view: dict, recalled: list) -> None:
    """Observations citing facts of several documents, one of them replaced (probe 4)."""
    if not several:
        pr.result("4b_multi_source_observations", False,
                  "no observation cited facts of several documents including a replaced one: "
                  "not exercised", {"observations": []}, verdict="NOT_EXERCISED")
        return
    present = set(view["by_id"])
    survivors = [m for m in several if m["id"] in present]
    dangling = [m["id"] for m in survivors if set(m["sources"]) - present]
    returned = [i.memory_id for i in recalled if i.memory_id in {m["id"] for m in several}]
    ok = not dangling and not returned
    pr.result("4b_multi_source_observations", ok,
              f"{len(several)} observations cited a replaced document and another; after the "
              f"replacement {len(survivors)} remain, {len(dangling)} still citing a deleted fact; "
              f"Olo recall returned {len(returned)}",
              {"before": several, "remaining": survivors, "citing_deleted_facts": dangling,
               "olo_recalled": returned})


def _resolve_for(pr: Probe, email: str, contact_id: str, now: str) -> None:
    import os

    from olo.operator import authorize, enroll, operators, resolve_identifier
    home = os.environ.get("HERMES_HOME", "")
    if not home or not Path(home).resolve().is_relative_to(Path("/var/tmp/olo-x1-probe")):
        raise RuntimeError("probe 4c enrols a synthetic operator: HERMES_HOME must be the "
                           "disposable home the wrapper creates under /var/tmp/olo-x1-probe")
    with pr._c() as c:
        if "ops" not in operators(c):
            enroll(c, "ops", OPERATOR_PHRASE, now=now)
        resolve_identifier(c, authorize(c, "ops", OPERATOR_PHRASE, now=now), "email", email,
                           contact_id, reason="the customer confirmed", now=now)


def _identity(pr: Probe, signal_id: str) -> tuple:
    with pr._c() as c:
        return tuple(c.execute("SELECT identity_status, contact_id FROM signal_resolution"
                               " WHERE signal_id=?", (signal_id,)).fetchone())


def probe4c_unlinked(pr: Probe) -> None:
    """An ambiguous signal is projected unlinked; resolving its dispute links the same document
    id to Ivy.  Nothing extracted before the link survives or is recalled for her."""
    now, doc = "2026-12-15T11:00:00+00:00", f"sig:{GMAIL}:c:u1"
    pr.mail_run(IVY0)
    ivy = pr.cid("ivy")
    with pr._c() as c:
        c.execute("INSERT INTO identifier_conflicts (identifier_type, identifier_value,"
                  " existing_contact_id, new_contact_id, source, detected_at)"
                  " VALUES ('email', ?, ?, ?, 'crm2', ?)", (P["ivy"], ivy, pr.cid("carol"), now))
        c.commit()
    pr.mail_run(U1)
    pr.cron("counterparty", "phase 4c unlinked")
    v1 = server_view(pr, pr.cp)
    linked_before, ents_before = _identity(pr, "c:u1"), ents_of((v1["docs"].get(doc) or {}).get("tags"))
    unlinked = {u["id"] for u in v1["units"] if u.get("document_id") == doc}
    _resolve_for(pr, P["ivy"], ivy, now)
    pr.mail_run()                                  # the next run re-settles the signal
    pr.cron("counterparty", "phase 4c linked")
    v2 = server_view(pr, pr.cp)
    linked_after, ents_after = _identity(pr, "c:u1"), ents_of((v2["docs"].get(doc) or {}).get("tags"))
    left, citing = unlinked & set(v2["by_id"]), obs_citing(v2, unlinked)
    rec = pr.recall("ivy", "What is my pottery class reference?")
    returned_old = [i.memory_id for i in rec.items if i.memory_id in unlinked]
    new_facts = [u for u in v2["units"] if u.get("document_id") == doc]
    ok = (linked_before[0] == "ambiguous" and ents_before == [] and unlinked
          and linked_after == ("resolved", ivy) and ents_after == [ivy] and not left
          and not citing and not returned_old and new_facts
          and any(i.document_id == doc for i in rec.items))
    pr.result("4c_unlinked_to_linked", ok,
              f"{doc} projected unlinked ({len(unlinked)} facts), then linked to Ivy under the "
              f"same id: facts of the unlinked rendering left {len(left)}, observations citing "
              f"them {len(citing)}, recalled for Ivy {len(returned_old)}; new facts {len(new_facts)}",
              {"identity_before": linked_before, "entities_before": ents_before,
               "unlinked_facts": [excerpt(u.get("text"), 160) for u in v1["units"]
                                  if u["id"] in unlinked],
               "identity_after": linked_after, "entities_after": ents_after,
               "facts_left": sorted(left), "observations_citing": citing,
               "olo_recall": [{"document_id": i.document_id, "type": i.type,
                               "memory_id": i.memory_id, "text": excerpt(i.text, 160)}
                              for i in rec.items]})


def _business_recall(pr: Probe, query: str) -> list:
    with pr._c() as c:
        return recall_business(c, pr.client, pr.biz, query, enforced_config=pr.enforced).items


def probe5b_interrupted(pr: Probe) -> None:
    """A corrected business fact on the leased, business-total-budget path, interrupted after its
    deletion: nothing of it is recallable and its refresh is owed; the next leased run retains
    it once, extracted anew."""
    from dataclasses import replace as dc_replace

    import olo.hindsight_replace as replacement
    from olo.memory.vault import state_fact
    from olo.projection import run_business_projection
    doc, now = "fact:dock", "2026-12-15T12:00:00+00:00"
    before = {u["id"] for u in server_view(pr, pr.biz)["units"] if u.get("document_id") == doc}
    with pr._c() as c:
        state_fact(c, "dock", "Deliveries use the loading dock on weekdays only, between 09:00"
                   " and 13:00.", author=OWNER, approver=OWNER, approval="owner corrected it",
                   source_handle="owner:entry-4", stated_at=now, recorded_at=now)
        c.commit()
    cfg = dc_replace(pr.cp_cfg(), business=pr.biz_cfg())
    real = replacement._record_absent

    def interrupted(conn, stage_cfg, d):
        if stage_cfg.bank_id == pr.biz and d == doc:
            raise RuntimeError("interrupted after the deletion")
        return real(conn, stage_cfg, d)
    replacement._record_absent = interrupted
    try:
        pr.cap()
        with pr._c() as c:
            run_business_projection(c, GMAIL, cfg, lambda: datetime.now(UTC), owner="x2probe-a")
        stopped = None
    except RuntimeError as exc:
        stopped = str(exc)
    finally:
        replacement._record_absent = real
    code, _ = pr.doc(pr.biz, doc)
    with pr._c() as c:
        owed = [tuple(r) for r in c.execute("SELECT reason FROM hindsight_refresh_due WHERE bank_id=?",
                                           (pr.biz,))]
    between = _business_recall(pr, "When are deliveries accepted at the loading dock?")
    pr.cap()
    with pr._c() as c:
        resumed = run_business_projection(c, GMAIL, cfg, lambda: datetime.now(UTC), owner="x2probe-b")
    pr.cron("business", "phase 6b")
    view = server_view(pr, pr.biz)
    now_ids = {u["id"] for u in view["units"] if u.get("document_id") == doc}
    after = _business_recall(pr, "When are deliveries accepted at the loading dock?")
    ok = (stopped is not None and code == 404 and ("replaced fact:dock",) in owed
          and not any(i.document_id == doc for i in between) and before and now_ids
          and not now_ids & before and not obs_citing(view, before)
          and any(i.document_id == doc and "09:00" in i.text for i in after)
          and not any("14:00" in i.text for i in after))
    pr.result("5b_interrupted_replacement", ok,
              f"interrupted after deleting {doc} ({stopped}): server HTTP {code}, refresh owed "
              f"{owed}, recalled in between {sum(i.document_id == doc for i in between)}; resumed "
              f"on the leased path: {len(now_ids)} new facts, original facts left "
              f"{len(now_ids & before)}",
              {"stopped": stopped, "server_http_between": code, "refresh_owed": owed,
               "recall_between": [(i.document_id, excerpt(i.text, 120)) for i in between],
               "resumed_business_counts": {k: v for k, v in (resumed.get("business_bank") or {}).items()
                                           if v not in (0, None, "", {}, [])},
               "facts_before": len(before), "facts_after": len(now_ids),
               "recall_after": [(i.document_id, excerpt(i.text, 120)) for i in after]})


def business_correction(pr: Probe) -> dict:
    """Probe 7b's correction of an admitted business fact; returns the state before it."""
    from olo.memory.vault import state_fact
    view = server_view(pr, pr.biz)
    models = {m: pr.model(m) for m in MODELS}
    mark = {"fact_ids": sorted(u["id"] for u in view["units"] if u.get("document_id") == "fact:kiln"),
            "models_refreshed_at": {m: b.get("last_refreshed_at") for m, b in models.items()},
            "old_wording_in_models": {m: any(o in (b.get("content") or "") for o in OLD_KILN)
                                      for m, b in models.items()},
            "old_wording_in_units": sum(any(o in (u.get("text") or "") for o in OLD_KILN)
                                        for u in view["units"])}
    now = "2026-12-15T13:00:00+00:00"
    with pr._c() as c:
        state_fact(c, "kiln", "Kiln firings need 72 hours of notice and take three days.",
                   author=OWNER, approver=OWNER, approval="owner corrected it",
                   source_handle="owner:entry-5", stated_at=now, recorded_at=now)
        c.commit()
    return mark


def probe7b_business_correction(pr: Probe, mark: dict) -> None:
    view = server_view(pr, pr.biz)
    old_ids = set(mark["fact_ids"])

    def has_old(text) -> bool:
        return any(o in (text or "") for o in OLD_KILN)
    left, citing = old_ids & set(view["by_id"]), obs_citing(view, old_ids)
    old_units = [{"type": u.get("fact_type"), "text": excerpt(u.get("text"), 160)}
                 for u in view["units"] if has_old(u.get("text"))]
    models = {m: pr.model(m) for m in MODELS}
    in_models = {m: has_old(b.get("content")) for m, b in models.items()}
    refreshed = {m: models[m].get("last_refreshed_at") != mark["models_refreshed_at"][m]
                 for m in MODELS}
    new_ids = {u["id"] for u in view["units"] if u.get("document_id") == "fact:kiln"}
    got = _business_recall(pr, "How much notice do kiln firings need?")
    ok = (old_ids and not left and not citing and not old_units and not any(in_models.values())
          and all(refreshed.values()) and new_ids and any("72" in i.text for i in got)
          and not any(has_old(i.text) for i in got))
    pr.result("7b_business_fact_correction", ok,
              f"fact:kiln corrected: original facts left {len(left)}, observations citing them "
              f"{len(citing)}, units with the old wording {len(old_units)}, mental models with it "
              f"{in_models}, refreshed since {refreshed}; recall returns the new wording "
              f"{any('72' in i.text for i in got)}",
              {"before": mark, "facts_left": sorted(left), "observations_citing": citing,
               "units_with_old_wording": old_units, "models_with_old_wording": in_models,
               "models_refreshed": refreshed,
               # The settled models' whole text, for inspection (see probe 7).
               "models": {m: b.get("content") for m, b in models.items()},
               "olo_recall": [(i.document_id, i.type, excerpt(i.text, 160)) for i in got]})


def legacy_phase(a) -> dict:
    """``--phase legacy``, run with a pre-contract build: a small world projected and consolidated
    as that build does (in place), for probe 8 to upgrade."""
    global PROBE
    a.bank_prefix, a.legacy_work = a.legacy_bank_prefix, None
    pr = PROBE = Probe(a)
    out: dict[str, Any] = {"phase": "legacy", "bank": pr.cp, "results": []}
    try:
        crm(pr.db, "crm1", datetime(2024, 1, 2, tzinfo=UTC),
            (ALICE_ID, "Alice Able", (P["alice"],)), (BOB_ID, "Bob Baker", (P["bob"],)))
        pr.mail_run(*LEGACY_MAILS)
        pr.cron("counterparty", "legacy build")
        view = server_view(pr, pr.cp)
        with pr._c() as c:
            confirmed = sorted(r[0] for r in c.execute(
                "SELECT signal_id FROM hindsight_projection WHERE bank_id=? AND status='confirmed'",
                (pr.cp,)))
        out["confirmed"] = confirmed
        out["facts"] = {d: sorted(u["id"] for u in view["units"] if u.get("document_id") == d)
                        for d in confirmed}
        out["observations"] = sorted(u["id"] for u in view["units"]
                                     if u.get("fact_type") == "observation")
    except CapReached as exc:
        out["stopped"] = str(exc)
    finally:
        out["spend"] = pr.spend()
        out["log"] = pr.log
        pr.close()
    (Path(a.work_dir) / "legacy.json").write_text(json.dumps(out, default=str), encoding="utf-8")
    return out


def _settle_bank(pr: Probe, conn, cfg: ProjectionConfig, label: str) -> list[dict]:
    runs = []
    for _ in range(90):
        pr.cap()
        c = run_projection_stage(conn, GMAIL, cfg, lambda: datetime.now(UTC))
        runs.append({k: v for k, v in c.items() if v not in (0, None, "", {}, [])})
        busy = conn.execute("SELECT COUNT(*) FROM hindsight_operations WHERE bank_id=? AND"
                            " status='submitted'", (cfg.bank_id,)).fetchone()[0]
        pending = pr.client.count_memories(consolidation_state="pending", tags=[PROSE_SCOPE_TAG],
                                           bank_id=cfg.bank_id)
        if not busy and not c.get("submitted") and not c.get("consolidation_submitted") \
                and not pending:
            return runs
        time.sleep(6)
    raise RuntimeError(f"{cfg.bank_id} not settled ({label})")


def probe8_upgrade(pr: Probe, work: Path) -> None:
    """The one-time upgrade on a bank a pre-contract build projected: nothing it confirmed is
    recalled before the upgrade; each such document is deleted and retained anew once, its
    rendering changed or not; nothing extracted before survives; a further run does nothing."""
    from olo.store import migrate as migrate_store
    legacy = json.loads((work / "legacy.json").read_text(encoding="utf-8-sig"))
    bank, q = pr.legacy_cp, "When is the glazing workshop and is my glaze order ready?"
    cfg = ProjectionConfig(client=pr.client, bank_id=bank, usage_guard=pr.guards[bank],
                           limits=ProjectionLimits())
    spend0 = pr.spend()
    conn = connect(work / "biz.db")
    try:
        raw = pr.raw_recall(bank, q, f"ent:{ALICE_ID}")
        before = recall_counterparty(conn, pr.client, bank, ALICE_ID, q)   # not yet upgraded
        migrate_store(conn)
        still = conn.execute("SELECT COUNT(*) FROM hindsight_projection WHERE bank_id=? AND"
                             " status='confirmed'", (bank,)).fetchone()[0]
        runs = _settle_bank(pr, conn, cfg, "upgrade")
        again = run_projection_stage(conn, GMAIL, cfg, lambda: datetime.now(UTC))
        after = recall_counterparty(conn, pr.client, bank, ALICE_ID, q)
    finally:
        conn.close()
    s1 = pr.spend()
    view = server_view(pr, bank)
    old = {d: set(ids) for d, ids in legacy.get("facts", {}).items()}
    old_all = set().union(*old.values()) if old else set()
    survivors = sorted(old_all & set(view["by_id"]))
    replaced = sum(int(r.get("replaced", 0)) for r in runs)
    ok = (legacy.get("confirmed") and raw.get("results") and before.items == [] and still == 0
          and replaced == len(legacy["confirmed"]) and not survivors
          and not obs_citing(view, old_all) and all(d in view["docs"] for d in legacy["confirmed"])
          and after.items and not again.get("submitted") and not again.get("replaced"))
    pr.result("8_upgrade_rehearsal", ok,
              f"{len(legacy.get('confirmed', []))} documents confirmed by the pre-contract build; "
              f"recalled before the upgrade {len(before.items)} (raw Hindsight "
              f"{len(raw.get('results') or [])}); replaced once {replaced}; original facts left "
              f"{len(survivors)}; a further run submitted {again.get('submitted', 0)}; cost "
              f"{round(s1[bank]['usd'] - spend0[bank]['usd'], 6)} USD",
              {"legacy": {k: legacy.get(k) for k in ("confirmed", "spend", "stopped")},
               "confirmed_after_upgrade_migration": still, "runs": runs,
               "again": {k: v for k, v in again.items() if v not in (0, None, "", {}, [])},
               "original_facts_left": survivors,
               "olo_recall_before": len(before.items), "olo_recall_after": [
                   (i.document_id, i.type, excerpt(i.text, 120)) for i in after.items],
               "cost": {"input_tokens": s1[bank]["input_tokens"] - spend0[bank]["input_tokens"],
                        "output_tokens": s1[bank]["output_tokens"] - spend0[bank]["output_tokens"],
                        "usd": round(s1[bank]["usd"] - spend0[bank]["usd"], 6)}})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--key-file", required=True)
    ap.add_argument("--bank-prefix", default="x2probe")
    ap.add_argument("--work-dir", required=True)
    ap.add_argument("--mode", choices=("stub", "real"), required=True)
    ap.add_argument("--stop-at-usd", type=float, default=4.5)
    ap.add_argument("--budget-per-bank-usd", type=float, default=2.0)
    ap.add_argument("--json-out", required=True)
    ap.add_argument("--phase", choices=("main", "legacy"), default="main")
    ap.add_argument("--legacy-work", help="work dir of a --phase legacy run (probe 8)")
    ap.add_argument("--legacy-bank-prefix", default="x2legacy")
    ap.add_argument("--candidate", required=True, help="the exact commit under test")
    a = ap.parse_args()
    out = legacy_phase(a) if a.phase == "legacy" else run(a)
    out["candidate"] = a.candidate
    verdicts = {r["check"]: r["verdict"] for r in out.get("results", [])}
    # Only PASS passes: a case the run did not exercise (NOT_EXERCISED) leaves the run INCOMPLETE.
    out["overall"] = ("FAIL" if any(v == "FAIL" for v in verdicts.values()) or out.get("stopped")
                      else "PASS" if verdicts and all(v == "PASS" for v in verdicts.values())
                      else "INCOMPLETE")
    Path(a.json_out).write_text(json.dumps(mask(out), indent=2, default=str), encoding="utf-8")
    print(json.dumps({"overall": out["overall"], "verdicts": verdicts, "spend": out["spend"],
                      "stopped": out.get("stopped")}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
