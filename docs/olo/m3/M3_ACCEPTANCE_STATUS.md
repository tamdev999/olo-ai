# M3 acceptance status (final closeout, 2026-12-01)

Branch `olo/m3-hindsight-memory`. This document is the authoritative summary of M3 acceptance. Detail stays in the per-run documents and evidence archives it cites. The 2026-11-28 version of this summary is in Git history (`7fb89bf`). Historical run reports (`M3_FINAL_ACCEPTANCE_READINESS.md`, `GOOGLE_MODE_A_REMEDIATION.md`, `GOOGLE_MODE_B_PLAN.md`, the S5 reports) are dated snapshots and are not rewritten. Where they say something has not run yet, this document records what ran afterwards.

## 0. Final verdict

**M3 is accepted within its scope. It is not production-ready.**

| | |
|---|---|
| Final M3 code | `888e8bef642fbdf237281da72c5f157d619c9e91`, pushed to `origin/olo/m3-hindsight-memory` |
| Closed | 2026-12-01. M3 acceptance is reopened only for a newly found material correctness defect. |
| Scope of the acceptance | one dedicated test business, one genuine test customer Google account, one WSL host; at most two unattended hours; Olo reads Google read-only; business actions disabled |
| Final offline gate | 1,938 passed, 0 failed, 1 skipped (§11) |
| Evidence | five archives outside Git, all re-verified 2026-12-01 with 0 mismatches (§2) |

What "not production-ready" means here is listed in §13: no multi-day soak, limited live model evidence, one business, Testing-mode OAuth expiry, and a Hermes profile whose generic tools still bypass the ledger.

## 1. Status classes

| Class | Meaning |
|---|---|
| **Live-provider verified** | Exercised against the real provider (Gmail, Calendar, DeepSeek or Hindsight) with a recorded verdict of `accepted`, `passed` or a recorded pass, and preserved evidence. |
| **Offline verified** | Behaviour-contract tests pass in the WSL offline suite, against fakes (loopback Google, a scripted model, a fake or real local Hindsight). No live evidence. |
| **Simulated** | Live against Google, but the data under test was built by the harness (`passed_simulated`). Olo is proven against Google-stored synthetic messages, not another person's mail client. |
| **Not tested** | No live evidence. It may still be offline verified. |

**Evidence classes inside a live Google run** (`scenarios.py`):
- **`api`:** Google's own behaviour is verified. Any other party in the data is the seeder's stand-in, and the check doesn't depend on it.
- **`simulated` (`passed_simulated`):** the harness wrote the MIME or the quoting.
- **`second_identity`:** only a genuine second account can produce the data.

## 2. Durable evidence

All live Google evidence is outside Git, under the operator's Windows profile (`%USERPROFILE%\OloEvidence\`). Access is SYSTEM, Administrators and the owner only. Each archive has a `MANIFEST.json` (source, size, SHA-256, source modification time, code commit, recorded result, exclusions, scan) and a `SHA256SUMS` (`sha256sum -c SHA256SUMS` re-verifies it). Excluded everywhere: the disposable Hermes homes (OAuth token copy, `.env`, `olo.db` with mail content, pg0 data) and unmasked operator logs.

| Archive | Run | Code | Files | Scan | Re-verified 2026-12-01 |
|---|---|---|---|---|---|
| `m3_acceptance` | Mode A (both), B1, E1+E2 v3, Workstream C | `077b6fc` … `6b7b253` | 79 | 0 matches | 0 mismatches |
| `m3_workstream_a` | `acc20261129t0703079d60` | `710a837`, `b5910c4` | 32 | 0 matches | 0 mismatches |
| `m3_calendar_authority_probe` | `acc20261130t08494351a1` | `b5910c4` | 23 | 0 after masking | 0 mismatches |
| `m3_calendar_live_a1_a2` | `acc20261130t213429bce8` | `4369d18` | 53 | 0 after masking | 0 mismatches |
| `m3_calendar_live_a2_final` | `acc20261201t0341463a78` | `888e8be` | 30 | 0 after masking | 0 mismatches |

Manifest hashes, recomputed 2026-12-01:

```
ebe97402093a714b67145757db86184d70364ba40dbfaade221878db747da08f  m3_acceptance/MANIFEST.json
6366a80ffef6a91654d1489f4636b8f115c94f5486d4f91f3c8b2f5c22bfed61  m3_acceptance/SHA256SUMS
48fb93ace3a1e6c775a64f934f6bd1ada32673d97c2820072250af1d9d98bca8  m3_workstream_a/MANIFEST.json
7c87c1dfd41e0e83be919e4e7756ac777a4d2945f991c269443289135ee34a21  m3_workstream_a/SHA256SUMS
b06f86747c7f6e59d2f3fb0e2fee9f3e117949cfbb48be612228a5c97878734e  m3_calendar_authority_probe/MANIFEST.json
45964469005940b7458212c376c421a6207269074afee453545e1620b21ebc0c  m3_calendar_authority_probe/SHA256SUMS
8a09d3f2ed33ca42d8495fd65592f9ba2236ddb6c65ceff331398d07f91eabfa  m3_calendar_live_a1_a2/MANIFEST.json
8bd08ca63af40417c81275acafce275157321042c823cb64160c4705896ddcd0  m3_calendar_live_a1_a2/SHA256SUMS
d641106a0bb1e8ea91278fa50b296c51840c5ca1eb784cdf9cbc52888d2931a2  m3_calendar_live_a2_final/MANIFEST.json
08d900f595475c2f50ea86d87848d766e1f4b85b8c0a9b83e2bd9f3e4322500c  m3_calendar_live_a2_final/SHA256SUMS
```

The scan looks for the OAuth client secrets and refresh tokens of every grant, the DeepSeek key, both account addresses, and the patterns `bearer`, `ya29`, `sk-`, `refresh_token` and mail addresses. In the three Calendar archives, addresses were replaced by roles (`<business>`, `<customer>`) before copying; `source_sha256` records the unmasked original.

Earlier live S5 evidence (Hindsight with DeepSeek, before Google) is committed under `docs/olo/m3/s5_live_5bf8753b/` and `docs/olo/m3/b5_live/`.

## 3. Live runs

| Run | Date (UTC) | Code | Scope | Recorded verdict | Detail |
|---|---|---|---|---|---|
| Mode A, first | 2026-11-27 | `077b6fc` | 28 scenarios, no model | **rejected** (7 failed) | `GOOGLE_MODE_A_REMEDIATION.md` §1 |
| Mode A, targeted re-acceptance `acc20261127t2225247f1c` | 2026-11-27 | `233c647` | the failed scenarios plus E4 | **incomplete** by design (14 `not_run`); its 9 checked scenarios passed | §5 of the same |
| B1 `acc20261128t021814df39` | 2026-11-28 | `35fdb3b` + seeder fix `0ce2ccc` | five-phase commitment lifecycle with real DeepSeek | **accepted** | `GOOGLE_MODE_B_PLAN.md` §7 |
| E1 + E2 v3 `acc20261128t045318f341` | 2026-11-28 | `b3c2010` | 122.2 minutes unattended under the installed scheduler, no model | **accepted** | §5 below |
| Workstream C | 2026-11-28 | `b3c2010` + harness `6b7b253` | one real Hermes agent turn | **passed substantively**, not a normal completion | `M3_FINAL_ACCEPTANCE_READINESS.md` §3 |
| Workstream A `acc20261129t0703079d60` | 2026-11-29/30 | `710a837` + `b5910c4` | two genuine Google accounts through Google's API, no model | **accepted_within_scope** | §6 |
| Calendar authority probe `acc20261130t08494351a1` | 2026-11-30 | `b5910c4` | customer moves an accepted appointment; business re-accepts | discovery, no verdict; found the defect fixed by `f9003c1` | §9 |
| A1 verification + A2 discovery `acc20261130t213429bce8` | 2026-11-30 | `4369d18` | reschedule and re-acceptance; recurring series | **A1 pass**; A2 discovery partial (driver read cap), found the gap fixed by `888e8be` | §9, §10 |
| A2 final acceptance `acc20261201t0341463a78` | 2026-12-01 | `888e8be` | moved occurrence accepted alone; occurrence and whole-series deletion | **pass** | §10 |

The first Mode A run found six classes of defect (A–F in the remediation document), all fixed offline and then rechecked live by the re-acceptance. Every Calendar run from Workstream A onward used Olo read-only with no model.

## 4. Per-scenario status (best live evidence)

| Scenario | What | Status | Evidence |
|---|---|---|---|
| G1 plain reply | quoting kept out of authored text | **simulated** (`passed_simulated`) | Workstream A: sent by the genuine customer account, but the driver built the quoting through the API, not a mail client |
| G2 Outlook HTML | Outlook's header block | **not tested** | no Outlook account was used |
| G3 HTML-only + ISO-8859-1 | charset and markup | **simulated** (`passed_simulated`) | Gmail's real transcoding observed; see §13 |
| G4 attachment + forwarded .eml | attachment text kept out of authored text | **simulated** (`passed_simulated`) | Workstream A, genuine account, API-built forward |
| G5–G10 | spam rescue; trash, restore, delete; draft then send; archive, star, read; pagination; expired history cursor | live, passed (`api`) | first run only (`077b6fc`); not re-run after remediation |
| C1–C3, C5, C6, C8 | created; rescheduled and same-day move; title-only edit; recurring exceptions; deletion; pagination | live, passed (`api`) | re-acceptance at `233c647`; C5's checker was updated to A2 semantics in `888e8be` and A2 itself passed live (§10) |
| C7 | expired sync token | live, passed (`api`) | first run only |
| C4 invitation responses | accept, then decline | live, passed (`second_identity`) | Workstream A |
| L1 invitation UID | email ↔ event link | live, passed (`second_identity`) | Workstream A, after the attachment UID fix (§7) |
| L2 same-day, no UID | operator hold | **not tested** live | offline verified |
| L3 cancel after linking | organizer cancels | live, passed (`second_identity`) | Workstream A |
| D1 duplicate delivery | no duplicate signals | live: failed in the first run on harness defect F2, then fixed offline; not re-run | offline verified |
| E1 installed jobs | three jobs, pinned interpreters | **accepted** | E2 run |
| E2 unattended two hours | criterion v3 | **accepted** | E2 run |
| E3 customer context | the tool's brief | live, passed | first run; the A1 and A2 runs also read the tool live through Hermes plugin discovery and `model_tools.handle_function_call` |
| E4 Hindsight crash | kill -9, supervised restart | live, passed | re-acceptance |
| E5 reboot | resume after `wsl --shutdown` or a reboot | **not tested** | not approved (WSL constraints, §14) |
| E6 OAuth revocation | revoked grant reported; downstream keeps running | **not tested** | not approved; would end the grant |
| B1 commitment lifecycle | real DeepSeek extraction, ledger, projection, tool | **accepted** | B1 run |
| C agent turn | Hermes discovers and calls `olo_customer_context` | passed substantively | §5 |
| A1 customer reschedule and re-acceptance | §9 | live, passed | `acc20261130t213429bce8` |
| A2 recurring series, moved occurrence, deletions | §10 | live, passed | `acc20261201t0341463a78` |

The Mode A re-acceptance also recorded E2 `passed`. That was the bounded 35-minute version-2 check, which does not count. The accepted E2 is the two-hour v3 run.

## 5. B1, E2 and Workstream C in brief

**B1** (Mode B, real `deepseek-flash`, non-thinking):
- **Phases:** commit → customer asks to move → business confirms → customer asks to cancel → business cancels.
- **Extraction:** five calls, all correct the first time; 2,758 tokens, about $0.0012.
- **Ledger:** v1–v5, with customer requests kept **unconfirmed** until the business acted.
- **Hindsight:** confirmed v1, v3 and v5.
- **Customer context:** reported `cancelled` with both superseded dates, memory non-authoritative.
- **Caveat:** one settle sync (no model) confirmed the asynchronous Hindsight retains.

**E2 v3** (Mode A, no model), window 122.2 minutes:
- **Scheduled fires:** 91, none failed, missed, manual or unscheduled. Gmail 21 (largest gap 6 minutes), Calendar 7 (16 minutes), Hindsight supervisor 63 (2 minutes).
- **Ingest:** every ingest run fell inside a scheduled fire.
- **Canary:** ingested by a scheduled run.
- **Budget:** none exhausted.
- **Caveat:** no inference ran during E2. It shows unattended scheduling and ingestion, not unattended extraction.

**Workstream C** (one live Hermes turn, `deepseek-flash` non-thinking, 5 requests, 58,976 input and 699 output tokens, about $0.0185):
- **The tool call:** the real model found `olo_customer_context` through Hermes's tool-search bridge, and Hermes executed it.
- **The answer:** correct for all four orders against `olo.ledger`. Pending stayed pending, superseded dates stayed historical, the cancelled order stayed cancelled, and nothing of the other customer leaked.
- **Limitation:** the turn hit `max_iterations_reached(4/4)`. The judged answer is Hermes's iteration-limit summary, so a normal agent completion within four iterations is **not** shown.
- **Offline/live gap, closed:** `tests/olo/live_agent/test_provider_profile.py` runs the live CLI path offline through the installed bundled `deepseek` profile and asserts the model, `thinking: disabled`, `max_tokens` 800, exactly two scripted requests and `api_max_retries` 0.

## 6. Workstream A: two genuine Google accounts

Run `acc20261129t0703079d60`, recorded verdict **`accepted_within_scope`** (mode A, no model). The operator chose no manual web-UI actions: `tests/olo/live_seed/cross_account.py` (`3dbae5f`, `710a837`) drives the business account and a genuine second Google account against each other through Google's API, with budgets, identity guards and a write journal; Olo syncs read-only. The checks run as `--by api-identity`: provenance is checked as for a real identity, so seeded data still fails.

| Scenario | Evidence | Result |
|---|---|---|
| C4 | `second_identity` | passed: outcomes `no_commitment`, `applied`, `applied` |
| L1 | `second_identity` | passed: the invitation's UID equals the event's |
| L3 | `second_identity` | passed: status `cancelled` |
| G1 | `simulated` | `passed_simulated`: the driver builds the quoting |
| G4 | `simulated` | `passed_simulated`: the driver builds the forward-as-attachment |

Defects the run found and fixed before its verdict:
- `710a837`: Google filed the first cross-account message in the customer's Spam, which `messages.list` omits by default. The driver now searches every folder except Trash, and round 1 resumes from its write journal.
- `b5910c4`: the invitation UID fix (§7).

## 7. Production fix: invitation attachment UID (`b5910c4`)

Google Calendar's own invitation emails carry the event only in `invite.ics` parts that the Gmail API returns by `attachmentId`, so Olo stored no calendar bytes and L1 could not link the invitation to its event. `olo.adapters.gmail_calendar` now fetches the message's own calendar parts through the existing `gmail.readonly` grant (no new scope; at most 2 requests and 8 parts per message; parts over 256 KiB never requested), records each part's status, and stores an `email.calendar` signal that is never extracted or projected. A recurring event's UID names its series and links nothing. `hermes olo replay-invitations` reads the parts of invitations stored earlier; `c1a4fc0` (§8) made a replayed UID link its commitment.

## 8. Final hostile-audit remediation (four commits)

| Commit | Defect | Change |
|---|---|---|
| `f9003c1` | A customer's move of an accepted appointment (Google resets the business's response) left Olo reporting the old slot, which existed on neither calendar, as confirmed | The business's response to the current revision decides. A moved, no-longer-accepted event is the customer's pending `request_change`: `reschedule_pending` or `reacceptance_pending`, no scheduled date, the last confirmed slot kept as history. The actor is recorded as who acted. Google's own invitation email for that move is not applied a second time. |
| `e7fd0ee` | A memory "ORD-3 is confirmed and on track", linked by key to an order the ledger has cancelled, was shown as `supporting` | A status claim supports only when tied to the current ledger version and agreeing with it; contradicting, unplaceable or negated claims are `uncertain`; narrative with neither date nor status is `context`. |
| `c1a4fc0` | A replayed invitation UID linked nothing; auxiliary records sat as unresolvable identity work | Replay links applied emails' commitments and re-queues unresolved ones; label, deletion and `email.calendar` records are `skipped`; the provider fake is checked against recorded real response schemas. |
| `4369d18` | The Olo profile's default Hermes surface had two recall paths that bypass the ledger (memory injection, `session_search`) | Closed by profile-local configuration (`docs/olo/HERMES_PROFILE.md`), shown with the real `AIAgent` against a scripted model. Generic tools (terminal, file, code execution, browser, delegation, skills) remained; see §13. |

## 9. A1: customer reschedule and re-acceptance (live verified)

The authority probe (`acc20261130t08494351a1`, `b5910c4`) observed that when the customer moves an appointment the business accepted, Google raises `sequence` and resets the business's response to `needsAction`; `f9003c1` fixed Olo's handling. Run `acc20261130t213429bce8` at `4369d18` then verified live:

1. customer creates; business accepts → `scheduled`;
2. customer moves date and time → `reschedule_pending`, no slot in force, old slot as history;
3. business accepts → `scheduled` at the new slot (`confirm_change`);
4. customer moves away and back to the accepted slot → `reacceptance_pending`;
5. business accepts again → `reaffirm`.

Recorded result: **A1 pass**. Time-only, same-day, same-slot and repeated-move variations are offline verified only.

## 10. A2: recurring series (live verified)

The discovery in run `acc20261130t213429bce8` (`4369d18`) found that an accepted series master was skipped, so ordinary occurrences of an accepted recurring appointment never reached `olo_customer_context`. `888e8be` makes an accepted series one recurring commitment, expands occurrences at read time within `horizon_days` (default 14, at most 90), records moved or cancelled occurrences as their own commitments covered by the series acceptance, and reports rules it cannot read with certainty as `unsupported_rule` with no occurrence listed. It also fixed A1's `superseded_dates` listing a date still held.

Final acceptance, run `acc20261201t0341463a78` at `888e8be`: a weekly series of three (4, 11, 18 Dec 2026, 16:00 UTC), read through the ledger and through the real Hermes tool (plugin discovery, then `model_tools.handle_function_call("olo_customer_context")`).

| Step | Google | Olo |
|---|---|---|
| Business accepts the series | all occurrences `accepted` | series commitment v1; tool: 4, 11, 18 Dec in force |
| Customer moves occurrence 2 to 12 Dec | occurrence 2 alone reset to `needsAction` | occurrence 2: v1 covered commit at 11 Dec, v2 customer request → `reschedule_pending`; tool: 4 and 18 Dec in force |
| Business accepts occurrence 2 alone | occurrence 2 `accepted` at 12 Dec | v3 `confirm_change`; tool: 4, 12, 18 Dec; series still v1 |
| Customer deletes occurrence 3 (never moved) | incremental sync sent a full cancelled resource (attendee still `accepted`) | covered v1 then customer `cancel`; removed from the schedule |
| Whole series deleted (cleanup) | master and every exception re-sent cancelled | series cancelled, occurrence 2 cancelled; schedule empty |

Nothing was left unresolved. Recorded result: **pass**. Google requests: business 2 writes / 34 reads, customer 3 writes / 21 reads for the steps; Olo 6 read-only syncs, 62 requests; no model calls. Grants and their scopes were unchanged.

## 11. Final offline verification

At `888e8be`, in WSL (Ubuntu 22.04, Python 3.14), `scripts/run_tests.sh tests/olo` inside a private network namespace with `HERMES_TEST_FILE_RETRIES=0`: **99 files, 1,938 passed, 0 failed, 1 skipped** (775.6 s). Regressions for each fix in §6–§10 were shown failing on the commit before it. `scripts/olo/check_core_diff.sh`: no core change. Secret scan of the diff: 0 matches. Lint and health: §15.

## 12. What each claim rests on

**Live-provider verified**
- Gmail ingestion: G5–G10 (`api`, first run only).
- Calendar: C1–C3, C5–C8 (`api`); C4, L1, L3 (`second_identity`); A1 reschedule and re-acceptance; A2 series acceptance, moved-occurrence acceptance, ordinary-occurrence deletion, whole-series deletion.
- Invitation attachment UID read through `gmail.readonly` (L1).
- DeepSeek extraction through the full lifecycle (B1, five calls).
- Installed scheduler, two hours unattended (E1, E2).
- Hindsight crash and supervised restart (E4); Hindsight retain of confirmed versions (B1).
- The customer-context tool (E3; A1 and A2 through Hermes's tool dispatch); one real agent turn (Workstream C, iteration-limit completion).

**Offline verified only**
- D1 duplicate delivery; L2 operator hold.
- A1 time-only, same-day, same-slot and repeated-move cases; the guard against applying an invitation email's request twice.
- A2 variations: DST, time-zone change, horizon bounds, malformed and unsupported rules, rule change reaffirm, re-queue on re-acceptance, pre-A2 upgrade.
- Memory-claim labelling (`e7fd0ee`), replay linkage (`c1a4fc0`), the closed memory and `session_search` recall paths (`4369d18`, real `AIAgent`, scripted model).
- Profile and tenant isolation across businesses.
- Provider-profile request caps (`test_provider_profile.py`).

**Simulated** (live Google, harness-built content): G1, G3, G4.

**Not tested**
- G2 (Outlook); E5 reboot; E6 OAuth revocation.
- Google's web UI "this and following" edit (only the API form was probed); a deletion stub for an occurrence that has no record of its own in Olo (all three deletions observed arrived as full resources).
- Any multi-day or native Linux run; two businesses live; the v3.1 holdout; any benchmark claim.

## 13. Known limitations

- **Recurrence forms.** Rules more frequent than daily, `COUNT` with `UNTIL`, non-positive `INTERVAL` or `COUNT`, `EXRULE`, `RDATE;TZID=…`, and a series without a time zone are reported as `unsupported_rule` with no occurrence listed, never guessed.
- **Clash detection** is exact-start only: two commitments in force at the same start are flagged; partial overlaps are not, because end times are not stored.
- **Recurrence horizon** is bounded: default 14 days, at most 90.
- **Unobserved provider variants:** Google's web-UI "this and following" split and a minimal deletion stub for an uncommitted occurrence.
- **Two cosmetic A2 output defects** (ledger and brief meaning unaffected): a covered occurrence's processing reason loses its "covered by series acceptance" prefix after a later change; occurrences of a cancelled series show `original_start` in Google's `Z` form.
- **No sustained soak.** The longest unattended run was 2 hours, with no inference. Multi-day operation, Hindsight growth over weeks and a native Linux soak are not shown.
- **Limited live model evidence.** Five DeepSeek extraction calls (B1), one agent turn ending on the iteration limit (Workstream C), and the pre-Google S5 Hindsight runs. Every Calendar run after Workstream A used no model. Reliability over repeated turns and models is not measured. Every retrieval and extraction figure is a development-set number; the v3.1 holdout is `FROZEN_PENDING_REVIEW` and has never been run.
- **OAuth Testing mode.** Refresh tokens of an unpublished client expire seven days after consent, so unattended operation beyond seven days needs a published or Workspace-internal client or weekly re-consent.
- **Hermes tool access.** At M3 close the Olo profile still offered `terminal`, `file`, `code_execution`, `browser`, `delegation` and `skills`, through which an agent can read `olo.db`, session files and the Hindsight tenant key without ledger labels (`docs/olo/HERMES_PROFILE.md`). `SECURITY_REQUIREMENTS.md` §3 must be met before M4 enables any action.
- **MIME Latin-1 ambiguity.** Olo prefers valid multi-byte UTF-8 over a declared charset, because Gmail transcodes ISO-8859-1 parts to UTF-8 but keeps the old label. Genuine Latin-1 text that literally reads "Ã©" is read as "é" (pinned in `test_decoding_rules`). G3 stays simulated.
- **Multi-business.** Every live run used one business. Isolation is offline verified only.
- **Hindsight inference.** The Google runs used provider `none` or structured-only projection; live Hindsight LLM work was shown only in the pre-Google S5 runs.

## 14. WSL operating constraints (this host)

- **Networking.** NAT fails at every boot (`networkingMode Nat` → VirtioProxy fallback). It is left as is. Linux → `127.0.0.1` is relayed through Windows, so a connection made at the instant a server starts `listen()` is refused; Olo's clients retry. Offline tests run in a private network namespace for that reason.
- **Freezes.** On 2026-11-26 the WSL service hung, and neither `wsl --shutdown` nor `--force` returned. A Windows restart recovered it and ended in bugcheck 0x9F. This is why E5 (reboot) has not been approved.
- **Clock.** btime re-anchoring broke the supervisor's server identity until it moved to a clock-stable identity.
- **Stale editable install.** The WSL venv's editable install maps Hermes to a stale non-git copy. Subprocesses must put the repository first on `PYTHONPATH`; the tests and harnesses do.
- **Root only.** Live runs need root in WSL (`olo_hs` via `setpriv`, `unshare`).

## 15. Lint and code-health baseline (repository-wide, pre-existing)

On a clean checkout of each M3 commit, the batch adds no finding; at `888e8be` the findings are identical to `4369d18`. The baseline still fails:

| Check | Baseline |
|---|---|
| footguns | 43 |
| ruff | 482 |
| health | 266 blocking, 7 advisory |
| shebangs, no-tmp, lazy-deps, blob-size | failing, unchanged |

`ruff format` would reformat several Olo files that were already unformatted. The working tree additionally fails `line-endings` and `profile-archives`, both from untracked scratch files that are not committed.

## 16. Defects found during closeout

| Defect | Effect | Fix |
|---|---|---|
| `real-plan` never had the business accept the L1 invitation | L3 would fail and a real run would be wasted | Plan text and `test_real_identity.py::test_l3_needs_the_business_to_accept_the_l1_invitation_first` (`7fb89bf`) |
| The offline agent-turn tests never loaded Hermes's provider profiles | The `thinking` default was invisible offline | `test_provider_profile.py` (`7fb89bf`) |
| An operator scratch log held the business account address unmasked | Only in the temporary scratchpad | Excluded from the durable copy |
| Cross-account mail filed in Spam was invisible to the driver | Workstream A round 1 stalled | `710a837` |
| Invitation UIDs live only in attachment-backed parts | L1 could not link | `b5910c4` |
| Withdrawn calendar slot shown as scheduled | Stale appointment presented as confirmed | `f9003c1` |
| Contradicting memory shown as supporting | Stale status presented as support | `e7fd0ee` |
| Replayed UID linked nothing | Unresolved revisions stayed unresolved | `c1a4fc0` |
| Memory and session recall bypassed the ledger | Stale commitments recalled unlabelled | `4369d18` (profile configuration) |
| Accepted series' ordinary occurrences invisible; A1 `superseded_dates` listed a held date | Recurring appointments missing from the brief | `888e8be` |
