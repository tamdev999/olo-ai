# M3 acceptance status (authoritative summary, 2026-11-28)

Branch `olo/m3-hindsight-memory`. This document consolidates the M3 live acceptance. Detail stays in the per-run documents it cites.

**M3 is not production-ready.**
- It has run live against real Gmail, Calendar, DeepSeek and Hindsight, for one dedicated test business on one WSL host, for at most two unattended hours.
- The rest of this document says what is shown and what is not.

## 1. Status classes

| Class | Meaning |
|---|---|
| **Implemented** | The code is on the branch. |
| **Offline-tested** | Behaviour-contract tests pass in the WSL offline suite, against fakes (loopback Google, a scripted model, a fake or real local Hindsight). |
| **Live-tested** | Exercised at least once against the real provider. |
| **Accepted within scope** | A live run whose recorded verdict is `accepted` or `passed` for a stated scope, with its evidence preserved. |
| **Not yet tested** | No live evidence. It may still be offline-tested. |

**Evidence classes inside a live Google run** (`scenarios.py`):
- **`api`:** Google's own behaviour is verified. Any other party in the data is the seeder's stand-in, and the check doesn't depend on it.
- **`simulated` (`passed_simulated`):** the seeder project wrote the MIME. Olo is proven against Google-stored synthetic messages, not against another person's mail client.
- **`second_identity`:** only a genuine second account can produce the data. These scenarios are `needs_identity` until Workstream A runs (§6).

## 2. Durable evidence

All live evidence of Mode A, B1, E2 and Workstream C was copied to **`%USERPROFILE%\OloEvidence\m3_acceptance\`** (the operator's Windows profile). It is outside Git and outside temporary folders. Access is SYSTEM, Administrators and the owner only, inherited from the user profile.

- **Manifest:** `MANIFEST.json` (SHA-256 `ebe97402093a714b67145757db86184d70364ba40dbfaade221878db747da08f`) and `SHA256SUMS` (`6366a80ffef6a91654d1489f4636b8f115c94f5486d4f91f3c8b2f5c22bfed61`). For every file it records:
  - its source, size, SHA-256 and original modification time;
  - each run's code commit, report and recorded verdict, read from the report itself.
- **Verification:**
  - 79 files were hashed against their originals: 0 mismatches and 0 timestamp differences.
  - They were re-hashed from Windows: 0 mismatches.
  - A scan for the DeepSeek key, the business account address, tokens and personal mail found 0 matches.
- **Excluded:**
  - the disposable Hermes homes, which hold an OAuth token copy, `.env` and pg0 data;
  - one operator log that names the account address unmasked;
  - scratchpad duplicates, each confirmed identical to its original.
- **Originals:** still in `/home/olo_hs/accept{,B,E2,C}/` (WSL) and the session scratchpad. Nothing was deleted or rewritten.

Earlier live S5 evidence (Hindsight with DeepSeek, before Google) is committed under `docs/olo/m3/s5_live_5bf8753b/` and `docs/olo/m3/b5_live/`.

## 3. Live runs

| Run | Date (UTC) | Code | Scope | Recorded verdict | Detail |
|---|---|---|---|---|---|
| Mode A, first | 2026-11-27 | `077b6fc` | 28 scenarios, no model | **rejected** (7 failed) | `GOOGLE_MODE_A_REMEDIATION.md` §1 |
| Mode A, targeted re-acceptance `acc20261127t2225247f1c` | 2026-11-27 | `233c647` | the failed scenarios plus E4 | **incomplete** by design (14 `not_run`); its 9 checked scenarios passed | §5 of the same |
| B1 `acc20261128t021814df39` | 2026-11-28 | `35fdb3b` + seeder fix `0ce2ccc` | five-phase commitment lifecycle with real DeepSeek | **accepted** | `GOOGLE_MODE_B_PLAN.md` §7 |
| E1 + E2 v3 `acc20261128t045318f341` | 2026-11-28 | `b3c2010` | 122.2 minutes unattended under the installed scheduler, no model | **accepted** | §4 below |
| Workstream C | 2026-11-28 | `b3c2010` + harness `6b7b253` | one real Hermes agent turn | **passed substantively**, not a normal completion | `M3_FINAL_ACCEPTANCE_READINESS.md` §3 |

The first Mode A run found six classes of defect (A–F in the remediation document), all fixed offline and then rechecked live by the re-acceptance.

## 4. Per-scenario status (best live evidence)

| Scenario | What | Status | Evidence |
|---|---|---|---|
| G1 plain reply | quoting kept out of authored text | live, `passed_simulated` | seeded reply, not Gmail web; needs A |
| G2 Outlook HTML | Outlook's header block | **not yet tested** (`needs_identity`) | needs A |
| G3 HTML-only + ISO-8859-1 | charset and markup | live, `passed_simulated` | Gmail's real transcoding observed; see §7 |
| G4 attachment + forwarded .eml | attachment text kept out of authored text | live, `passed_simulated` | needs A for a real one |
| G5–G10 | spam rescue; trash, restore, delete; draft then send; archive, star, read; pagination; expired history cursor | live, passed (`api`) | first run only (`077b6fc`); not re-run after remediation |
| C1–C3, C5, C6, C8 | created; rescheduled and same-day move; title-only edit; recurring exceptions; deletion; pagination | live, passed (`api`) | re-acceptance at `233c647` |
| C7 | expired sync token | live, passed (`api`) | first run only |
| C4 invitation responses | accept, then decline | **not yet tested** (`needs_identity`) | needs A |
| L1 invitation UID | email ↔ event link | **not yet tested** (`needs_identity`) | needs A |
| L2 same-day, no UID | operator hold | **not yet tested** (Mode B, not approved) | offline-tested |
| L3 cancel after linking | organizer cancels | **not yet tested** (`needs_identity`) | needs A |
| D1 duplicate delivery | no duplicate signals | live: failed in the first run on harness defect F2, then fixed offline; not re-run | offline-tested |
| E1 installed jobs | three jobs, pinned interpreters | **accepted** | E2 run |
| E2 unattended two hours | criterion v3 | **accepted** | E2 run |
| E3 customer context | the tool's brief | live, passed | first run; deterministic brief, no model |
| E4 Hindsight crash | kill -9, supervised restart | live, passed | re-acceptance |
| E5 reboot | resume after `wsl --shutdown` or a reboot | **not yet tested** | not approved (WSL constraints, §8) |
| E6 OAuth revocation | revoked grant reported; downstream keeps running | **not yet tested** | not approved; would end the grant (re-consent needed) |
| B1 commitment lifecycle | real DeepSeek extraction, ledger, projection, tool | **accepted** | B1 run |
| C agent turn | Hermes discovers and calls `olo_customer_context` | passed substantively | §5 |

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
- **Offline/live gap, now closed:** `tests/olo/live_agent/test_provider_profile.py` runs the live CLI path offline through the installed bundled `deepseek` profile, in a child process that refuses any off-host connection. It asserts on every request:
  - `model` is `deepseek-flash`;
  - `thinking` is `disabled`, with no `reasoning_effort`;
  - `max_tokens` is 800;
  - exactly the two scripted requests are made, with no retry and no auxiliary call;
  - the caps are recorded, and `api_max_retries` is 0.

  Without the harness's `reasoning_config` the same test fails with `{'type': 'enabled'}`.

## 6. Outstanding: genuine second identities (Workstream A)

G1 and G4 (for real), G2, C4, L1 and L3 need a second Google account and an Outlook.com account, each used by hand in its own web UI. Neither is connected to Olo.

The exact actions are in `WORKSTREAM_A_EXECUTION_SHEET.md`. Preparing it found a defect in the operator plan: it never had the business accept the L1 invitation, so L3 could not pass. That is now fixed and tested (§10).

## 7. Known limits that remain

- **MIME Latin-1 ambiguity.** Olo's decoder prefers valid multi-byte UTF-8 over a declared charset, because Gmail transcodes ISO-8859-1 parts to UTF-8 but keeps the old label.
  - Its one boundary: genuine Latin-1 text that literally reads "Ã©" is read as "é" (pinned in `test_decoding_rules`).
  - A real non-UTF-8 sending client was never observed, since Gmail web and Outlook.com both send UTF-8. G3 stays simulated.
- **Duration.** The longest unattended run was 2 hours, with no inference.
  - Not shown: multi-day operation, Hindsight growth over weeks, and the 7-day expiry of Testing-mode OAuth refresh tokens during operation.
  - The current grants date from 2026-11-27 and lapse around 2026-12-04. That makes unattended operation beyond 7 days impossible without publishing the OAuth client.
- **Multi-business.** Every live run used one business in one disposable home. Profile and tenant isolation is offline-tested only.
- **Hindsight inference.** The Google runs used provider `none` or structured-only projection. Live Hindsight LLM work (retain extraction, consolidation) was shown only in the pre-Google S5 runs.
- **Measurement.** Every retrieval and extraction figure is a development-set number (`M1_M3_HOSTILE_AUDIT_8a0feac0.md` §4).
  - The v3.1 holdout is `FROZEN_PENDING_REVIEW` and has never been run.
  - No benchmark claim is made.
- **Agent.** One live turn, on synthetic business data. Reliability over repeated turns and models is not measured.
- **Native Linux.** The 1-hour native Linux soak was never run. Everything ran in WSL.

## 8. WSL operating constraints (this host)

- **Networking.** NAT fails at every boot (`networkingMode Nat` → VirtioProxy fallback). It is left as is.
  - Linux → `127.0.0.1` is relayed through Windows, so a connection made at the instant a server starts `listen()` is refused. Olo's clients retry.
  - Offline tests run in a private network namespace for that reason.
- **Freezes.** On 2026-11-26 the WSL service hung, and neither `wsl --shutdown` nor `--force` returned. A Windows restart recovered it and ended in bugcheck 0x9F. This is why E5 (reboot) has not been approved.
- **Clock.** btime re-anchoring broke the supervisor's server identity until it moved to a clock-stable identity.
- **Stale editable install.** The WSL venv's editable install maps Hermes to a stale non-git copy (`/root/olo-linux`). Subprocesses must put the repository first on `PYTHONPATH`; the tests and harnesses do.
- **Root only.** Live runs need root in WSL (`olo_hs` via `setpriv`, `unshare`).

## 9. Lint and code-health baseline (repository-wide, pre-existing)

On a clean clone of each commit, this batch adds no finding. The baseline still fails:

| Check | Baseline |
|---|---|
| footguns | 43 |
| ruff | 482 |
| health | 266 blocking, 7 advisory |
| shebangs, no-tmp, lazy-deps, blob-size | failing, unchanged |

Also unchanged:
- `ruff format` would reformat several Olo harness files that were already unformatted.
- The working tree additionally fails `line-endings` and `profile-archives`, both from untracked scratch files that are not committed.

## 10. Defects found in this closeout

| Defect | Effect | Fix |
|---|---|---|
| `real-plan` never had the business accept the L1 invitation | An unanswered invitation is no commitment (`olo/calendar_commitments.py` `decide`), so L3 would fail and a real run would be wasted | Harness text: three rounds with a sync after each, and the business accepts L1 in round 2. `test_real_identity.py::test_l3_needs_the_business_to_accept_the_l1_invitation_first` reproduces it; the plan test fails on the old plan. |
| The offline agent-turn tests never loaded Hermes's provider profiles | The `thinking` default was invisible offline, and was found only by reading the live path | `test_provider_profile.py` (§5) |
| An operator scratch log held the business account address unmasked | Only in the temporary scratchpad | Excluded from the durable copy; the original is untouched |
