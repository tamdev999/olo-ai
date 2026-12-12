# Hindsight probe before X1 (deployed build, synthetic data)

Raw results: `docs/olo/x1/hindsight_probe_before.json` (mode A then mode B, one object per check).
Probe: `scripts/olo/x1/hindsight_probe.py`. Stack: `scripts/olo/x1/hindsight_probe_stack.sh`.
Loopback stub model: `scripts/olo/x1/hindsight_stub_llm.py`. Run 2026-12-12 (UTC).

## Environment

| Item | Value |
|---|---|
| Hindsight | `hindsight-api-slim` 1.2.1 (`GET /version` reports `api_version` 1.2.1), fork `tamdev999/olo-persistentmemory` @ `0eb02d8c41`, venv `/root/olo_m3_hindsight_venv` (Python 3.14) |
| Config | `config_option_b.env.template` from commit `c24a7c713c`, plus the deployed overrides: `LLM_PROVIDER=none`, `ApiKeyTenantExtension` with a random per-run tenant key, `ENABLE_AUTO_CONSOLIDATION=false`, ONNX `intfloat/multilingual-e5-small` from `/var/cache/huggingface` (`HF_HUB_OFFLINE=1`), reranker `rrf` |
| Database | System PostgreSQL 14.25 (pgvector 0.7.4). A disposable role and database `olo_x1_probe` with `vector`, `pg_trgm` and `btree_gin`, dropped after each mode |
| Olo code imported | A `git archive` snapshot of `c24a7c713c` (X0 HEAD): `olo.m3.hindsight.client`, `olo.projection.prepare_bank`, `olo.hindsight_reconcile`. The working tree was being changed by another process during the run (`olo/m3/hindsight/*` moving to `olo/hindsight/*`), so the probe was pinned to the commit. The probe imports either layout |
| Network | Everything is on the IPv6 loopback `::1`: PostgreSQL, Hindsight (port 18931) and the stub (port 18932). Inside this WSL distro, IPv4 loopback connections are relayed through Windows. A connection to 127.0.0.1:5432 hung, and Hindsight on 127.0.0.1 began resetting connections after about 300 requests. Nothing left the host |

Mode **A** is the deployed configuration (LLM provider `none`), with Olo's `prepare_bank`, which registers `structured-no-llm` and `prose` and turns auto-consolidation off.
Mode **B** is the same configuration, except that the LLM provider is `openai` pointed at a loopback stub (`HINDSIGHT_API_LLM_BASE_URL=http://[::1]:18932/v1`, `LLM_STRICT_SCHEMA=true`).
The stub answers each request from the JSON schema or tool definitions Hindsight sends.

> **Every mode-B result for LLM-driven features (fact extraction, consolidation/observations, reflect, mental-model refresh): mechanism verified with a loopback stub model; not real-model behaviour.**

The stub's consolidation policy is deliberately adversarial:

- every observation offered in a consolidation request's candidate pool is marked `repeats`;
- if a pool ever held another counterparty's observation, evidence would be attached across scopes, and the probe would see it in `source_memory_ids`.

Ownership of every returned item is decided by exact ids and tags (document id, memory-unit id, source-fact ids, chunk id, entity name). The probe never reads text to decide ownership.

## Verdicts

| # | Check | A (deployed) | B (stub model) |
|---|---|---|---|
| 1 | Version, routes, multi-bank | PASS | PASS |
| 2 | Counterparty-scoped retain/recall | PASS | PASS |
| 3 | Stable document replacement | PASS | PASS |
| 4 | Removal | PASS | PASS |
| 5 | Reconciliation readback | PASS | PASS |
| 6 | Derived memory (observations) | OBSERVED (none possible) | PASS (stub) |
| 7 | Mental models | OBSERVED (refresh needs an LLM: HTTP 500/400) | PASS (stub) |
| 8 | Bank-level config | OBSERVED | OBSERVED |

## Checks

**1. Version and capabilities.**
`/version` returns `api_version` 1.2.1 with features `observations=false` (in A), `bank_config_api=true`, `store_document_text=true` and `worker=true`.
`/openapi.json` lists 86 paths. The relevant routes, by OpenAPI tag, are recorded in `routes_by_openapi_tag`.

Authentication: a wrong key and no key both get 401; the tenant key gets 200.

Two banks under one tenant key each held a document with the same id (`sig:probe-same-id`) and different content:

- each bank's listing and recall returned only its own document (different `content_hash`);
- `DELETE /banks/{id}` of one bank (200) left the other intact.

**2. Counterparty-scoped retrieval.**
One bank held:

- Alpha and Beta signal and ledger documents, tagged and shaped like Olo's (`ent:<cid>`, `ym:2026-11`, `kind:ledger.state`, `ledger:current`, `observation_scopes [[ent,"ym:*"],[ent]]`, `entities [{cid}]`, `resolve_entities=false`, `structured-no-llm`);
- one document per counterparty that also names a shared entity, "Supplier Gamma";
- an untagged document, and an unlinked document (`ym` tag only).

Alpha-scoped recalls (`tags=["ent:cid_probe_a"]`) used three queries: Beta's distinctive fact, the shared entity, and a generic query. Each ran under every `tags_match` mode and under a `tag_groups` leaf.

- No Beta item appeared in any of them: not in results, `source_facts`, `chunks`, document ids or entity names. This includes graph expansion through the shared entity.
- `any` and `all` also return **untagged** memories. `any_strict` and `all_strict` do not.
- `exact` returned nothing, because it requires a memory's whole tag set to equal the filter.
- With no filter, recall returns everything (A, B, untagged, unlinked).
- Entity rows are bank-wide. `GET /entities` with no filter lists `cid_probe_a`, `cid_probe_b` and "Supplier Gamma" (mentioned twice). With `tags=ent:A&tags_match=all_strict` it lists only `cid_probe_a` and "Supplier Gamma", with a mention count of 1. `GET /entities/graph` is scoped the same way.
- The recall `entities` field names only entities of returned results. A shared entity's name therefore appears in both scopes (it carried 0 entity observations).

**3. Stable document replacement.**
`sig:probe-a-repl` V1 was replaced by V2: different content, `ledger:current` changed to `ledger:superseded`, and metadata `version` changed from 1 to 2. After the replacement:

- the listing has one row, with `content_hash` equal to sha256(V2) and V2's tags and metadata;
- `GET /documents/{id}` returns V2 `original_text`;
- the V1 memory-unit id is gone and a new unit id holds V2;
- the chunk text is V2's;
- recalls for V1's fact, scoped and unscoped, returned no V1 unit, chunk or source fact;
- `/documents/{id}/history` keeps two `retain` entries (operation records with counts) and no V1 text.

Chunk ids are `<bank>_<document_id>_<index>`, so V1 and V2 share a chunk id.

**4. Removal.**
`DELETE /documents/{id}` returned 200 with `memory_units_deleted`. After the delete:

- GET on the document returns 404, and so does `/chunks`;
- no unit is left and nothing is recallable;
- `/history` still returns the operation log, with counts only;
- an entity named only by the deleted document **remains**, with `mention_count` 0.

In mode B, deleting or replacing a source document deletes the observations derived from it (see check 6).

**5. Reconciliation readback.**
`olo.hindsight_reconcile.server_documents` returned every document, and returned `None` for an unknown bank (404).
Each row carries `id`, `tags`, `document_metadata`, `updated_at`, `content_hash` (sha256 of the content), `created_at`, `retain_params`, `memory_unit_count` and `text_length`.
`_matches(server_row, item_sent)` was true for every retained document.

**6. Derived memory.**

Mode A:

- a `prose` (concise LLM extraction) retain cannot complete: the task fails with `LLMNotAvailableError` and is re-queued for retry. The probe cancelled it after 20 s;
- consolidation operations report `completed` but produce no observations;
- structured memories stay `pending` (2 before and 2 after a bank-wide run).

Mode B (stub):

- prose documents for Alpha and Beta were consolidated with Olo's scope `[["olo:prose"]]`;
- every observation carries exactly one counterparty's tags (`[ent:<cid>, ym:2026-11]`) and only that counterparty's source facts;
- the probe matched the content of each of the 8 consolidation requests made during the two prose rounds. In each one, the new facts and the candidate observation pool came from a **single** counterparty. The adversarial `repeats` therefore never crossed scopes. Later reconsolidations and the bank-wide run were checked through the resulting observations' source ids (no mixed-owner observation), not through their requests;
- Alpha-scoped `types=["observation"]` recall under `any`, `all`, `any_strict` and `all_strict` never returned a Beta-derived observation;
- `/observations/scopes` lists one scope per counterparty.

Lifecycle:

- replacing (or deleting) a source document **immediately deletes** every observation citing it. This includes an observation that also cited a second, untouched fact;
- the untouched fact goes back to `pending`, and the next consolidation recreates an observation from the remaining facts;
- no superseded observation was recallable at any point.

A bank-wide consolidation (no scope) **consumed `structured-no-llm` memories** (their strategy says `enable_observations=false`): 5 observations cited ledger memories, and pending structured memories went from 2 to 0. They were still scoped per counterparty.

**7. Mental models.**

Mode A: `POST /mental-models` returns HTTP 500 "Mental model refresh requires an LLM provider", and `/refresh` returns 400.

Mode B (stub), on bank `…-biz`, with tag `scope:business`:

- creating a model starts a `refresh_mental_model` operation;
- with `trigger.refresh_after_consolidation=true`, the next consolidation refreshed it **automatically**: `last_refreshed_at` advanced and the content changed to include the new memory;
- with `false`, consolidation left the model untouched and set `is_stale=true`. An explicit `POST …/refresh` then refreshed it and changed its content;
- content cannot be set verbatim:
  - a `content` field on create is ignored;
  - a PATCH carrying only `content` returns **404** "not found" (no updatable field);
  - a PATCH with `name` plus `content` renames the model and leaves its content unchanged;
- a model refresh also reads the bank's other mental models (`based_on.mental-models`);
- a model tagged `ent:cid_probe_a` in a bank holding both counterparties based its refresh only on Alpha's memories and observations.

**8. Bank-level config.**

- `GET/PATCH/DELETE /banks/{id}/config`. PATCH takes `{"updates": {...}}` and returns `{bank_id, config (resolved), overrides}`.
- A fresh bank has no overrides. Olo's prepared bank holds `retain_strategies` overrides: `structured-no-llm` is `{chunks, enable_observations:false}` and `prose` is `{concise, true}`. `enable_auto_consolidation:false` is the server default here.
- `enable_observations` and `enable_auto_consolidation` are per-bank overrides. In mode A, `enable_observations=true` is accepted and resolves to true, although no LLM exists.
- Static fields (for example `llm_provider`) are refused with 400; 60 fields are configurable.
- A `retain_strategies` PATCH **replaces the whole key**. After PATCHing `probe-a` and then `probe-b`, only `probe-b` remained.
- A retain naming an unregistered strategy completes silently (the strategy name is kept in `retain_params`).
- `DELETE /config` clears every override.

## API facts for a two-bank projection (1.2.1)

All paths are under `/v1/default`, with `Authorization: Bearer <tenant key>`.

- **Bank:**
  - `PUT /banks/{id}` with `{}` creates the bank (200), and `DELETE /banks/{id}` deletes it;
  - `GET /banks` lists banks;
  - `PATCH /banks/{id}/config` with `{"updates": {"retain_strategies": {...whole map...}, "enable_observations": bool, "enable_auto_consolidation": bool, "default_observation_scopes": ...}}`.
- **Retain:** `POST /banks/{id}/memories` with `{"items": [...], "async": true, "operation_id": "<uuid>"}`. It returns `operation_id`; poll `GET /banks/{id}/operations/{op}` until `status` is `completed`, `failed` or `cancelled`. Item fields:
  - `content`, `timestamp`, `document_id`, `tags`;
  - `metadata` (string values), `entities [{text,type}]`, `resolve_entities`;
  - `observation_scopes` (`per_tag`, `combined`, `all_combinations`, `shared`, or a list of tag lists, where `*` is a glob);
  - `strategy`, `context`, and `update_mode` (`replace` by default, or `append`).

  Re-retaining a `document_id` replaces the document in place.
- **Recall:** `POST /banks/{id}/memories/recall` with:
  - `query`, `types`, `budget`, `max_tokens`;
  - `tags` + `tags_match` (`any`, `all`, `any_strict`, `all_strict`, `exact`), or `tag_groups` (a leaf `{tags, match}`, or `and`/`or`/`not`). `tags` and `tag_groups` are mutually exclusive;
  - `include {entities, chunks, source_facts}`.

  The response contains `results[]` (`id, text, type, entities, context, occurred_*, mentioned_at, document_id, metadata, chunk_id, tags, source_fact_ids, scores`), plus `entities{}`, `chunks{}` and `source_facts{}`.
- **Documents:**
  - `GET /banks/{id}/documents?limit&offset[&tags&tags_match&q]` returns `items[{id, content_hash, tags, document_metadata, retain_params, created_at, updated_at, memory_unit_count, text_length}]`;
  - `GET`, `PATCH` (tags and observation scopes) and `DELETE /documents/{id}`;
  - `GET /documents/{id}/chunks` and `GET /documents/{id}/history`.
- **Memories:** `GET /banks/{id}/memories/list?type=observation|world&tags&tags_match&consolidation_state&document_id`. Each item carries `tags`, `source_memory_ids`, `document_id` and `consolidated_at`.
- **Consolidation:** `POST /banks/{id}/consolidate` with `{"observation_scopes": [[...]]}` (omit it for bank-wide). It returns `{operation_id, deduplicated}`.
- **Observations:**
  - list them through `memories/list?type=observation`;
  - `GET /banks/{id}/observations/scopes` returns the distinct scopes;
  - `DELETE /banks/{id}/observations` clears them all.
- **Mental models:**
  - `POST /banks/{id}/mental-models` with `{id, name, source_query, tags, max_tokens (256 to 8192), trigger {refresh_after_consolidation | refresh_cron, mode full|delta, fact_types, tags_match, ...}}` returns `{mental_model_id, operation_id}`;
  - `GET /mental-models/{id}` returns `content, last_refreshed_at, last_memory_seen_at, is_stale, reflect_response.based_on`;
  - `POST /mental-models/{id}/refresh` refreshes a model; PATCH changes `name`, `source_query`, `tags`, `max_tokens` and `trigger` (not content).
- **Stats:** `GET /banks/{id}/stats` returns `pending_consolidation`, `total_observations` and `last_memory_write_at`.

## Isolation risks found

1. No counterparty crossing was observed: not in recall, observations, consolidation pools, or tag-scoped mental models. Scoping holds only if:
   - every scoped read uses a **strict** mode (`any_strict`/`all_strict`);
   - every counterparty item carries its `ent:` tag and per-counterparty `observation_scopes`.

   `any`/`all` admit untagged memories. A bank-wide or untagged scope pools whatever shares it.
2. Entities are bank-wide rows. A shared entity name appears under both counterparties' scopes. An entity named only by deleted documents persists with `mention_count` 0, so its name (for Olo, a contact id) stays listed.
3. Bank-wide consolidation ignores a strategy's `enable_observations=false` and turns structured memories into observations. They stay per counterparty if those memories carry per-counterparty scopes.
4. A `retain_strategies` PATCH is wholesale, and an unregistered strategy name falls back silently.
5. A mental-model refresh reads the bank's other mental models.

## Limitations

- Every mode-B LLM result comes from a deterministic stub with an adversarial merge policy. It shows what Hindsight offers the model and what it does with the answers, not what a real model would write.
- The stub's extraction returns one fact per chunk (the chunk's text).
- The stub is driven with strict JSON-schema responses (`LLM_STRICT_SCHEMA=true`). The deployed DeepSeek template uses `false` (schema in the prompt).
- Reflect runs through Hindsight's tools-as-response-schema turns (`{"call": ...}`), not native tool calls.
- Small synthetic data: two counterparties and 1 to 3 documents each. Consolidation batches held one fact each, so batch-mixing at larger volumes is not exercised.
- Network: IPv6 loopback was used instead of 127.0.0.1 because of the WSL relay. The system PostgreSQL 14 was used, not the production pg0 (PostgreSQL 18).

## Reproduce

Run as root in WSL (`MSYS_NO_PATHCONV=1 wsl -d Ubuntu-22.04 -u root -- bash -c '…'`), from the repository root. Pin the Olo code to a commit:

```bash
SNAP=$(mktemp -d)
git archive c24a7c713c olo | tar -x -C "$SNAP"
OLO_PYTHONPATH="$SNAP" OLO_CODE_LABEL="git c24a7c713c" \
  bash scripts/olo/x1/hindsight_probe_stack.sh all docs/olo/x1/hindsight_probe_before.json
```

`all` runs `up`, then the probe, then `down`, first in mode A and then in mode B (`up --stub-llm`, probe with `--stub-llm`). It then merges the results. To run a single mode:

```bash
bash scripts/olo/x1/hindsight_probe_stack.sh up [--stub-llm]
PYTHONPATH="$SNAP" /root/olo_linux_venv/bin/python scripts/olo/x1/hindsight_probe.py \
  --base-url 'http://[::1]:18931' --key-file /var/tmp/olo-x1-probe/tenant.key \
  --bank-prefix x1probe [--stub-llm --stub-url 'http://[::1]:18932'] --json-out /tmp/out.json
bash scripts/olo/x1/hindsight_probe_stack.sh down
```

`down` does the following:

- kills only the process groups the stack started (by recorded PID);
- terminates sessions on `olo_x1_probe` only;
- drops the `olo_x1_probe` database and role;
- removes `/var/tmp/olo-x1-probe`.

The tenant key and database password are random per run and are stored only in 0600 files under that directory.

`python scripts/olo/check_wording.py`, run on `c24a7c713c` with these files added, reports 0 findings. The checker scans `olo/` only.
