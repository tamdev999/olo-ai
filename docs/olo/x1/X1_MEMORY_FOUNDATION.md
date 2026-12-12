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
| D11 | Retirement: a document of `ledger:`, `fact:`, `bc:`, `outcome:` (counterparty bank) or of the business prefixes, tracked in the outbox and no longer desired, is deleted from its bank (`hindsight_retirements`); so is any business document reconciliation finds on the server unwanted and untracked (`hindsight_pending_retirements`: an orphan outcome document, for one). Every business-bank deletion records, in its transaction, that the mental models owe a refresh (`hindsight_refresh_due`), cleared only when Olo's own refresh of every model, requested after the deletion, has completed and each model reports content refreshed since — retried each run within the budget, the refresh cap and the operation timeout, and surviving every failure, stop and restart. Signal documents are never retired | Superseded and legacy interpretations must stop being recallable, including derived memory (deleting a source deletes the observations citing it: verified live) and mental models (B6) |
| D12 | Business-bank strategy `business`: chunks extraction (verbatim, no model at retain), observations on; consolidation scoped to `olo:business`; business documents count against the prose caps because consolidation sends them to the model | Consolidation on the business bank with the existing cost controls |
| D13 | Mental models `olo-business-operations` and `olo-owner-responses`, tags `[olo:business]`, `refresh_after_consolidation: true`; created or corrected each business run; a server that cannot generate them is reported `unavailable` | §5 "initial mental models"; Olo never writes their content |
| D14 | Recall: scope by tag with `all_strict` only, then recheck each item against olo.db: a provider-record document only if the projection's own derivation gives that exact document to that counterparty (`olo.projection.ledger_document_owners`); a fact only while its current version is stated and in scope; an outcome under the identifier its record holds; a derived item only if every source memory it cites comes from a document that passes. Provenance from the source document, `learned` for observations and mental models; anything else dropped and counted | Verified live: non-strict modes also return untagged memories; B5: stale tags or metadata must not decide scope |
| D15 | `signal_resolution.commitment_id/commitment_version` keep their names (they link a signal to the provider-record version it produced) | Renaming the S2 tracking columns is outside the mandate's rename; documents and metadata use `provider_record_*` |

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

## 5. Governance from X1

Implementation → Neon audit → remediation and re-audit → Fable sign-off → GPT reconciliation →
owner approval and freeze. Neon audits; Fable is the architect. The implementer cannot authorise
a deviation: an unexpected architectural decision is stopped and reported to GPT.
