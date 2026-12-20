# X2 commitment writing, finding L1: verification of 89ef80efcb

**Result: L1 is corrected.** A promise whose recipient the message does not show is recorded for everyone visible (C2), whether the model answers `"cannot_tell"` or `["cannot_tell"]`, and later messages no longer wait behind it. Mixed, repeated, nested, misspelled and unauthorised answers are still refused. The regression tests, the full Linux suite and a targeted live check pass.

- **Candidate:** `89ef80efcb1259e6deecba53041c0400703270a4` on X2, local, one commit on `238a7545ea`. It differs from the reviewed candidate `62ad1981aa` in two implementation files and one test file.
- **Finding:** recorded in [`LIVE_COMMITMENTS_62ad1981aa.md`](LIVE_COMMITMENTS_62ad1981aa.md), kept as it was.
- **Date:** 2026-12-20 (UTC).
- **Unchanged:** no ruling, specification, schema, threshold, matching request or production change; no real mailbox. Nothing was pushed or tagged.

## What changed

| Part | Where |
|---|---|
| A list holding only the word is read as the word. Extraction's `promisees` is the only field that uses this check | `names_or`, `olo/models/shapes.py` |
| The question asks for a list of refs or, when the message does not show which person, the word on its own, "not in a list and not beside a ref". What each answer means is unchanged | `olo/promises/requests.py` |
| The prompt is now `olo-promise-extract/2`, so each stored version shows which wording produced it | `olo/promises/requests.py` |

## Tests

In `tests/olo/test_x2_promise_models.py`, through the real client and a loopback endpoint:

- **Recorded, and nothing waits.** Message 1 goes to Alice and Bob, message 2 to Alice alone. While message 1's answer mixes the word with a person, it is refused, nothing is written and message 2 waits. Once it answers "cannot tell", in either form, both messages are written in one run: Alice has both commitments, Bob has the first, and health counts nothing owed, failed or unsettled.
- **Refused, writing nothing and staying owed.** Seven forms were added: the word before or after a person, the word twice, a nested list, a misspelling, a bare ref outside a list, and a sound promise beside one with a mixed answer.
- **On the code before the correction,** only the listed form failed (18 passed, 1 failed).
- **Mutation.** The check was replaced by five wrong readings: the old one, any list containing the word, any list of only that word, a nested list and a loose spelling. Each was caught.

## The eight replies that were refused

The eight live replies in which L1 was found were served again, as the provider sent them, over a loopback endpoint to this candidate. All eight are now written: one open commitment each for Alice and Bob, due at the end of 8 March, and no failure. Nothing was sent to the provider.

## Live check

Evidence, with every request, reply, check, stored state and the cases: [`live_commitments_l1_89ef80efcb.json`](live_commitments_l1_89ef80efcb.json). The method is that of the earlier verification: synthetic messages through ingest, identity and a typed discovery double, then `settle_owed` with the real writer and client. The cases and expected answers were fixed before the first call (SHA-256 `8b853d6365f0…`). One expectation of mine was wrong and was removed after the dry run, before any live call: it treated Bob's address as hidden from Alice, though it is in the header of the earlier message sent to them both.

| Conversation | Calls | What the model answered | Recorded |
|---|---|---|---|
| L1's message, then a later one to Alice (3 runs, reasoning off) | 9 | `"cannot_tell"`, the bare word, 3 of 3 | Both messages written at the first attempt; nothing waited |
| The same, with the provider's default reasoning | 3 | `"cannot_tell"` | The same |
| "One of you" and "one of your shops, we haven't decided which" | 2 | Both people named | A commitment for each, the same as for "cannot tell" |
| "Each of you" | 1 | Both people named | A commitment for each |
| People named one by one, with a private promise and a Bcc recipient | 6 | Each promise to its own person | As expected; the private promise and the Bcc address were in no request that should not hold them |

- **Checks:** integration 144 of 144; expected answers 82 of 84. The two misses are in the third row of the table ("one of you", "one of your shops"), where the model named both people instead of answering that it cannot tell. The earlier verification saw the same, and what Olo records is the same.
- **The list form did not occur live.** With the clearer question, the model sent the bare word in 4 of 4 calls, where it had sent the list in 8 of 8. The reading of the list therefore rests on the tests and on the eight real replies above, not on a new live answer.
- **Not a measure of quality.** A few short conversations written for this check say nothing about how often the model finds, misses or misassigns promises in real mail. That remains for the labelled evaluation.

| Model and spending | |
|---|---|
| Model | `deepseek-flash`, listed as DeepSeek-V4.1-Flash, build 1214; fingerprint `73542ed2c8053d571c85d712aa4ac397`, as before. The name is not pinned to a build |
| Bounds, set before the first call | 30 HTTP attempts; $0.10 in Olo's usage ledger |
| Used | 24 attempts (21 model calls, one model list, two balance reads), 03:11–03:22 UTC |
| Tokens | 15,125 input (4,864 cached), 1,448 output (493 reasoning) |
| Cost | About $0.002 at the off-peak prices in force; $0.006 in Olo's ledger |
| Balance | $10.56 before, and $10.56 ten minutes after the last model call. Not low |
| Key | Read in-process by the client's own `read_key`; the evidence file was scanned for both providers' keys before it was written: 0 occurrences |

## Checks

| Check | Result |
|---|---|
| Full Linux suite on the candidate, fresh checkout, 6 workers | 164 files: 3,156 passed, 0 failed, 2 skipped, in 399.4 s (3,147 before, and the 9 new cases); log SHA-256 `827ba8c0129c7a794a30234ebb645b69249ac7176eea4ad73a1c0dfb6aadb180` (not committed) |
| Committed-tree checks | Untracked files 0; `check_removed` 0 findings; `check_wording` 0 findings; `tests/olo/test_build_checks.py` 35 passed |
| Core boundary | No Hermes core change |
| Changed files | Ruff clean; code health 0 blocking and 0 advisory against the baseline |
| `scripts/check --commit` | Exit 1, as for `62ad1981aa`: the same seven failing checks (footguns, shebangs, no-tmp, lazy-deps, blob-size, ruff, health 242 blocking and 7 advisory against `main`) |
| Hindsight stub probes | Not run again: nothing they exercise changed |

## Remaining obligations

- **Labelled evaluation** of extraction and matching.
- **Worker configuration:** set `thinking` explicitly, or allow an output limit that covers reasoning.
- **Unchanged:** scheduling of the writer and of `settle_by_rule`, the clock, X3's withholding of unsettled commitments, and the owner's backfill decision.
