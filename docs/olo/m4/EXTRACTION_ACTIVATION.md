# M4: enabling Gmail request extraction on the protected host

**Status, 2026-12-04: proposed, not applied.** Paid extraction is off: the Gmail and Calendar monitors run `--extract-max-calls 0`. This document gives the minimal change that turns it on, what it will do, its cost bound and the checks. Applying it needs the operator's separate approval. It changes no code, provider, scope, executor setting or approval model.

Inspected at the deployed owner revision `40d9622c35`, against the live ledger after A6 (CUTOVER_CHECKLIST §10).

## 1. The existing extraction pipeline

| Item | As built |
|---|---|
| Where it runs | The commitment stage of each scheduled `olo-gmail-livetest` run (`olo.commitments.run_commitment_stage`), as `olo_hs`, through `$OWN/bin/python3` |
| Provider | DeepSeek only. `olo.extractor.make_deepseek_model_fn`: model `deepseek-flash`, thinking disabled, temperature 0, JSON output, at most 400 output tokens. `--deepseek-base-url` accepts only `https://api.deepseek.com[/v1]` or loopback |
| Key | `DEEPSEEK_API_KEY` from an owner-only key file passed as `--deepseek-key-file`. The file must be a regular file (not a link), mode 0600. It is referenced by path and never copied into the shim. Activation refuses to start without it. **Today no key exists for `olo_hs`** |
| Call cap | `--extract-max-calls N` per run. The token cap is `--extract-max-tokens`, by default N × 2,000. A call estimated above 3,000 tokens (input plus output) is never made. When the cap is reached the run stops extracting: the rest stays `pending` (`budget_exhausted`, no attempt charged), and Calendar events are still applied |
| Retries | No hidden SDK retries (`max_retries=0`); timeout 60 s. A failed call counts against the cap and leaves that signal `failed` (`model_error`). It is retried on later runs, up to 5 attempts in all; then `hermes olo retry` re-queues it on purpose |
| Cache | Each prompt hash and its answer are kept in `extraction_cache` in the ledger, so re-processing after a crash is free. Today it is empty: no extraction has run on this ledger |
| Verification | The answer is used only if its supporting passage appears verbatim in the author's own text (not quoted mail), every date is stated explicitly there, its confidence is at least 0.7, and the business key appears. Otherwise it is `rejected` and nothing is written. The actor (business or customer) comes from the message's direction, not from the model |
| Hindsight | Unchanged. Projection stays `--projection-max-prose-docs 0` (structured documents only), and Hindsight's own LLM stays `none` |

## 2. What extraction would process

Of the 61 pending Gmail signals:

- **39 are candidates:** full content, sender identity resolved to one of 3 known contacts, never attempted. They are a backlog from 2026-11-17 to 2026-11-27: 36 received from those contacts and 3 sent by the business. Processing runs oldest first.
- **22 are not candidates and stay pending:** their sender has no CRM match or counterparty (11 full-content, 11 metadata). This includes the **2 that arrived since A6 resumed**. Extraction never runs for an unknown sender, so they wait until identity is resolved.
- The 257 skipped Gmail signals (metadata copies superseded by full content, and the like) are **not** candidates and are not reprocessed.

No supported tool sets the backlog aside: `hermes olo retry` only re-queues failed work. Enabling extraction therefore processes the 39 first. Effects to expect:

- A customer request becomes a **pending, unconfirmed** change.
- A business-sent email can commit, confirm or cancel with the business's authority, as of its own date. Three of the backlog are business-sent.
- For an event Calendar already tracks, the event's own revisions stay authoritative (`calendar_authoritative`).

## 3. Offline verification (done, no network, no model)

From a throwaway clone of `40d9622c35`, inside a network namespace (`unshare -n`) with no key in the environment:

**Scenario.** A confirmed appointment, then a customer asking to move it. It uses the real `run_source`, extractor verification and ledger, with a scripted model. 12 of 12 checks passed:

| # | Check | Result |
|---|---|---|
| 1 | The business's confirmation creates the appointment | scheduled 2024-04-10 |
| 2–4 | The customer's "Could we move appointment APT-7 from 2024-04-10 to 2024-04-15?" | Applied as `request_change` by `customer`, **unconfirmed**. The state stays `scheduled` on 2024-04-10, with `pending_action=request_change` and `pending_proposed_date=2024-04-15` |
| 5 | A customer email the model reads as `confirm_change` | Refused by the ledger (`ledger_invalid`), date unchanged |
| 6 | The model invents a passage the email does not contain | `rejected`, nothing written |
| 7 | Steps 5 and 6 | Every commitment and version byte-identical |
| 8–9 | The model raises | Only that signal becomes `failed` (`model_error`, 1 attempt). The run is still `succeeded`, the message is ingested, and no commitment changes |
| 10–11 | A cap of 1 call with three signals due | Exactly 1 call; the rest stay `pending` (`budget_exhausted`); the run `succeeded` |
| 12 | Later runs | The backlog drains; the appointment is still 2024-04-10 with the request pending. A scripted reply naming a prior date the email does not state was `rejected` (date grounding) |

The ledger holds no action of its own: a pending request only becomes a draft through the executor's proposal and the operator's typed approval (ACTION_BOUNDARY; `builder`, `--os-auth`).

**Existing suites.** 12 files, 298 passed, 0 failed:

- extraction: `test_s4_extraction`, `test_extractor_hardening`, `test_model_request_bound`;
- pipeline: `test_s5_pipeline`, `test_s5_cron_e2e`, `test_s5_acceptance_checks`, `test_calendar_commitments`;
- ledger and identity: `test_ledger`, `test_s3_identity`;
- drafting: `test_draft_action`, `test_reply_threading`;
- operator binding: `test_operator_binding`.

They include a failed fetch still processing, retries stopping at the attempt cap, crash rollback, and the cache making a re-run free.

## 4. Cost

The repo prices DeepSeek at $0.30 per million input tokens and $1.20 per million output (`olo/m3/hindsight/budget.py`). Measured on a copy of the live ledger, with a recording model and no call, using the extractor's own conservative estimate (3 characters per token plus 400 output):

| Bound | Amount |
|---|---|
| One backlog call | 1,455 to 1,582 prompt characters, at most 928 tokens, **at most $0.00064** |
| The whole 39-signal backlog | **at most $0.0245** |
| Any one call (3,000-token per-call limit) | at most $0.00126 |
| One run at the proposed cap of 5 | at most $0.0063 |
| Absolute ceiling, a run every 5 minutes, all day | $1.81 per day. Reachable only with at least 1,440 eligible new emails a day, or with every call failing after being billed |
| Backlog if every call failed and was billed (5 attempts each) | at most $0.25 |

DeepSeek's actual charge is the account's own billing. The repo's prices are the list prices it was written against; check them on DeepSeek's pricing page before enabling.

**Recommendation: `--extract-max-calls 5`** (token cap 10,000 by default). The backlog drains in 8 Gmail runs, about 40 minutes. After that, calls happen only for new mail from known contacts, at well under one cent each. A live demo email should be sent after the backlog has drained, or it waits behind it.

Data leaves the host: each extracted message's text, in the window the prompt takes (at most 4,000 characters), goes to DeepSeek. Nothing else does.

## 5. The minimal change

Two flags on the Gmail shim only. The Calendar shim is untouched, since Calendar needs no model.

1. **The key.** The operator does this; the key is never typed into a chat or a command line. From Windows, run `wsl -u root`, then in that shell:

   ```
   install -d -m 0700 -o olo_hs -g olo_hs /home/olo_hs/accept/home/secrets
   read -rsp 'DeepSeek API key: ' K; echo; umask 077; printf 'DEEPSEEK_API_KEY=%s\n' "$K" > /home/olo_hs/accept/home/secrets/deepseek.env; unset K
   chown olo_hs:olo_hs /home/olo_hs/accept/home/secrets/deepseek.env; stat -c '%a %U:%G %s bytes' /home/olo_hs/accept/home/secrets/deepseek.env
   exit
   ```

   Expect `600 olo_hs:olo_hs`. `read -s` does not echo the key, and the input is not saved to shell history. The file sits inside `$H`, which the agent, the executor and `builder` cannot open.
2. **The shim.** With the timer stopped (`systemctl stop`, not disabled), re-run C6's `olo setup` for Gmail only. The options are read from the current shim, with exactly these changes:
   - `--extract-max-calls 0` → `--extract-max-calls 5`;
   - add `--deepseek-key-file /home/olo_hs/accept/home/secrets/deepseek.env`.

   Everything else is kept: business, bank, own address, registry, `--limit 5`, `--max-batches 20`, projection caps, `--projection-max-prose-docs 0`, the Hindsight venv and model cache, `--schedule --force`. `setup` validates the activation itself, including the key file's mode, and refuses otherwise; it makes no model call. Then start the timer again.

Nothing else changes: not the `olo_hs` identity, the trusted interpreter, the timer units, Hindsight, the read-only Google scopes, the executor, `draft_writer: local` or the approval model.

**Undo.** Re-run the same `setup` with `--extract-max-calls 0` and without the key file, then delete the key file. What was extracted stays in the ledger, which is append-only; nothing is rolled back.

## 6. Verification after the change

1. **Before.** Stop the timer, take a ledger digest (as A6 did), and record the Gmail shim's hash.
2. **After `setup`.** The Gmail shim differs from before only in the two flags. It passes the boot's check and names no `/mnt/c`. The jobs are still the three, on `$OWN/bin/python3`. The Calendar shim is byte-identical.
3. **First Gmail run.** `succeeded`. Commitment counts show at most 5 attempted calls; `extraction_cache` gained at most 5 rows. Pipeline health is `ok`, or `degraded` only for a model error, which is visible and retried.
4. **Drain.** Over about 8 runs every candidate leaves `pending`. Each customer request is unconfirmed, and no confirmed date moves except by a business-sent email or Calendar. The rejected and unresolved counts are recorded. Total calls stay within 39 plus retries.
5. **Unaffected.** Calendar runs `succeeded` with no model call. Gmail ingestion counts and checkpoints keep advancing. Hindsight is `healthy`, with reconcile 0 drifted, 0 missing, 0 unexpected and still no prose documents.
6. **Boundaries.** The agent and the executor still cannot write the ledger. `draft_writer` is local, with no compose credential and no request in the executor. No `olo-boot:` line, no traceback, no `/mnt/c`.
7. **The live case** (the operator's step). Send one email from a known customer's verified address, to the business mailbox alone, asking to move an existing appointment with both dates stated. Within one Gmail run after the drain, the ledger shows the appointment still at its confirmed date, with the customer's request pending. Any draft then needs the agent's proposal and `builder`'s typed approval.
8. **Spend.** The recorded calls times the per-call bound, checked against DeepSeek's billing.
