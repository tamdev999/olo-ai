# X2 Stage 2, increment 3 remediation: verification of 72f004ccd1

**Result:** every defect both Neon reviews established on `72ab98fd02` is reproduced there and corrected. The full Linux suite and the architectural build checks pass.

- **Candidate:** `72f004ccd14110e293452c1f13601352cf2aa980` on X2, local. It is one commit on `36546a70bb`, the verification record of `72ab98fd02`.
- **Date:** 2026-12-18 (UTC).
- **Spend and publication:** no live or paid model call, and no production change. Every model request went to a loopback endpoint on synthetic data. Nothing was pushed or tagged, and `origin/X2` is unchanged at `08e97ebb3d`.
- **Jev's dismissal stays disabled:** no threshold set is in force.
- **Scope exclusions unchanged:** commitment writing, clock integration, scheduled discovery, preparation, executor changes and real-mailbox processing. `olo/executor/` is untouched.

## The defects and their correction

The reproductions are in `tests/olo/test_x2_inc3_remediation.py`: 41 tests that use only what `72ab98fd02` already had (its clients, ledger totals, discovery entry point and test helpers). Run on `72ab98fd02` with only that file added, 38 fail, each for the defect it names. The other three pass there as well: `stream` and `n` were already refused, and the wire check shows the options and the seam's own limit. On `72f004ccd1` all 41 pass.

| Finding | On `72ab98fd02` | Correction |
|---|---|---|
| B1 Request options could bypass the request's guarantees | `max_completion_tokens`, `max_output_tokens`, `tools`, `tool_choice`, `functions`, `function_call`, `parallel_tool_calls`, `web_search_options`, `store`, `service_tier` and an invalid `temperature` all passed validation (11 tests: "DID NOT RAISE ValueError"). The validated options could be changed afterwards ("DID NOT RAISE TypeError"). Options changed after validation reached the wire ("DID NOT RAISE ValueError") | `GenerativeConfig` accepts only the options in `olo.models.generative.OPTIONS` — `temperature`, `top_p`, `presence_penalty`, `frequency_penalty`, `seed`, `stop`, `reasoning_effort` and `thinking` — each with its permitted values. Validated options are frozen, nested values included. They are checked again whenever a request is built, the seam writes `model`, `messages`, `max_tokens` and `response_format` last, and a request with any other field is refused before sending |
| B2 Timed-out attempts cost nothing | Two calls of three attempts each timed out: 6 requests reached the server, and the ledger recorded 2 calls at $0 (`2 == 6`). A timeout followed by an answer recorded only the answer (`1 == 2`) | Every attempt is admitted before it is sent: one ledger row charges its worst case (one call, the bytes sent as input tokens, the output limit as output tokens). A later row settles it: at the reported usage; at the worst case when none was reported or the outcome is uncertain (no reply, a temporary status); or at nothing when the connection failed before any byte was sent |
| B2 Retries undercounted; budget checked once | Jev with 2 calls a day and 3 attempts against a 503: 6 requests were sent (`6 == 2`). With a budget for two attempts' worst case, three were sent | The admission and the budget check are one SQL statement, run before every attempt; a retry the remaining budget cannot cover is not sent (`OverBudget`). Jev's calls are counted per attempt |
| B2 Jev attempts unbounded | `attempts=6` and `attempts=50` accepted | At most five, as for the generative client (`transport.MAX_ATTEMPTS`) |
| B2 Interrupted calls | A call interrupted after sending left no record (`0 == 1`) | The admission stands; an attempt never settled is shown as `unsettled` at its worst case |
| B2 Not sent | A call whose connection was refused counted a call (`(1, 0, 0.0)`) | A connection that fails before sending returns the call and its charge (`not_sent`) |
| B3 Triage dismissal with a blank reason | Reasons `""`, `" "` and `"\n\t"` dismissed the signal (`'decided' == 'undecided'`); so did a judge's typed answer with no reason | Triage's reason is required in its answer's shape; a triage "no" without a reason is inconclusive (`evidence.conclusive`); and a "no work" answer from any judge needs its reason (`passes._shared`) |
| N1 Unbounded reads | A 2 MiB reply was read and accepted ("DID NOT RAISE Refused") | At most 1 MiB is read; a longer reply is `malformed` and its worst case stands |
| N2 Outcomes | Cut-off, non-JSON and off-shape replies, and Jev answers from another version, out of range or without a probability, were recorded as `answered`; refusals as `http_400` | Each attempt ends as `answered`, `refused` (an error status, a content filter or a refusal), `malformed`, `truncated`, `temporary`, `no_reply` or `not_sent`; the HTTP status is kept beside it. The `model_attempts` view shows each attempt as settled |
| N3 Business-side promise | A judge's answer with no promise on a message the business wrote was decided | The promise is answered on exactly the messages the business wrote; otherwise there is no answer |
| Note: per-candidate conclusions | Same-matter conclusions were not recorded (`{} == {...}`) | Each candidate's conclusion is recorded with its decider and, for Jev, the threshold it passed. It is checked like the work question (beyond a threshold in force, naming it) and must agree with the items confirmed |
| Note: dismissed or informed | The record held no decision (`KeyError: 'decision'`), and an informed outcome carried the reason "beyond the dismissal threshold" | `decision_evidence` records the decision (`no_work` for a dismissal, `informed` when existing items were informed). Jev's reason reads "no work, beyond the no-work threshold in force" |
| N4 Windows key-file test | On Windows, `72ab98fd02`'s key-file test fails: "DID NOT RAISE ValueError" at the `chmod(0o640)` check | The mode and link checks are tested on POSIX hosts (`platforms("posix")`), where they apply; the bare-key and named-key cases run everywhere. `read_key` is unchanged, so Linux still refuses a group- or world-readable key and a link. On Windows: 120 passed, 1 skipped (the POSIX test) |

## Checks

| Check | Result |
|---|---|
| Reproductions on `72ab98fd02` (Linux) | 38 failed, 3 passed (log `x2w/inc3r_red.log`) |
| X2 discovery and model suites, working tree (7 files) | 245 passed |
| Same, on Windows (3 model files) | 120 passed, 1 skipped; `72ab98fd02`'s model tests on Windows: 1 failed (N4) |
| Full Linux suite on `72f004ccd1`, fresh checkout | 160 files: 3,011 passed, 0 failed, 2 skipped, in 359.4 s (6 workers); log `x2a/suite_72f004ccd14110e293452c1f13601352cf2aa980.log`, SHA-256 `d2858cb6c9d983694fe298a396def4cf0e62193db9901f4020398a60178cc431` |
| Committed-tree checks | Untracked 0; `check_removed` 0 findings; `check_wording` 0 findings; `tests/olo/test_build_checks.py` 35 passed |
| `scripts/check --commit` | Exit 1, identical to `72ab98fd02` apart from 348 files scanned instead of 347: the same pre-existing failures (footguns 40, shebangs, no-tmp, lazy-deps, blob-size, ruff 469, health 242 blocking and 7 advisory against `main`) |
| ruff, `check_wording`, `check_removed`, code-health ratchet on the changed files | Clean; wording 0, removed 0, health 0 blocking and 0 advisory |
| Core boundary | No file outside `olo/`, `tests/olo/`, `docs/olo/`, `scripts/olo/`, `.github/workflows/olo-guard.yml` and `README.md` changed since `c24a7c713c`; `olo/executor/` unchanged |
| Provider names | None in `olo/models`, `olo/discovery` or the model tests |
| Frozen references | X0.5, X1-FINAL, X1.1-FINAL, X2-STAGE1-FINAL and `main` unchanged; `origin/X2` at `08e97ebb3d` |

## Changes to existing tests

Each follows a contract the mandate changed; no test was changed only to make it pass.

- `tests/olo/test_x2_models.py`:
  - The ledger assertions now read the `model_attempts` view: one row per attempt.
  - The outcomes the old tests asserted were the defect. `retried` is now `temporary`, `unavailable` is `no_reply` (one row per attempt), and an off-shape or cut-off reply is `malformed` or `truncated`, not `answered`.
  - Spending is preloaded with `Ledger.admit`.
  - The key-file test is split for N4.
- `tests/olo/test_x2_discovery.py`: the typed judge double now gives a promise answer ("no promise") on messages the business wrote, as N3 requires. No assertion changed.
- `tests/olo/test_x2_model_discovery.py`:
  - The `conclusions` helper reads only the question-level conclusions, now that same-matter conclusions are recorded per candidate. No assertion changed.
  - The usage query reads `model_attempts`, and `JEV_DISMISSED` is renamed `JEV_NO_WORK`.
  - One test (5c) was added for forged per-candidate conclusions.

## Choices for review

1. **An allowlist, not a longer denylist.** Neon suggested refusing more field names. The mandate asks that options can bypass no guarantee "otherwise", and the configured provider's documentation describes server-side search and fetch run by the model and billed as tokens. So only listed options are accepted. A provider that needs another option needs a code change to this list. The list names fields, not providers (I11).
2. **Admission, then settlement.** The ledger charges the worst case before sending and corrects it afterwards in a second, append-only row, so a crash or interruption leaves the worst case charged. An admitted attempt counts against `calls_per_day`, including temporary failures and timeouts.
3. **Uncertain means worst case.** A temporary status (429, 5xx), an error status and a sent attempt with no reply are all charged their full worst case, output limit included. Neither service documents billing for these. A run of 429s therefore uses the budget quickly, which also bounds retry storms.
4. **The `model_usage` table changed shape.** It gained `entry`, `admission`, `status` and `calls` columns and the `model_attempts` view. `72ab98fd02` was never published or deployed, so no database holds the old shape; a database created from `72ab98fd02` would need to be recreated.
5. **The `decision_evidence` table gained `decision`**, for the same reason and on the same terms.
6. **Triage's reason is required in every answer that has one** (shared and restatement), not only in dismissals, because the shape cannot know the answer before checking it. A blank reason on work is no answer and is retried.

## Outstanding

- Live verification, as listed in section 11: the Jev pin, billing and rate limits; the generative provider's billing of reasoning tokens. Each attempt's worst case assumes the output limit bounds reasoning; if it does not, the settled usage records what was billed and the day's budget then stops later attempts.
- Unchanged from increment 3: the generative key's use by the worker needs the owner's authorisation; no Jev key location is known; calibration material and an approved threshold set.
