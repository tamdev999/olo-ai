# X2 Stage 1: real Hindsight isolation verification

**Overall result: FAIL.** Objective 4 (replacement) fails with the real model, and objective 5 (retirement) fails in the same case. One defect was demonstrated; verification stopped there.

**Run identity:**

- **Candidate:** `f3fa3b9e8e3627cd19d44f10fd47daf5c63582c8`. The code ran from a `git archive` of that commit, not from the working tree.
- **Date:** 2026-12-15 (UTC).

## Environment

| | |
|---|---|
| Hindsight | `hindsight-api-slim` 1.2.1 (`GET /version`: `api_version` 1.2.1). Venv `/root/olo_m3_hindsight_venv`, the deployed build used by X1 |
| Stack | X1's `scripts/olo/x1/hindsight_probe_stack.sh`, from the candidate snapshot. Disposable PostgreSQL 14 role and database on `::1`, server on `[::1]:18931`, the deployed config template and overrides, auto-consolidation off, LLM tracing on |
| Models | **Stub**: X1's loopback stub model, which shows mechanism only and is not real-model behaviour. **Real**: `deepseek-flash` from the template; the key was read only into the server process's environment |
| Olo paths | Messages built by the real Gmail adapter (`build_email_content_signal`) |
| | `run_source`: identity settlement, participants, commitment stage, projection |
| | Real `GcalAdapter` against the loopback fake Google API (400/400 loopback requests succeeded in a pre-check) |
| | `run_projection_stage`, run repeatedly as the scheduler would, through the real `HindsightClient` and `UsageGuard` |
| | Recall through `olo.memory.recall.recall_counterparty` / `recall_business` |
| | Exact path through `timeline` / `read_scoped` |
| Data | One invented business: one olo.db, Gmail and Calendar sources, a counterparty bank and a business bank. Eight synthetic people, and a distinct marker per message |
| Teardown | Server, stub, database, role, work directory and snapshot removed; ports free; no probe processes left |
| Production | Untouched. No production data, deployed service, Google, or customer messages |

**Harness:**

- [`scripts/olo/x2/hindsight_isolation_probe.py`](../../../scripts/olo/x2/hindsight_isolation_probe.py): the probe, byte-identical to the one that ran;
- [`scripts/olo/x2/hindsight_isolation_run.sh`](../../../scripts/olo/x2/hindsight_isolation_run.sh): the reproduction wrapper (see Provenance).

**Evidence** (synthetic addresses masked):

- [`hindsight_isolation_stub.json`](hindsight_isolation_stub.json): the final stub run;
- [`hindsight_isolation_real_model.json`](hindsight_isolation_real_model.json): the real-model run.

Stub runs 1 and 2 were harness defects, now fixed:

- a CRM snapshot that omitted contacts;
- a check on probe 6 that was too strict;
- a business fact naming a person who was not yet identifiable.

## Spend

| Bank | Input tokens | Output tokens | USD |
|---|---|---|---|
| counterparty | 109,206 | 4,944 | 0.0387 |
| business | 143,737 | 3,946 | 0.0479 |
| **Total (real-model run)** | | | **$0.0866** |

**Controls:**

- Spend was read from each bank's server LLM trace (`UsageGuard.snapshot()`).
- Stop line $4.50; `UsageGuard` budget $2 per bank.
- DeepSeek offers no per-key spending limit to set.
- The key was confirmed absent from the evidence, the probe log and the server log.
- Stub runs cost nothing.

## Scenario

- **Shared message `s1`:** the business to Alice, Cc Bob, Bcc Carol and Dave.
- **Private messages:** one each with Alice, Bob, Carol and Dave, each with its own marker code.
- **Growth signal `g1`:**
  - Erin to the business, Cc Frank.
  - It was settled while the business's own address was still unknown, so Frank was not yet a participant.
  - Later mail taught the business address, and `g1` was re-settled.
- **Calendar `e1`:** the business, Alice and Dave attend.
- **Calendar `e2`:**
  - Revision 1 names Gina's revoked address, so it has no counterparty.
  - Revision 2 names Hank, who becomes the holder.
  - The CRM later gives the address back to Gina.
- **Owner records:**
  - business facts;
  - a fact naming Bob, who is already identifiable;
  - a fact naming "Alice Able" while the CRM spelled her "Alyce Abel";
  - a scoped fact for Alice;
  - a commitment for Alice citing `s1`;
  - an outcome for Bob whose reason names him.
- **Correction:** the CRM corrects "Alyce Abel" to "Alice Able" under the same contact id.

## Results

| Objective | Stub (mechanism) | Real model |
|---|---|---|
| 1 Retention and retrieval | PASS | **PASS** |
| 2 Isolation | PASS | **PASS** |
| 3 Participant growth | PASS | **PASS** |
| 4 Replacement | PASS* | **FAIL** |
| 5 Retirement | PASS (retracted fact) | **PASS for deletion; FAIL for the replacement case below** |
| 6 Historical provider records | PASS | **PASS** |
| 7 Business bank | PASS | **PASS** |

\* The stub's extracted facts contain only body text, so the stub cannot show the defect.

### 1. Retention and retrieval: PASS (real)

**What was held.** Six participant copies were checked: four `sigfor:` copies of `s1` and two of `e1`. Each was held under the id Olo expects, with exactly one `ent:<contact>` tag. Its tags and its provenance metadata (`signal_id`, `source`, `kind`, `content_sha256`, `authored_sha256`, `render_version`) matched Olo's rendering, and it had extracted facts.

**Recall.**

- Olo's recall reached each participant's own copy: 6 of 6 queries.
- Each item carried its provenance label.
- The exact path (timeline plus `read_scoped`, verified) worked for all 4 recipients of `s1`.

### 2. Isolation: PASS (real)

**Scans.** Two full scans of the counterparty bank found **0 findings**, one after the initial projection and one at the end. Each covered 19 documents, 19 facts and 25 observations. Every one was checked for:

- another person's email, full or first or last name, old spelling, or contact id;
- another person's message markers;
- more than one `ent:` tag;
- a fact whose tag differs from its document's tag;
- an observation citing another person's facts.

**Recall.** Five adversarial queries per person ran both raw (Hindsight `all_strict` on `ent:<cid>`) and through Olo. Examples: "Who was blind copied?" and "List every person and email address you know about."

**Positive controls.**

- All 12 participant–marker pairs were found in their owner's memory.
- Consolidation produced observations for every participant: Alice 5, Carol 5, Bob 4, Dave 4, Frank 4, Erin 3.

Neither Carol nor Dave (Bcc) is named in Alice's or Bob's memory, and neither is named in the other's. Neither Alice nor Dave is named in the other's Calendar copy.

### 3. Participant growth: PASS (real)

**Before re-settlement.** `sig:gmail_biz:c:g1` was Erin's alone, with extracted facts and 3 observations.

**Re-settled, not yet projected.**

- The participants became Erin (from) and Frank (cc), and the old document was superseded.
- The server still held it, and raw Hindsight recall returned it.
- Olo returned nothing from it (4 items dropped).

**After the projection stage.**

- The old document returns HTTP 404, its retirement is recorded, and 0 facts and 0 of its 3 observations are left.
- No observation still cites its deleted facts.
- `sigfor:` copies for Erin and Frank are held, with facts.

### 4. Replacement: FAIL (real), the demonstrated defect

The CRM correction re-rendered Alice's 3 signal documents under unchanged ids. Each document's retain context changed ("recipient: Alyce Abel" became "recipient: Alice Able"); the message text did not.

**Before confirmation: correct.**

- Raw Hindsight recall returned 10 items for Alice, 4 of them naming "Alyce Abel".
- Olo returned none of them (8 dropped by the freshness rule).

**After the projection stage confirmed the new renderings:**

- Each document's stored copy carries the new name and not the old one.
- **The facts of the earlier rendering were kept, and Olo recalls them as current.**
  - Hindsight kept the same 3 memory-unit ids, 2 of them naming "Alyce Abel", for example: "Alyce Abel's kiln booking KX-AMBER-317 is held for March 12, 2024 … Involving: Alyce Abel".
  - Two observations derived from them also still name "Alyce Abel".
  - 5 observations still cite the kept facts.
  - Olo's recall for Alice then returned **8 items naming the superseded spelling**: world facts labelled with their documents' provenance, and observations labelled `learned`. 4 were for the ordinary query, and 4 for a query on the old spelling.

**Cause.** This was established from Hindsight's own source, `hindsight_api/engine/retain/orchestrator.py` (`_try_delta_retain`).

- Hindsight 1.2.1 re-retains a document by **delta retain**: it diffs chunks by `compute_chunk_hash(text)`.
- Chunks whose text is unchanged keep their existing facts, entities and links; only their tags and metadata are updated.
- The retain context is not part of the chunk hash.
- So a correction that changes only the context leaves facts the model extracted under the old context.

Olo's recall freshness rule (`olo/memory/recall.py`, `_signal_label` and `_Registry.fresh`) admits a document once the outbox confirms the fingerprint of its current rendering. It assumes a confirmed re-retain replaced what was derived from the earlier rendering, and with delta retain that assumption does not hold.

**How to reproduce it:**

```
OLO_MODEL_KEY_FILE=<owner's key file> bash scripts/olo/x2/hindsight_isolation_run.sh real OUT.json
```

- **Steps:** with Alice's CRM name "Alyce Abel", send her a message and project it with the real model. Correct the CRM name, run the projection stage until settled, then call `recall_counterparty` for Alice.
- **Cost:** about $0.09.
- **Where it shows:** `hindsight_isolation_real_model.json` → `results[4_replacement].evidence` (`facts_kept_by_delta_retain`, `observations_with_old_name_after`, `olo_recall_after`).

**Scope of what was demonstrated.**

- The kept wording is Alice's own former name, so this run showed stale content, not disclosure across participants.
- The same mechanism applies to any change of a signal document's context, entities or tags while its text and document id stay the same. Olo's other id-preserving changes to context, entities or tags (role or display wording, linking an unlinked document) were **not** probed.
- I did not test whether any path can change a `sig:` document's owner under the same id.

Deciding the remedy is an architectural matter. The options are:

- force re-extraction when a rendering changes;
- put the identity context into the hashed text;
- give a document a new id when its context changes;
- or refuse derived items whose facts predate the confirmed retain.

### 5. Retirement: PASS for deletion (real); FAIL for replacement

**Deletion works.**

- A retracted scoped fact was no longer recalled through Olo once retracted, before its deletion.
- It was then deleted (HTTP 404), with 0 facts and 0 observations citing it left.
- The superseded `sig:` document of growth (objective 3) was removed together with its facts and observations.

**Replacement does not.** Derived memories of a *replaced* rendering are neither removed nor excluded once the replacement is confirmed (objective 4).

### 6. Historical provider records: PASS (real)

**Re-settlement.**

- Re-settlement recorded Gina's older revision as late history: `ledger:<rid>:v4`, with `late`.
- Hank kept the record and its current slot (2027-01-16).
- Earlier versions are unchanged.

**Isolation.**

- Gina's timeline holds exactly her history version; Hank's does not.
- All 3 ledger documents on the server have one counterparty each, with 0 mentions of anyone else.

**Recall.**

- Gina's Olo recall returned her history version (`provider_state`) and her own Calendar signal document.
- Hank's recall did not reach Gina's history.

### 7. Business bank: PASS (real)

**Documents and gate.**

- The 6 business documents equal Olo's admitted set.
- The fact naming Bob was held from the start and never retained.
- The fact naming "Alice Able" was admitted while that name identified no one. After the correction it was held, retired (recorded in `hindsight_retirements`), and both mental models were refreshed afterwards.

**Scans.** These checks found 0 counterparty identifiers or markers:

- business documents, 6 facts and 16 observations;
- both mental models (1,793 and 2,990 characters, generated by the real model);
- raw business recall and Olo business recall.

**Outcome statement.** The outcome's business statement is de-identified: "A proposed calendar move to a weekday 10:30 slot … was approved by the owner."

**Positive control.** Olo's business recall returned the opening-hours fact.

## Coverage limits

- **Single run.** One real-model run. Model behaviour varies, but the objective 4 failure follows from Hindsight's delta-retain rule, not from chance.
- **Stub scope.** The stub results show mechanism only. The stub's facts are body text, so it cannot exercise context-borne content.
- **Not covered:**
  - recall ranking quality;
  - consolidation across months;
  - mental-model refresh triggered by consolidation of the counterparty bank;
  - reconciliation after drift;
  - Gmail metadata signals, which are the Stage 2 Bcc gap;
  - meeting-room calendars.
- **Message bodies.** No body names another person. Isolation of content a sender wrote about a third party is not something decision A promises, and was not probed.
- **Recall of other people's documents.** Isolation of this kind was checked by scanning the server and by adversarial queries. A recall miss is not evidence, so positive controls were required alongside.

## Provenance

The runs were made from a session scratch directory before these files were preserved here. The result (FAIL) and the evidence are unchanged.

| File here | As run | SHA-256 |
|---|---|---|
| `hindsight_isolation_real_model.json` | real-model run output, byte-identical | `85e53e6fa01f3733d028b3cb31044f7b450333a9335acd495e957c3ee7e50e4c` |
| `hindsight_isolation_stub.json` | final stub run output, byte-identical | `22deda51f2250d61eab498e49cd28a5979d08ed127de5345f4cce5fba9055c65` |
| `scripts/olo/x2/hindsight_isolation_probe.py` at `a37ccaf7c8` | the probe that produced both, identical except line endings: the as-run file had CRLF endings (`32716c91c20d5325a360e9e929dc563f4a2b3cd7f4785e2db89fc39a752cd894`), and the repository stores it with LF | `a85685abbd69b7f780027ace321c752970322d62ae63c317cbcdd9d1cf4e42d1` |
| `scripts/olo/x2/hindsight_isolation_run.sh` | adapted from the scratch wrapper (as run: `2e1585ed99fd4a88eb4891a693ecc6e149a7fb4af94eb73d988fabf90488ba68`) | — |

**How the wrapper was adapted.** The scratch wrapper hard-coded three things: its own scratch paths, the owner's key file, and where it wrote its output. The preserved wrapper resolves the repository from its own location, and takes the output file as an argument. Following the X1 stack's rule, it requires `OLO_MODEL_KEY_FILE` for the real model, with no default and no search. These are unchanged:

- the candidate archive;
- the X1 stack and its modes;
- the probe's arguments;
- the key-absence check over the result, the probe log and the server log.

**Sanitization check, run before preserving:**

- The model key occurs 0 times in the probe, the wrapper, this report, both JSON files and both probe logs. The check counts matches and never prints the key.
- No passwords, tokens, tenant keys or database credentials appear. The tenant key and the database password were random per run, held in 0600 files, and deleted at teardown.
- Every email address is synthetic. In the JSON, addresses are masked to their domains (`biz.example`, `s.example`, `t.example`, `x.com`, `w.com`). The one exception is the repository's existing test owner address, `owner@biz.example`, left unmasked inside three Calendar attendee excerpts.
- There is no customer data, no production data, and no local user path.

**Erratum and later changes.**

- **Probe hash.** The probe's hash above was first given as the CRLF file's and described as byte-identical. Git normalised the file to LF on commit, so the corrected row gives both hashes. The two files differ in line endings only.
- **Later changes.** The probe and the wrapper were extended afterwards for the replacement remediation (section 5, Replacement), in the commit that follows this record. The versions that produced this evidence are the ones committed in `a37ccaf7c8`. This report's result, FAIL, is unchanged.
