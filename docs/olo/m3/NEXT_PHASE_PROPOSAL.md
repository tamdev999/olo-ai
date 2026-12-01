# Proposed next phase: M4, authoritative memory under real conditions

**A proposal.** Status 2026-12-01: M3 is closed (`M3_ACCEPTANCE_STATUS.md`) and M4 has begun with the business-agent execution boundary: the restricted business profile (`docs/olo/HERMES_PROFILE.md`, which also puts `olo_customer_context` one step from the question, WP1's agent-completion item, not yet shown live) and the action-boundary design (`docs/olo/m4/ACTION_BOUNDARY.md`). No benchmark, holdout or integration work has begun.

**Inputs:**
- the M3 acceptance status (`M3_ACCEPTANCE_STATUS.md`);
- the hostile audit at `8a0feac0` and its defect register;
- M3's unfinished plan steps:
  - **S6:** measure single-pass versus two-pass Hindsight scopes;
  - **S7:** run P1 acceptance three times through the production pipeline, then the strict Linux gate;
  - **S8:** re-freeze the benchmark's retained inputs as a new version.

## Why one coordinated phase

M3 proved the pipeline works end to end on real providers: ingestion, ledger, projection, the customer-context tool, and a real agent turn. It has not proven three things:

1. **The memory is right over time.** No run is longer than two hours, and Hindsight never grew past a test bank.
2. **The numbers mean anything.** Every retrieval and extraction figure is a development-set number. The holdout has never been run.
3. **The agent can be trusted beyond reading.**

S6–S8 address measurement only, and they predate the production path that now exists. M4 reframes them on that path and adds the missing operational evidence. Only then does it take a first, tightly authorized step beyond read-only context.

## Work packages (priority order)

### WP1 (P0): One authoritative read contract for every agent path

**Goal:** every Hermes-facing read of business memory returns ledger-authoritative current state, with Hindsight only as labelled background. No path reaches raw memory.

**Scope:**
- **Close the audit's bypasses (D3):**
  - the catalog `hindsight` memory provider and its per-turn capture;
  - `hindsight-curator` and `hermes-memory-ui`;
  - tenant `reflect` and `recall`;
  - unscoped client recall.

  Enforce this with a boundary check: a test or lint that fails on a new bypass, not only documentation.
- **Supersession fidelity:** after a replay, a resync (expired cursor or 410), a reorder or a bank rebuild, the Hindsight documents for a commitment still say only what the ledger says now. Stale observations stay `no_longer_true`.
- **S6, reframed:** measure single-pass versus two-pass scopes on **production-built items** (`build_hindsight_items(production=True)` via the real worker), scored on answer content, not signal presence.
- **Agent completion.** Workstream C needed three discovery steps before the call and ended on the iteration limit. Make `olo_customer_context` reachable in one step for a business profile, by the narrowest means the core rules allow. That is a session-scoped surface or a skill, not a new core tool.

**Acceptance:**
- the boundary check is red on a planted bypass;
- supersession contract tests cover replay, resync, reorder and rebuild;
- the S6 result is recorded with a pre-registered metric;
- a live repeat of Workstream C (approved separately) completes **normally** in at least 4 of 5 turns, with every answer ledger-correct.

**Depends on:** nothing. It is the base for WP3 and WP5.

### WP2 (P1): Independently valid production-path measurement

**Goal:** a number someone else could trust.

**Scope:**
- **S8, reframed:** a new corpus and labels built through the production path (real worker, ledger, production items).
  - A separate labeller writes the labels **before** any system output is seen.
  - Scoring is on answer content.
  - The corpus fingerprint is **enforced**, a hard failure on mismatch (open in the compliance matrix).
- **Pre-registration:** metrics, thresholds and the analysis are committed before the first scored run.
- **One frozen holdout, consumed once.**
- **The v3.1 holdout stays untouched.** It is `FROZEN_PENDING_REVIEW` and outside this phase unless its review completes separately.
- **S7, reframed:** P1 acceptance three times through the production pipeline, then the strict gate on **native Linux**, not WSL.

**Acceptance:**
- the pre-registration commit precedes the run commit;
- per-question evidence is preserved with hashes;
- the holdout manifest records exactly one consumption;
- the results are reported with confidence intervals, and the development-set figures are kept separate.

**Depends on:** WP1's production item builder and read contract. It needs a native Linux host.

### WP3 (P0): Identity ambiguity and cross-customer isolation

**Goal:** never attribute one customer's commitment to another, and never guess.

**Scope:**
- **Real-world identity shapes:**
  - Gmail dot and plus aliases;
  - shared and role mailboxes;
  - forwarded and CC'd third parties;
  - same-name contacts;
  - a customer writing from two addresses;
  - auto-created contacts (audit D13).
- **The operator queue under load:** review latency, and a backlog that doesn't block healthy customers.
- **Isolation:**
  - an adversarial cross-customer suite at the ledger, the projection and the tool;
  - **two businesses on one host**, with separate profiles, banks and tenants, which is the first multi-business evidence.

**Acceptance:**
- every adversarial case lands in `awaiting_operator` or resolves correctly, with 0 cross-customer leaks;
- a live two-business run on the test identities (after Workstream A) shows no cross-tenant read;
- E3 for each business returns only its own customers.

**Depends on:** Workstream A (genuine identities). It is independent of WP2.

### WP4 (P1): Long-term Hindsight growth, recovery and cost

**Goal:** evidence for weeks, not hours.

**Scope:**
- **A native Linux soak:** at least 14 days of unattended operation with real ingestion and bounded extraction. It measures:
  - bank growth;
  - consolidation and retain cost per day against a cap;
  - recall latency over time;
  - the usage guard against Hindsight's trace retention (D11).
- **Recovery drills:**
  - **E5:** reboot, on a host where it is safe;
  - **E6:** OAuth revocation, then re-consent;
  - bank loss rebuilt from the ledger;
  - pg0 crash, and a restore from backup.

  Each records time to recover and what was lost.
- **The OAuth decision.** Testing-mode refresh tokens expire after 7 days, so a 14-day soak needs one of:
  - a published client (Gmail read scopes are restricted and need Google verification, and possibly a security assessment);
  - a Workspace-internal app;
  - a documented weekly re-consent.

  The phase records which, and why.

**Acceptance:**
- 14 days with no unexplained missed or failed fire;
- the daily cost stays under the cap throughout;
- every drill passes with its recovery time recorded;
- growth and latency curves are preserved.

**Depends on:** a native Linux host and the OAuth decision. It is independent of WP2 and WP3.

### WP5 (P2, after WP1 and WP3): From read-only context to authorized workflows

**Goal:** the first business action Hermes can *propose*, never take alone.

**Scope:**
- **One workflow:** draft a reply that confirms or declines a customer's pending change request.
- **Hermes proposes:** it writes a draft into an approval queue, and nothing is sent.
- **The operator approves or rejects,** with a recorded reason.
- **Execution:**
  - runs under a separate, minimal write-scoped credential that agent tools cannot read;
  - is idempotent;
  - is bound to the ledger version the proposal was based on, so a superseded proposal is refused.
- **Audit:** a full, append-only trail.

**Acceptance:**
- **no execution path without an approval record** (a boundary test);
- a stale-version proposal is refused;
- a replayed approval executes once;
- a live run on the test business (separately approved) shows propose → approve → one sent reply → ledger updated by the normal ingestion of that reply.

**Depends on:** WP1, WP3, and a decision on write scopes.

## Sequencing

| Step | Work |
|---|---|
| Prerequisites | Workstream A executed; a native Linux host; the OAuth publishing decision |
| First, in parallel | WP1 and WP3 |
| Then | WP2 and WP4, once the native host exists |
| Last | WP5 |

The phase is done when the five acceptance sets hold. Each live step needs its own approval, as in M3.

**Not in this phase:** new source integrations (Outlook as a connected source, messaging channels), autonomous sending, multi-host deployment, and any customer-facing use.
