# X1: Memory foundation — decisions and evidence

Governing document: `docs/olo/SPECIFICATION.md` (§5, §9, §10 X1, §11). Branch `X0`, accepted
baseline `c24a7c713c32d78ba19286ced48c14ce0b42bc05` (X0.5 final remediation). This record states
what X1 built, the decisions taken to build it, and the evidence. It does not approve X1: that is
the governance chain at the end.

## 1. What was built, by layer

| Layer (§5) | X1 | Code |
| --- | --- | --- |
| Rolodex | Unchanged storage. No role, type or category field and no relationship vocabulary exist; a relationship the owner states is an owner fact scoped to that counterparty. Learned relationships live only in counterparty memory, advisory. Automated senders keep their treatment | `olo/adapters/contacts.py`, `olo/memory/vault.py` |
| Interaction ledger | Provider records in provider terms (§3); business commitments (store and validation; production empty until X2); outcome records (fixtures until X4); the counterparty timeline and exact read by handle | `olo/ledger.py`, `olo/memory/business_commitments.py`, `olo/memory/outcomes.py`, `olo/memory/timeline.py` |
| Base layer | Unchanged: immutable content blobs. Read by handle recomputes the signal's stored hash and the blob's hash and reports a mismatch (`verified`), never repairs it | `olo/memory/timeline.py` |
| Business vault | One verified owner identity; owner-stated facts verbatim and versioned with author, approver, approval, source handle and time, optionally scoped; the business profile and business-local time; the executor's enforced configuration read in place by the executor's own parser | `olo/memory/vault.py` |
| Hindsight | Two banks per business with separate bindings; the business bank's documents and fail-closed gate; retirement of documents olo.db no longer wants; business consolidation scope; two mental models; scoped recall with provenance labels | `olo/memory/documents.py`, `olo/memory/recall.py`, `olo/memory/mental_models.py`, `olo/projection.py`, `olo/hindsight_reconcile.py` |

Infrastructure: the production Hindsight client, budget, setup script, configuration template
and dependency lock moved from `olo/m3/hindsight/` to `olo/hindsight/` unchanged in behaviour
(loopback only, no redirects, budgets, outbox, stable ids, reconciliation; mental-model calls
added). The benchmark-era entity extractor and contacts migration moved out of `olo/adapters/`
to `olo/m3/` (benchmark scripts only), and the production store no longer creates their
`entity_metadata` table; production documents are built from canonical contacts. The HTTP
wrapper was not replaced and no conversational plugin was added.

## 2. Decisions

| # | Decision | Why |
| --- | --- | --- |
| D1 | The module stays `olo/ledger.py`; its tables are renamed `provider_records`, `provider_record_versions`, `provider_record_aliases` | The mandate's rename, with ids, version numbers and references preserved |
| D2 | A provider version states a provider `change` (`scheduled`, `rescheduled`, `restored`, `response_awaited`, `response_restored`, `recurrence_changed`, `occurrence_covered`, `slot_restated`, `cancelled`, `declined`, `counterparty_changed`), the slot, whether it is in force and the organiser. Actor, action, confirmation flag, proposed and prior dates are removed | Legacy actor/request semantics removed; Calendar's structured fields still interpreted deterministically (`olo/calendar_commitments.py`) |
| D3 | A withdrawn acceptance is `response_awaited`: status `awaiting_response`, the event's current slot, and the slot last in force as `held_*` history | "Provider state awaiting the business's response at the current slot, not a customer request" |
| D4 | `restore_calendar_slot` and `hermes olo retry --calendar-slot` removed | They repaired email-sourced versions on Calendar records; since X1 such versions cannot exist (`record` refuses every non-Calendar source) |
| D5 | Owner identity: one active verified identity (`owner_identities`, unique while active); facts need the active owner as approver; an executor operator's approval authority confers none over facts | "One verified owner identity, not a permanent restriction"; "approval authority does not grant fact authority" |
| D6 | A fact cannot cite counterparty-authored text as its source (`sig:` of a received message or call) | I7 |
| D7 | Enforced configuration is read from the executor's file with `olo.executor.config.Config.load`; nothing copied; a profile zone differing from the enforced zone is reported (`time_zone_conflict`). The ledger owner (the worker) reads that one file through a POSIX ACL entry (`olo.executor.install.grant_config_read`, applied by `provision`); root stays its only writer | "One copy of each rule"; Fable's decision on B4. Where the file cannot be read the business bank's stage refuses (systemic) rather than omit the rules |
| D8 | The business bank holds `fact:<id>` (unscoped, stated, current version, replaced in place), `profile:business`, `config:enforced` and `bizoutcome:<business_ref>`; scoped facts, commitments and full outcomes are counterparty-bank documents | §5 "What reaches the business bank" |
| D9 | The business bank's gate rechecks every item against olo.db at two levels. A document without the business bank's shape (id prefix, tags, entities, scopes, metadata keys, provenance, strategy) or an unreadable enforced configuration refuses the whole run. A document that is not a current unscoped stated verbatim owner fact, an outcome under an identifier no record holds, or anything carrying a counterparty contact id, identifier value (phone numbers compared as digits), full display or organisation name, or record-opening handle, is **held** alone (`business_bank_holds`, reported in health); its projected version is retired; correcting, scoping or retracting it releases it | Fable's decision on B3; identifier matching is an I1-allowlisted identifier use |
| D10 | Business outcome statements are rendered from a fixed vocabulary (action phrases, facet values, decisions, results, the amended-after-response sentence); unknown facet values are refused. The business-bank identifier is the record's `business_ref`: 128 random bits (`secrets`) generated in the transaction that writes the record, backfilled for existing records in the memory migration, unique; it opens only the de-identified statement by handle (`read_handle("bizoutcome:…")`); `resolve_business_outcome` and `hermes olo hindsight outcome` map it back for the worker and the operator; it is not a field of `Outcome`, so it reaches no counterparty document or timeline. Its timestamp is the month | Fable's decision on B2; no generative summarisation; nothing identifying |
| D11 | Retirement: a document of `ledger:`, `fact:`, `bc:`, `outcome:` (counterparty bank) or of the business prefixes, tracked in the outbox and no longer desired, is deleted from its bank (`hindsight_retirements`); so is every document reconciliation finds in the business bank that olo.db does not want and the outbox does not track, whatever its prefix (`hindsight_pending_retirements`; the bank is reported `contaminated` until they are deleted). Every business-bank deletion records, in its transaction, that the mental models owe a refresh (`hindsight_refresh_due`), cleared only when Olo's own refresh of every model, requested after the deletion, has completed and each model reports content refreshed since — retried each run within the budget, the refresh cap and the operation timeout, and surviving every failure, stop and restart. Signal documents are never retired, except one under a pre-canonical identifier that names no stored signal (`sig:<external id>`), retired from the counterparty bank so the canonical one replaces it | Superseded and legacy interpretations must stop being recallable, including derived memory (deleting a source deletes the observations citing it: verified live) and mental models (B6) |
| D12 | Business-bank strategy `business`: chunks extraction (verbatim, no model at retain), observations on; consolidation scoped to `olo:business`; business documents count against the prose caps because consolidation sends them to the model | Consolidation on the business bank with the existing cost controls |
| D13 | Mental models `olo-business-operations` and `olo-owner-responses`, tags `[olo:business]`, `refresh_after_consolidation: true`; created or corrected each business run; a server that cannot generate them is reported `unavailable` | §5 "initial mental models"; Olo never writes their content |
| D14 | Recall: scope by tag with `all_strict` only, then recheck each item against olo.db: a provider-record document only if the projection's own derivation gives that exact document to that counterparty (`olo.projection.ledger_document_owners`); a fact only while its current version is stated and in scope; an outcome under the identifier its record holds; a derived item only if every source memory it cites comes from a document that passes. Provenance from the source document, `learned` for observations and mental models; anything else dropped and counted | Verified live: non-strict modes also return untagged memories; B5: stale tags or metadata must not decide scope |
| D15 | `signal_resolution.commitment_id/commitment_version` keep their names (they link a signal to the provider-record version it produced) | Renaming the S2 tracking columns is outside the mandate's rename; documents and metadata use `provider_record_*` |
| D16 | One projection lease per business (`olo/hindsight/lease.py`): the source lease (`source_leases`, `ingest_runs`) keyed `projection:<business id>`, held by the scheduled projection of both banks (`run_business_projection`) and by `reconcile`, `retry --projection` and setup's activation. Busy is reported (`busy`, not degraded) and nothing is projected; manual commands exit. Every Hindsight call of the holder renews the lease first (`FencedClient`), so a holder whose lease expired or was taken stops before its next call | Fable's decision 1; ingestion keeps its per-source leases |
| D17 | Budget and caps are business totals: each bank's guard measures its own spend; each bank's stage sums both (`ProjectionConfig.peers`, `budget_banks`); one shared budget window; run caps count both banks' submissions since the lease was taken. Mental-model creation and refresh pass the guard and are `mental_model` operations (`_ModelOps`): `intent:<uuid>` written before the request, replaced by the server's id, settled `failed` on a refusal, left submitted when the reply is lost and then adopted from the server's listing or settled `lost` after the timeout; no refresh is requested while one is in flight; a timed-out one is cancelled before it is replaced. A budget stop cancels the recorded operations of both banks and any the server runs that olo.db does not know (recorded as `server`). Server listings are paged by `offset` until the reported total | Fable's decision 1 (bounded overshoot, not a hard cap) |
| D18 | Ownership and order (`olo.ledger.version_view`, `holder_states`): a version is its recorded counterparty's; versions apply in version order; a revision older than the newest applied one is recorded under its own counterparty as `late` and never reassigns or becomes current; current state is the holder's own applied versions only. Documents: `ledger:<id>:v<n>` (a state version, or the incoming counterparty's assignment) and `ledger:<id>:v<n>:ended` (the previous counterparty's, restricted, its own original, no supporting documents). A late Calendar revision is recorded the same way, its change read against what its own counterparty held at its provider time. A Calendar revision that changes the counterparty and nothing else records the event's state as the new holder's own version in the same savepoint; if the ledger refuses either write, both are rolled back. `read_scoped` opens only a counterparty's own timeline handles; `read_handle` is the worker's privileged reader | Fable's decision 2 |
| D19 | Signals are `sig:<source>:<external id>` everywhere (`olo.signals.signal_handle`, `olo.store.signal_by_handle`); `olo.memory.signal_migration` migrates stored references in one savepoint (associated source, then a unique match, else `legacy:sig:`), recorded in `signal_reference_migrations`, reported in health (`signal_references_unresolved`); a legacy reference authorises no fact and is held from the business bank | Fable's decision 3 |
| D20 | The gate exempts exactly the owner-stated profile name (its token sequence); without a profile nothing is exempt; handles are recognised by their real syntax (and scoped facts, commitments and outcomes only when the database holds them), so ordinary prose ("Expected outcome:", "Accounting ledger:", "Shipping to BC:") is not held; phone numbers are compared as digits across Unicode dashes, minus signs and slashes; a document that cannot be rendered is held alone, and only reading the configuration refuses the bank. `recall_business` admits only what the gate admits now, confirmed in the outbox with the same rendering, `config:enforced` only for the configuration it is given | Fable's decision 4; F3, F4 |

## 3. Provider-record migration

`olo.ledger.migrate` runs in one savepoint and fails closed:

1. Reads the pre-X1 rows (a column an older database lacks reads as NULL; a version's
   counterparty is backfilled from its record, the only one it could have had).
2. Refuses, changing nothing, when the old and new tables both hold rows, when one provider key
   names several records, or when a version names a record that does not exist.
3. Keeps each record with a `gcal:` key, each of its versions sourced from Calendar, and each
   alias of basis `provider_key`, `ical_uid`, `recurring_series` or `series_occurrence`; moves
   everything else verbatim into `legacy_commitments`, `legacy_commitment_versions`,
   `legacy_commitment_aliases`, and the removed columns of each kept version into
   `legacy_provider_version_columns`. Nothing is deleted and no legacy row becomes a business
   commitment. No production module reads a legacy table (`check_removed.py` rule 6).
4. States each kept version in provider terms (`MIGRATED_CHANGE`, with `declined` and the
   organiser taken from the cited Calendar revision where it is stored).
5. Reserves version ids so a new version never reuses a moved id; reconciles every count
   in = kept + moved, raising on any mismatch; drops the old tables; records the counts in
   `provider_record_migrations`; then recreates and checks the unique indexes.

**Defect found by rehearsal and fixed.** X0.5 named its provider-key index `uk_provider_record`
on `commitments`; the X1 `CREATE UNIQUE INDEX IF NOT EXISTS uk_provider_record` was therefore
skipped, and dropping the old table left `provider_records` without its one-record-per-key index
until the next start. The migration now recreates the indexes after the move and refuses unless
each is on its own table (`_require_indexes`); the test fixture carries the X0.5 index.

**Rehearsal on the deployed database** (`scripts/olo/x1/migration_rehearsal.py`; the source is
opened read-only and copied by SQLite's backup into a private temporary directory, deleted
afterwards; only counts are printed). The deployed `olo.db` predates X0.5, so the rehearsal first
applies X0.5's own migration, as an upgrade would.

| | Records | Versions | Aliases |
| --- | --- | --- | --- |
| In | 15 | 62 | 18 |
| Provider (kept) | 15 | 49 | 18 |
| Legacy (moved) | 0 | 13 | 0 |

The 13 moved versions are email-sourced versions on Calendar records. Changes after migration:
`scheduled` 14, `rescheduled` 17, `cancelled` 15, `restored` 1, `occurrence_covered` 1,
`slot_restated` 1. A second run returned `{"migrated": false}` and changed no row or schema
object. All 15 records' current state (status, slot in force, counterparty) equals the X0.5
reading. The deployed database itself was not modified.

## 4. Verification

* Tests: `tests/olo/test_provider_record_migration.py` (reconciliation, verbatim legacy rows,
  provider terms, freshness, idempotence, every fail-closed refusal),
  `tests/olo/test_provider_record_rules.py`, and `tests/olo/memory/` (vault, commitments,
  outcomes, the business-bank gate's I7 attacks, the timeline and read by handle, scoped recall,
  the two-bank projection stage).
* Live Hindsight before X1: `docs/olo/x1/HINDSIGHT_PROBE_BEFORE.md`. After X1:
  `docs/olo/x1/HINDSIGHT_PROBE_AFTER.md` (`scripts/olo/x1/x1_live_after.py`,
  `scripts/olo/x1/recall_measurement.py`). The summary, including A4, is in the specification's
  §11 "Verified by running: X1, live Hindsight".
* The live run found two defects in `olo/memory/mental_models.py`, both fixed and tested in
  `tests/olo/memory/test_business_bank_stage.py`. A definition Hindsight kept without generating
  it was reported `unchanged`; it is now `not_generated`. A retirement did not refresh the mental
  models; that refresh is now owed durably (D11, B6).
* Real model: `docs/olo/x1/HINDSIGHT_PROBE_REAL_MODEL.md`.
* Migration rehearsal (remediation rerun, same deployed copy, read-only source): identical
  provider-record counts and states, and the memory schema applied twice changes nothing.

## 4a. Remediation after Neon's audit

Neon's audit (FAIL) confirmed the provider-record migration, the information models, the
executor safeguards, the regression deletions and the scope, and found seven blocking defects
and five others. Fable decided the architectural questions; the remediation implemented them.

| Finding | Root cause | Correction | Regression evidence |
| --- | --- | --- | --- |
| B1 | Nothing committed | Committed on `X0` after the owner's authorisation; tag `X0.5` created on `c24a7c713c` | `git` |
| B2 | Outcome ids were an unsalted digest of the outcome id, with no stored mapping | `outcome_records.business_ref` (random, unique, backfilled); `outcome_document_id` removed and banned by `check_removed.py`; digest documents retired; orphans deleted via reconciliation | `test_business_bank_gate`, `test_outcomes` (backfill), `test_timeline`, `test_business_bank_stage` (retire digests, orphans, no new ids on rerun), `test_cli_hindsight_banks` |
| B3 | The gate raised for any finding, so one fact froze the bank and left earlier versions in place | Per-document holds; systemic refusal kept for shape errors and an unreadable configuration | `test_business_bank_gate`, `test_business_bank_stage` (Neon's case; correct, scope, retract) |
| B4 | `executor.json` was `root:exec 0640`; the worker could not read it | `grant_config_read`: ACL `user:<ledger owner>:r--` on the file only, applied by `provision`; applied to the acceptance install and verified as `olo_hs` and the agent | `test_executor_isolation` (real OS identities) |
| B5 | Recall checked "ever owned the record" and not the fact's status | Exact-document check from the projection's own derivation; current stated scoped facts; derived items checked through their source facts | `test_recall` (Neon's reassignment and retracted-fact cases) |
| B6 | The post-retirement refresh was attempted once, in the same run, and lost on any failure | `hindsight_refresh_due` written with the deletion; `_refresh_owed` settles it by Olo's own completed refresh operations | `test_business_bank_stage` (HTTP 503, statistics outage, budget stop, new process, in-flight and stale refreshes) |
| B7 | Only no-model and stub-model runs | Real-model runs with `deepseek-flash`, synthetic data, owner-authorised $5 cap ($0.565 spent); A4 corrected in the specification | `HINDSIGHT_PROBE_REAL_MODEL.md`; its stub rehearsal found a name-gate defect (a name followed by "'s", a full stop or a hyphen was missed), fixed (`_NAME_TOKEN`) with `test_business_bank_gate` |
| NB1 | The operator commands read `hindsight_bank_id` only | `status`, `reconcile`, `retry --projection` cover both bound banks (`--bank`); `outcome` resolves an identifier | `test_cli_hindsight_banks` |
| NB2 | Identifier values compared as exact strings | Phone-shaped identifiers compared as digits, any punctuation, matching on the last seven or more digits | `test_business_bank_gate` |
| NB3 | `record_outcome` accepted any `sig:`/`ledger:`/`proposal:` prefix | The source must open on the exact path and be the counterparty's | `test_outcomes`, `test_timeline` |
| NB4 | The template kept tracing off and the discontinued model | Template matches `setup.sh`: `deepseek-flash`, thinking off, tracing on | `test_m3_config` |
| NB5 | A retraction without a scope became an unscoped version | A retraction inherits the fact's scope | `test_timeline` |

## 4b. Final remediation after Neon's re-audit

| Finding | Root cause | Correction | Regression evidence |
| --- | --- | --- | --- |
| R1 | `scripts/olo/x1/hindsight_probe.py` kept a fallback import of the removed `olo.m3.hindsight.client`; the build checks read tracked files only, and were run while it was untracked | Fallback removed; the build checks and `tests/olo/test_build_checks.py` run on a clean checkout of the committed candidate | `check_removed`, `test_build_checks` on the committed tree |
| R2 | The business models' refresh read the other model (`based_on`: one mental model, no memories), carrying retired text across a completed refresh, in both earlier runs; the trigger omitted `exclude_mental_models` | Both triggers set `exclude_mental_models: true` (with `refresh_after_consolidation`); `ensure_mental_models` updates a definition where it is absent or false; the earlier run-2 claim corrected | `test_business_bank_stage` (create, update, refresh on the corrected definition); `HINDSIGHT_PROBE_REAL_MODEL_R2.md` (3 runs) |
| Attribution | An email's retain context named the counterparty but not who sent it | `_signal_item` states `sender: the business · recipient: <contact>` for a sent email and the reverse for a received one, from the kind or payload direction (the rule its provenance label uses); `render_version` 2, so earlier renderings are replaced under the same document id and reconciliation finds them | `test_s5_pipeline::TestEmailRoles`; real-model attribution read in full, 0 errors in 3 runs |
| NB-R1 | The owed-refresh check compared timestamp text | Parsed UTC instants (`mental_models.utc_instant`) | `test_refresh_times_compare_as_instants_not_text` |
| NB-R2 | Held business-bank documents were not in a run's `attention_total` | Counted as `business_bank_held` among the operator items, the same holds health already reports | `test_a_held_document_counts_as_attention_in_the_run_health` |

## 4c. Technical remediation after Neon's second audit

Neon's technical-foundation audit returned FAIL (F1–F8 blocking, D1–D5). Fable decided four
architectural questions (specification §10 X1; D16–D20 above). Regressions:
`tests/olo/test_x1_remediation.py` — Neon's reproductions turned into the guaranteed behaviour;
28 of its 31 tests fail on `4112d85c8c` (the other three are contract tests of behaviour that
was already right) and all pass on the remediation.

| Finding | Root cause | Correction | Regression evidence |
| --- | --- | --- | --- |
| F1 | Each source's run projected both banks with no shared exclusion; manual commands took none | D16 | `test_x1_remediation::test_f1_*` (threads with separate connections; manual vs scheduled; superseded holder; every bank call under the lease; interrupted and dead holders), `test_cli_hindsight_banks` (busy) |
| F2/F5 | Ownership was inferred from spans of position: the change version in the previous counterparty's timeline opened the incoming counterparty's record and signal, and a late revision sorted into the wrong span; a holder's state was read from the previous holder's versions | D18 | `test_f2_*`, `test_f5_*`, `test_d4_*`; `test_counterparty_records`, `test_calendar_commitments`, `test_recall`, `test_timeline` updated to the decided rules |
| F3 | `recall_business` trusted tags: held documents, ghost profiles and stale server copies were admitted | `_BusinessAuthority` (D20) | `test_f3_*`, `test_recall` |
| F4 | Handle patterns matched prose; scoped handles, Unicode-dash and slash phones passed; any rendering error was reported as an unreadable configuration | D20 | `test_f4_*`, `test_business_bank_gate` |
| F6 | Caps and budget per bank; mental-model calls unguarded and unaccounted; refresh doubled | D17 | `test_f6_*`, `test_d3_*`, `test_business_bank_stage` |
| F7 | Desired set built per stored source (none with no signals); only some prefixes treated as unwanted; reconcile without the configuration classified `config:enforced` obsolete | `desired_all`; every unexpected business document queued, `contaminated` status and health condition; `projection_settings` records the configuration the scheduled projection renders, and reconcile refuses without it or with another | `test_f7_*`, `test_cli_hindsight_banks` |
| F8 | Signals were named by external id alone, which two sources may share | D19 | `test_f8_*` |
| D1 | Empty `owner:` accepted; a retraction could change scope; timestamps unchecked; version selection raced | References need a value; a retraction keeps the fact's scope; `checked_instant`; `write_transaction` (BEGIN IMMEDIATE) around select-and-write | `test_d1_*` |
| D2 | Exhausted retries grouped by document across banks; degraded mental-model work not reported | Grouped by bank and document; `mental_models_unavailable`, `mental_models_refresh_capped` and model operation outcomes degrade health | `test_d2_*` |
| D3 | Cancellation re-read the first page | Collect every page (`offset`, `total`), then cancel | `test_d3_*` |
| D4 | A Calendar reassignment stayed when recording its state failed | One savepoint around both | `test_d4_*` |
| D5 | A migrated `business_ref` was a nullable added column | `outcome_records` rebuilt once with the fresh DDL (rows counted) | `test_d5_*` |
| D18 (follow-up) | The Calendar stage decided a revision older than the record's newest as `stale_revision` and never offered it to the ledger, so a late revision was lost from its counterparty's history, contrary to decision 2 | A late Calendar revision is judged against what its own counterparty held at its provider time (`_current_as_of`) and recorded through the ledger's late path: history only, never current, no reassignment, alias or re-queue; the series read view takes the acceptance from the holder's own versions; the activity log labels late versions | `test_calendar_records_a_late_revision_under_its_own_counterparty`, `test_calendar_late_revision_is_judged_against_its_counterpartys_own_history`, `test_calendar_commitments::test_older_revision_delivered_late_never_rolls_back` (updated to the decided rule) |
| F1 (follow-up) | The fencing guarantee assumed a call shorter than the lease, but the Hindsight timeout is configurable and nothing enforced it | `request_bound_s` and the refusal in `FencedClient` | `test_fencing_refuses_a_request_bound_not_shorter_than_the_lease`; measured against a server that never answers (section 4d) |
| D18 (recurring) | After a reassignment an occurrence revision was decided against the business's acceptance of its series as the current holder's own versions showed it, so one dated between the original acceptance and the reassignment was `stale_revision`, applied only if Google sent another revision (characterised in section 4d) | Fable's recurring provider-record decision (specification, section X1): `_series_cover` reads the business's uninterrupted acceptance record-wide, the rule in force at the revision's time, and cites only the occurrence's own counterparty's series version (`_cited`); stamped with the acceptance's start. `requeue_misjudged_occurrences` re-queues, through `requeue_series_occurrences`, each revision the earlier reading left stale and the record-level one does not; the series read view is unchanged | `test_counterparty_records::test_a_reassigned_series_decides_its_new_customers_occurrences` (the characterised case, updated to the decision), `TestRecurringAcceptanceAcrossCounterparties` (holder's version cited, genuine interruption before and across a reassignment, rule in force at the revision's time, re-queued once) |
| F6 (follow-up) | A lost reply was adopted only while its server operation still ran, from any model's operations; and the owed refresh recorded no request for it, so after adoption both models were refreshed again (seen live, section 4d) | Adoption matches the server's `refresh_mental_model` operation by model id and creation time, in any status; the lost request's intent stands in the owed refresh until replaced by the adopted id; an HTTP error answer is a failed request, only no answer is unknown | `test_f6_a_lost_reply_is_adopted_even_when_its_operation_already_finished`, `test_f6_a_refresh_whose_reply_was_lost_settles_what_is_owed`; real-model run 2 (2 refresh requests, not 4) |

**Migration rehearsal** (`scripts/olo/x1/migration_rehearsal.py`, the deployed acceptance
database opened read-only and copied into a private temporary directory, deleted afterwards):
49 of 49 stored signal references rewritten canonically, 0 left in the legacy form, 0
provider-record versions without an openable original; the operations table rebuilt for the new
kinds with 42 of 42 rows kept; `business_ref` NOT NULL; a second run changed nothing; all 15
records' current state equals the pre-remediation X1 reading and the X0.5 reading.

## 4d. Real-model verification of the technical remediation

Owner-authorised on 2026-12-13 (real Hindsight 1.2.1, `deepseek-flash`, synthetic data, the
remainder of the original $5 budget). The pre-remediation deployment (`4112d85c8c`'s own code
and harness) was built and projected to a settled state, then upgraded in place on the same
server to this tree; two runs (`HINDSIGHT_PROBE_REMEDIATION.md`, raw JSON and logs beside it):

| Check | Result (both runs) |
| --- | --- |
| Signal-reference migration | 27 rewritten, 0 unresolved, idempotent, operations kept |
| Canonical re-retention, legacy retirement | Server equals the desired set in both banks; 46 `sig:<external id>` and the `:assigned` document retired with their memory units (56/55 → 0) and citing observations (72/73 → 0) |
| Ended marker, scoped recall | One `:ended` document, previous counterparty only, naming nothing of the incoming side; opens as its own original; the incoming handle refused to the previous counterparty; its recall returns nothing of the incoming side |
| Definition update | No model run: trace, operations and last refresh unchanged across three PATCHes |
| Mental-model operations | Every create and refresh recorded with the server's id and settled as the server reports; a lost reply adopted. Run 1 refreshed twice after a lost reply (corrected, F6 follow-up); run 2 refreshed once |
| Aggregate budget | Each bank under the budget, together over it: nothing submitted in either bank |
| Budget stop sweep | Work in flight on both banks cancelled on the server; recovery afterwards |
| Fencing | A paused holder made no request once the successor held the lease; the successor resubmitted nothing |

Spend: $0.711 at Olo's prices ($0.14 billed by DeepSeek); cumulative against the $5 budget
$2.038 at Olo's prices. The client's worst-case call time was measured against a server that
never answers (about 33 s at the default 30 s timeout).

## 4e. Final technical corrections after Neon's re-audit of `5866204a20`

Neon's technical re-audit verified F2–F8, D1–D5 and Fable's recurring-series decision, and found
F1's fencing incomplete at the stage boundary (R1, blocking) plus three smaller defects. All four
are corrected deterministically; no model was run.

| Finding | Defect | Correction | Regression (`tests/olo/test_x1_stage_fencing.py`, each red on `5866204a20`) |
| --- | --- | --- | --- |
| R1 | `LeaseLost` derives from `Exception`, so the stage's broad handlers swallowed it; olo.db bookkeeping was written without the lease. A holder whose lease was taken mid-stage overwrote its successor's confirmed outbox rows to `failed` (ADV 1a), left a submitted `intent:` row that held the owed refresh for an hour (ADV 1b), recorded a bogus consolidation failure (ADV 1c), and its release ignored that its run had been abandoned | Every write the stage makes for either bank (outbox, operations, intents, settlements, holds, enforced configuration, budget window and usage, retirements, owed refresh, binding, reconciliation) opens its transaction with `begin_held`, which renews the lease inside it and rolls back on `LeaseLost`; every broad handler in `olo/projection.py` and `olo/hindsight_reconcile.py` re-raises `LeaseLost` first; a request refused by the fence records nothing; `projection_lease` raises `LeaseLost` when the run it releases was abandoned | `test_r1_a_superseded_holder_never_overwrites_its_successors_outbox`, `…_leaves_no_intent_that_blocks_the_owed_refresh`, `…_records_no_consolidation_failure` (a holder paused inside `_submit`, `_refresh_owed`, `_consolidate` while a successor takes the expired lease); `test_x1_remediation::test_f1_a_superseded_holder_stops_before_its_next_call` now also requires the release to raise |
| R2 | A lost refresh reply whose server operation a budget stop cancelled before adoption was skipped by adoption (the sweep had recorded it as an unrecorded `server` operation), so the intent stayed submitted until the request timeout | Adoption also matches an operation the sweep recorded; the intent takes it over, settled as the sweep recorded it, and the owed refresh is requested again once the budget allows | `test_r2_a_lost_refresh_reply_swept_by_a_budget_stop_is_adopted` (the counterparty bank's stop sweeps the business bank first) |
| R3 | `business_profile_versions.source_handle` was not in the canonical-signal migration | Added to `REFERENCE_COLUMNS`: rewritten, or marked legacy and reported in health | `test_r3_the_business_profiles_signal_reference_is_migrated` |
| R4 | Manual reconciliation held the lease but called Hindsight through the bare client and wrote unfenced | `hermes olo hindsight reconcile` passes `FencedClient` and the lease to `reconcile_bank`; a lost lease ends it with a message and nothing recorded | `test_r4_manual_reconciliation_is_fenced` |

## Limitations

* **Mental-model refresh after a deletion** settles only when Olo's own refresh operations
  complete; a model Hindsight cannot generate keeps the refresh owed (reported in health, retried
  within the budget).
* **Name matching** is by full display or organisation name. A fragment (a first name alone) is
  not matched, so an unscoped fact using only a first name is not held. Phone numbers are matched
  by their last seven or more digits; a number written in words is not.
* **Mental models after a deletion.** In both first real-model runs a business mental model kept
  a retired owner policy across a completed refresh (run 2's paraphrase was missed by a literal
  scan and first reported as absent), because each model's refresh read the other model.
  Corrected with Hindsight's `exclude_mental_models` trigger option (section 4b). Olo's
  refresh-settled test still reads Hindsight's report that a refresh completed, not the text it
  produced. No bank-rebuild fallback is implemented.
* **Attribution.** An email's context states its sender and recipient from the signal's
  direction (section 4b); the model's extraction is still the model's, so attribution in learned
  memory is advisory. Three runs showed no misattribution; that is a measurement on one corpus,
  not a guarantee. An email with no verified counterparty names its recipient or sender as
  "not identified"; call transcripts keep their earlier context.
* Hindsight entities are bank-wide; a contact id named only by retired documents stays in the
  counterparty bank's entity list with zero mentions. No X1 path reads that list, and the
  business bank receives no entities.
* The historical benchmark driver `scripts/olo/m3/b5_live/driver.py` still reads the pre-X1
  table; historical benchmarks are out of scope.
* The deployed production Hindsight has been crash-looping since 2026-12-10 and was not touched;
  live verification used disposable servers of the same build.
* **Budget** (D17) is bounded overshoot, not an absolute cap: work already authorised and in
  flight when observed spend reaches the budget may still be billed. Only a provider spending
  limit is a hard ceiling. Correcting a mental model's definition passes the guard and is not an
  operation: in Hindsight 1.2.1 `PATCH /mental-models/{id}` is a synchronous database write (a
  local ONNX embedding when the name or content changes) that runs no model and queues nothing —
  read in its source and verified live (section 4d: LLM trace, operations list and last refresh
  unchanged across three updates). A changed `source_query` takes effect at the next refresh,
  which is accounted. A mental-model request whose reply was lost is matched to the server's
  `refresh_mental_model` operation for the same model created after the intent, in any status;
  it stands for the request in the owed refresh, so the models are not refreshed twice. One
  the server never created is settled `lost` after the timeout and the refresh requested again.
  Olo's budget prices (`olo.hindsight.budget`, $0.30 / $1.20 per million tokens) overstate
  what DeepSeek billed by several times (section 4d), so the budget stops early.
* **The lease's fencing** holds while a single Hindsight call (with its retries) is shorter than
  the lease's time to live (900 s); every call renews it, and a client whose worst-case call
  (`HindsightClient.request_bound_s`, about 64 s at the default 30 s timeout) is not shorter
  than the lease is refused. The bound assumes the server does not trickle its answer (socket
  timeouts are per operation) and that the wall clock does not jump; work the server accepted
  keeps running after a holder stops, and the successor finds it in the operations table.
  Every write of the projection stage and of manual reconciliation holds the lease in its own
  transaction (section 4e). Between a write and the Hindsight call that follows it a holder
  holds a freshly renewed lease, so only a pause longer than the lease (900 s) at that point
  could leave the write behind it: a submission recorded but not sent is settled lost by the
  successor and resubmitted, and a mental-model intent recorded but not sent is settled lost
  after `operation_timeout_minutes`. The manual `retry` command and `setup` hold the lease for
  one short write each and do not renew it inside that write.
  Usage-statistics reads (the guards) are not fenced: they change nothing. Projection runs
  appear among recent runs in `hermes olo status`, under `projection:<business id>`.
* **Recurring series across a change of counterparty** (decided by Fable, section 4c
  "D18 (recurring)"). The coverage stamp may precede the occurrence's counterparty's own
  association with the series; Fable accepted this disclosure. The recurrence rule in force at
  an occurrence revision's time is read from the newest applied series version at or before it,
  whoever held the series. An occurrence whose counterparty held the series only before a
  genuine interruption has no eligible version: it is decided as an event of its own and waits
  for that counterparty's next series version, whose acceptance re-queues it. The one-time
  re-queue of revisions stale under the earlier reading re-examines, at each commitment stage,
  the occurrence revisions still `stale_revision` with no record of their own; a genuinely
  stale one is never re-queued.
* **Executor read view.** Unchanged code; the migration rewrites `notes` to canonical handles,
  which changes the ledger basis of every migrated record, so a proposal pending across the
  upgrade is refused as stale (fail closed).

## 5. Governance from X1

Implementation → Neon audit → remediation and re-audit → Fable sign-off → GPT reconciliation →
owner approval and freeze. Neon audits; Fable is the architect. The implementer cannot authorise
a deviation: an unexpected architectural decision is stopped and reported to GPT.
