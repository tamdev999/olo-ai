# X1 technical remediation: real-model verification

Run on 2026-12-13 (UTC) at the owner's request: real Hindsight, DeepSeek, synthetic data only,
within what was left of the original cumulative $5 budget. The run checks the technical
remediation of Neon's second audit (`cd0ba5bea8`) and the corrections it made necessary.

Results labelled **stub** were run with the loopback stub model, so they verify the mechanism
only. Everything else ran with `deepseek-flash`.

## Method

`bash scripts/olo/x1/hindsight_probe_stack.sh verify real OUTDIR` starts one disposable
Hindsight 1.2.1 server and runs two phases against it.

1. **The deployment being upgraded.** `x1_remediation_verify.py legacy` runs with an archive of
   the pre-remediation candidate `4112d85c8c` on `PYTHONPATH`. That candidate's own harness
   (`x1_real_model.Run`) builds the synthetic business: 5 counterparties, 46 emails, a
   reassigned Calendar record, owner facts, commitments and outcomes. It then projects both
   banks to a settled state, with consolidation and both mental models, as that deployment
   would. The result has 79 counterparty documents (`sig:<external id>`,
   `ledger:<id>:v2:assigned`, …) and 19 business documents.
2. **The upgrade.** `x1_remediation_verify.py verify` runs with this checkout's Olo on the same
   `olo.db` and server. It applies the deployment's migrations, then runs
   `run_business_projection` (lease, aggregate budget) as the scheduler does, and checks M–L
   below.

Controls:

- **Model.** `deepseek-flash`, configured from the template as `setup.sh` writes it. The key
  was read from the owner's key file into the server process's environment only, and each run
  confirmed it was absent from the evidence and the server log.
- **Stop line.** $3.00 for run 1 and $2.50 for run 2, measured as server-trace spend across
  both banks and both phases.
- **Teardown.** Server, database, role and working directory were removed after each run.
- **Stub rehearsal.** The harness was first rehearsed twice on the stub model, at no cost.
  That rehearsal found three harness errors and no Olo errors.

## Results

Run 1 tested `cd0ba5bea8` plus the Calendar and fencing corrections. Run 2 added the owed-refresh
correction (check A).

| Check | Run 1 | Run 2 |
| --- | --- | --- |
| **M** Migration of stored signal references | PASS: 27 rewritten (7 commitment versions, 8 outcomes, 12 provider-record versions), 0 unresolved, 0 left as external id; a second run added nothing; operations table 5 → 5 rows | PASS (same) |
| **C** Canonical re-retention and retirement | PASS: server equals the desired set in both banks (79/79, 19/19). The 47 superseded counterparty documents (46 `sig:<external id>`, 1 `:assigned`) are gone. Their memory units went 56 → 0 and the observations citing them 72 → 0. 46 canonical `sig:gmail_biz:<id>` documents are held | PASS: units 55 → 0, citing observations 73 → 0 |
| **E** Ended marker and scoped recall | PASS: one `ledger:<id>:v2:ended`, tagged only `ent:<previous>`, naming neither the incoming counterparty's id nor its name. `read_scoped` opens it as its own original; the incoming `ledger:<id>:v2` is refused to the previous counterparty (`UnknownHandle`). The previous counterparty's recall returned 37 items, 0 of them from the incoming side; the ended marker was among them | PASS (39 items, 0) |
| **U** Mental-model definition update | PASS: three PATCHes (`max_tokens`, `source_query`, then Olo's own correction back). LLM trace spend, both banks' operation counts and `last_refreshed_at` were unchanged after each, with 20 s quiet periods | PASS |
| **A** Lost reply adopted | PASS, but with **4** refresh requests: both lost replies were adopted by server id and completed, and then Olo refreshed both models again (defect, below) | PASS: **2** requests, both adopted and completed, the owed refresh settled, none repeated |
| **O** Mental-model operations | PASS: 5 `mental_model` rows, all agreeing with the server (`refresh_mental_model`, completed). A deleted model was re-created through Olo's guarded create; its operation was recorded and completed | PASS: 3 rows (2 refresh, 1 create) |
| **B** Aggregate budget | PASS: counterparty bank $0.2265 and business bank $0.0885, each under a $0.2708 budget but together over it. Neither bank submitted anything (0 operations); the new email and the new fact stayed off the server | PASS ($0.2258 + $0.0636 vs $0.2576) |
| **S** Budget stop with work in flight | PASS: a retain in flight on each bank at the stop; both cancelled on the server; 14 operations cancelled and 2 swept. Four later runs recovered with nothing left unsettled | PASS (same) |
| **L** Fencing | PASS: holder A (lease 12 s; client request bound 7.9 s) submitted a retain, then paused for 15 s. B took the lease at 15.05 s and made its first request at 15.08 s; A's last request ended at 0.05 s. A's next call raised `LeaseLost` before any request. B resubmitted nothing (1 retain in all) and settled A's operation | PASS (same) |

### Defect found by the run, corrected (check A)

A refresh request whose reply was lost left the owed refresh with no recorded request. After
polling adopted the server's operation and it completed, that operation could not settle what
was owed, so Olo refreshed both models a second time. That costs one wasted model run per lost
reply.

The corrections:

- The lost request's intent is recorded in the owed refresh and replaced by the adopted id.
- An HTTP error answer is a failed request; only a request with no answer has an unknown
  outcome.
- Adoption matches the server's `refresh_mental_model` operation by model id and creation time,
  in any status. Before, it took only running operations of any model, so a fast refresh that
  had already finished was never adopted.

Regressions: `test_f6_a_refresh_whose_reply_was_lost_settles_what_is_owed` and
`test_f6_a_lost_reply_is_adopted_even_when_its_operation_already_finished`, both red on
`cd0ba5bea8`. Run 2 confirms the correction live.

### Fencing bound, measured

`hindsight_client_request_bound.json` records `HindsightClient` against a loopback server that
accepts connections and never answers:

| Timeout | GET | POST | DELETE |
| --- | --- | --- | --- |
| 2 s | 3.6 s, with retries | 2.0 s | 2.0 s |
| 5 s | 7.4 s | 5.1 s | 5.0 s |

Every call ended in `HindsightUnavailable`. At the default 30 s timeout a call is bounded at
about 33 s measured, or 64 s by the conservative `request_bound_s`. The lease is 900 s.
`FencedClient` now refuses a client whose bound is not shorter than the lease.

### Series occurrences across a change of counterparty (characterization, not corrected)

This was run as a pipeline test against the fake Google server, and is not committed:

1. Alice's series was accepted at 21:40.
2. An occurrence revision naming Carol arrived at 21:45. It found no series of Carol's, so its
   outcome was `no_commitment`.
3. The series was reassigned to Carol at 21:50, which re-queued the occurrence revision. It was
   then decided `stale_revision`, because it is older than Carol's carried acceptance.
4. It stayed `stale_revision` through three further sync cycles.
5. A later acceptance-changing revision of Carol's series (22:10) re-queued it again, and it was
   again `stale_revision`.

No occurrence record was created. The stored signal and its content are kept. The revision is
applied only if Google sends a later revision of that occurrence. Before the remediation it was
decided against Alice's acceptance and applied.

Which acceptance should govern was left open for Fable. Fable has since decided it (the
business's uninterrupted acceptance), and the X1 final correction implements that decision
(X1 record, section 4c, "D18 (recurring)").

## Spend

| | Olo's trace estimate | DeepSeek account |
| --- | --- | --- |
| Run 1 (both phases) | $0.3671 (633,986 in / 50,933 out on the counterparty bank; 321,910 / 16,038 on the business bank) | −$0.04 |
| Run 2 | $0.3437 (635,419 / 50,175; 257,464 / 13,026) | −$0.10 |
| **Both runs** | **$0.7108** | **−$0.14** |
| Stub rehearsals | $0 | $0 |

The account balance was read from DeepSeek's balance endpoint before run 1, after run 1 and
after run 2. Its resolution is $0.01, and the first delta was probably still being posted when
the second reading was taken.

Olo's estimate uses `olo.hindsight.budget` prices ($0.30 / $1.20 per million tokens), which
overstate what DeepSeek billed by several times. The budget guard therefore stops early, not
late.

The cumulative real-model spend against the owner's original $5 budget is shown below, at Olo's
estimate. The earlier runs were measured only that way.

| Runs | Spend |
| --- | --- |
| First real-model verification (2 runs) | $0.5648 |
| Final remediation (3 runs) | $0.7628 |
| This verification (2 runs) | $0.7108 |
| **Total** | **$2.0384**, leaving $2.9616 |

## Evidence

- `hindsight_probe_remediation_run_{1,2}_legacy.json`: the deployment being upgraded. Its
  documents and memory units per bank, mental-model status, spend and stage log.
- `hindsight_probe_remediation_run_{1,2}_verify.json`: every check with its full evidence, the
  stage log and spend.
- `hindsight_probe_remediation_run_{1,2}_{legacy,verify}.log`: the runs' console output.
- `hindsight_client_request_bound.json`: the timing above.

The evidence is sanitized the way `x1_real_model.py` sanitizes it: email addresses and phone
numbers are masked. Every name and message is invented.

## Reproduce

Run inside the WSL distro as root, from the repository root. A real run costs about $0.35 at
Olo's prices.

    OLO_MODEL_KEY_FILE=/mnt/x/DeepseekKey.txt OLO_STOP_AT_USD=2.5 \
        bash scripts/olo/x1/hindsight_probe_stack.sh verify real OUTDIR

The same on the stub model (no spend):

    bash scripts/olo/x1/hindsight_probe_stack.sh verify stub OUTDIR
