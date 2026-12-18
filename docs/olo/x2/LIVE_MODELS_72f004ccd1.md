# X2 Stage 2, increment 3: live verification of the model clients at 72f004ccd1

**Result:** both clients work against their real providers unchanged. Requests are accepted, structured answers have the shapes asked for, and each attempt is settled in the ledger at exactly the usage the service reported. The generative provider's output limit bounds reasoning as well as the answer, and reasoning is billed as output, so each attempt's admitted worst case is a true upper bound. `jev-1.14.0` and `jev-1.16.0` accept the same requests and report the same token counts. On seven synthetic cases 1.16.0 was more decisive, and one same-matter answer moved toward the middle. The pin is unchanged.

- **Candidate:** `72f004ccd14110e293452c1f13601352cf2aa980`. Its `olo/` tree was extracted with `git archive` and run unmodified.
- **Date:** 2026-12-18, 19:02–19:22 UTC, off-peak for the generative provider.
- **Authorisation:** the owner's request of 2026-12-18 allowed up to $2 and 30 HTTP attempts per provider, on synthetic data only, with no production change, top-up or publication.
- **Spend:** generative $0.13 billed (account balance $10.70 to $10.57); Jev about $0.0005 at list prices. Details are under "Expenditure and balances".
- **Attempts:** generative 28 of 30, including balance reads; Jev 24 of 30, including the model list.
- **Unchanged:**
  - The Jev pin stays `jev-1.14.0` in the specification and in every configuration. The 1.16.0 client existed only inside the probe.
  - No threshold set was created, so nothing could dismiss.
  - Nothing ran against production: not `olo_hs`, PG 5433, the production `olo.db` or the production Hindsight.
  - Nothing was pushed or tagged.
- **Keys:**
  - Each key was read in-process by the client's own `read_key`, from `X:\DeepseekKey.txt` and `X:\JevKey.txt`. Each file holds the key alone.
  - Neither key was printed, logged or stored.
  - The evidence file was scanned for both keys before it was written: 0 occurrences.
- **Evidence:** [`live_models_72f004ccd1.json`](live_models_72f004ccd1.json) holds every attempt: its request fields (messages and state omitted), status, timing, reply and usage, plus both ledgers and the balance reads. Reasoning text is replaced by its length.

## Method

A probe harness (not committed: it lives with the session's scratch files) builds Olo's real `GenerativeClient` and `JevClient` from the extracted tree. Each has its own SQLite usage ledger.

- **Requests:** synthetic contexts for a fictional bakery and its customers, built from `olo.discovery.triage` and `olo.discovery.questions` exactly as discovery builds them.
- **One attempt per call:** every client was configured with `attempts=1`.
- **Two bounds:** the generative client's own daily budget was $1.50, at the specification's peak list prices with each attempt's worst case admitted, and the harness refused a 31st attempt per host.
- **Observation only:** the transport's attempt function was wrapped to count and capture each attempt; its behaviour was not changed. Request headers were never captured.

## Generative client (`deepseek-flash`)

Configuration used: endpoint `https://api.deepseek.com`, allowlist of that host only, $0.30 / $1.20 per million input / output tokens (the peak list price), `max_output_tokens` 1,024 unless stated.

### Request compatibility and structured answers

| Probe | Options | Outcome | Input / output tokens (reasoning) | Time |
|---|---|---|---|---|
| Triage shared, reschedule request | `thinking` disabled | answered: `work`, same matter `item-a1`, a statement and reason | 686 / 86 | 1.4 s |
| Triage shared, newsletter | disabled | answered: `no_work`, with its reason | 477 / 52 | 0.8 s |
| Triage shared, business's promise | disabled | answered: `promise` (and `no_work`), same matter `item-a1` | 817 / 91 | 0.9 s |
| Triage participant | disabled | answered: `["item-a1"]` | 544 / 11 | 0.6 s |
| Triage selection | disabled | answered: no merges, answers `item-a1` | 563 / 13 | 0.5 s |
| Triage restatement | disabled | answered | 310 / 58 | 1.1 s |
| Triage shared, provider default | none | answered; the provider reasons by default | 711 / 387 (299) | 2.1 s |
| Sampling options | disabled, `temperature` 0.2, `top_p` 0.9, `seed` 7 | answered | 686 / 92 | 1.1 s |
| Stop and penalties | disabled, `stop`, `presence_penalty` 0, `frequency_penalty` 0 | answered | 686 / 92 | 0.9 s |
| Reasoning effort | `reasoning_effort` `minimal` | answered, with reasoning | 711 / 275 (190) | 1.7 s |
| Unknown model | `model` `olo-no-such-model` | `refused`, HTTP 400; the worst case stands in the ledger | none reported | 0.4 s |

Every option in `OPTIONS` was accepted. Every answer was a JSON object of the requested shape, with no extra fields, and named `deepseek-flash` as the model.

### Usage reporting

- **Fields reported:** `prompt_tokens`, `completion_tokens`, `prompt_cache_hit_tokens` and `prompt_cache_miss_tokens`, plus `completion_tokens_details.reasoning_tokens` when the model reasoned.
- **Reasoning is inside the output count:** `completion_tokens` includes the reasoning tokens. For example 387 = 299 reasoning + 88 answer.
- **The ledger matches exactly:** every answered, truncated or settled attempt shows the reported `prompt_tokens` and `completion_tokens`, with `estimated` 0.
- **Two conservative over-estimates:**
  - The client prices all input tokens at the configured rate, including cache hits, which the provider bills at about 2% of that.
  - The configured prices are peak prices, while every call here ran off-peak at half price.

### Reasoning-token accounting

| Probe | Output limit | Finish | `completion_tokens` | `reasoning_tokens` | Ledger outcome |
|---|---|---|---|---|---|
| Reasoning on, a counting puzzle | 64 | `length`, empty content | 64 | 64 | `truncated` |
| Reasoning on, effort `high` | 300 | `length`, empty content | 300 | 300 | `truncated` |
| Six puzzles, effort `high`, run concurrently | 32,768 | five `stop`, one `length` | 406, 395, 908, 1,250, 14,047; 32,768 | 306, 286, 815, 1,118, 13,964; 32,768 | five `answered`, one `truncated` |
| Five calls on the hardest puzzle, concurrently | 32,768 | all `length`, empty content | 32,768 each | 32,768 each | five `truncated` |

- **The output limit bounds reasoning:** `max_tokens` caps reasoning and answer together. Each time reasoning reached the limit, the reply stopped there (`length`) with no answer. `completion_tokens` never exceeded the limit.
- **Reasoning is billed as output:** the balance moved by what the reported `completion_tokens`, reasoning included, cost at the output price ("Expenditure and balances"). The first two phases' 51,295 output tokens, 50,110 of them reasoning, cost $0.03. The five calls' 163,840 reasoning tokens cost $0.10. Without the reasoning tokens, all of it would have cost under $0.002.
- **Consequence:** an attempt's admitted worst case (the output limit at the output price) bounds what it is billed. The specification's open question, whether reasoning is billed beyond the output limit, is answered: it is not.
- **A configuration point, not a defect:** the provider reasons by default, and reasoning spends the output limit before the answer. With reasoning on and a small limit, triage would return no answer, recorded as `truncated` and retried. With reasoning disabled, as Hindsight's configuration already does, the six triage requests used 11–91 output tokens in 0.5–1.4 s. The worker's eventual configuration should set `thinking` explicitly, or give a limit that covers reasoning.

## Jev client: `jev-1.14.0` (pinned) and `jev-1.16.0`

Configuration used: endpoint `https://api.typesafe.ai`; `calls_per_day` 30; `input_tokens_per_day` 300,000; input price $0.042 per million for 1.14.0 and $0.021 (introductory, to 2026-12-31) for 1.16.0.

### Compatibility and versions

- **Both versions accept the request unchanged:** the state, `noul` and `score` questions (with `criteria`), and the answers keyed by name.
- **Both echo the pinned version** in every answer.
- **Same token counts:** both report `usage.input_tokens` and `output_tokens`, and an identical request produced identical counts on the two versions.
- **Every probe answered:** all 20 probes, 10 per version, with values in range of the requested types. The ledger settled each at the reported usage.
- **Model list and aliases:**
  - `GET /v1/models` lists only the aliases. It gives `jev-latest` a release date of 2026-10-22 and `jev-preview` 2026-10-14.
  - Sent raw, `jev-latest` was answered by `jev-1.14.0` and `jev-preview` by `jev-1.16.0`. The client itself refuses aliases.
  - An unknown version, `jev-0.0.1`, was refused with HTTP 400 "Unknown model" and recorded as `refused`.
- **Latency:** 0.08–0.23 s per request for both versions; median about 0.12 s.

### Answers compared (synthetic cases; repeats separated by "/")

| Case | Question | `jev-1.14.0` | `jev-1.16.0` |
|---|---|---|---|
| Reschedule request from a customer with open work | `work` | 0.98 / 0.98 | 0.99 / 0.99 |
| | `urgency` | 0.67 / 0.60 | 0.65 / 0.58 |
| | `same` delivery item | 0.98 / 0.97 | 1.00 / 1.00 |
| | `same` price-list item | 0.02 / 0.02 | 0.00 / 0.00 |
| Newsletter | `work` | 0.03 | 0.00 |
| | `urgency` | 0.00 | 0.00 |
| Business's own message promising the delivery and the price list | `work` | 0.65 / 0.66 | 0.88 / 0.90 |
| | `urgency` | 0.69 / 0.67 | 0.46 / 0.46 |
| | `same` delivery item | 0.96 / 0.96 | 0.99 / 0.99 |
| | `same` price-list item | 0.58 / 0.56 | 0.85 / 0.87 |
| | `promise` | 0.98 / 0.98 | 1.00 / 1.00 |
| Business's own message sending the price list (no promise) | `work` | 0.21 | 0.02 |
| | `urgency` | 0.12 | 0.05 |
| | `same` delivery item | 0.03 | 0.00 |
| | `same` price-list item | 0.97 | 1.00 |
| | `promise` | 0.50 | 0.03 |
| Cold enquiry from a new sender | `work` | 0.96 | 0.99 |
| | `urgency` | 0.37 | 0.33 |
| Automated payment notice | `work` | 0.08 / 0.10 | 0.01 / 0.01 |
| | `urgency` | 0.03 / 0.05 | 0.01 / 0.01 |
| Terse new order from the same customer ("can u do 30 rye fri too?") | `work` | 0.93 | 0.99 |
| | `urgency` | 0.72 | 0.81 |
| | `same` delivery item | 0.27 | 0.56 |
| | `same` price-list item | 0.04 | 0.01 |

What this shows, and what it does not:

- **More decisive:** on these cases 1.16.0 was more decisive. Its "no work" answers for the newsletter, the automated notice and the business's no-promise message were 0.00–0.02, against 1.14.0's 0.03–0.21. Its promise answer on the no-promise message was 0.03, where 1.14.0 answered 0.50. It recognised the second matter in the business's promise (0.85–0.87 against 0.56–0.58).
- **One answer moved toward the middle:** whether the terse new order concerns the existing delivery went from 0.27 to 0.56.
- **Repeat variation:** identical requests varied by up to 0.07 on urgency and at most 0.02 on any other question, on either version.
- **Not a calibration:** seven synthetic cases on one fictional business cannot set or compare thresholds. No threshold was set, and none is implied.
- **The choice is a decision, not a finding:** whether to move the pin to 1.16.0 is reported for decision, not made here. Under U4 a change of version voids any threshold set; none exists yet.
  - 1.16.0 is TypeSafe's first long-term model, supported to at least 2028-12-16. 1.14.0 has no published retirement date.
  - From 2027-01-01 both cost $0.042 per million input tokens.

## Expenditure and balances

| Provider | Measured | Balance |
|---|---|---|
| Generative | 24 model calls: 7,797 input tokens (1,024 of them cache hits) and 215,135 output tokens, 213,950 of them reasoning. At the off-peak prices in force ($0.15 per million input on a cache miss, $0.003 on a hit, $0.60 per million output) that is $0.130. Olo's ledger recorded $0.262: peak prices, cache hits at the full price, and the refused request's worst case | $10.70 before; $10.67 after the first two phases (expected $0.032); $10.67 two minutes after the five calls to the limit, then $10.57 eight minutes after (expected $0.098). Spent: $0.13 |
| Jev | 20 answered probes at 7,887 input tokens per version, plus the two aliases (564) and the refused request: about $0.0005 at list prices (1.14.0 $0.00033, 1.16.0 $0.00017). Output tokens are free | Not readable: TypeSafe's API has no balance or usage endpoint, only the console. Whether the refused request was billed cannot be observed |

The balance has a resolution of $0.01 and was updated between two and eight minutes after the calls. Both moves match the reported usage with reasoning billed as output. Billing that left out reasoning would have moved the balance by less than $0.01 in total. The refused request (unknown model) cannot be separated at this resolution.

**Balances:** the generative account holds $10.57 (USD, all topped-up credit). That is not low for this work: the whole experiment cost $0.13, and the X1 real-model runs were billed $0.04–$0.10 each. It is the same account Hindsight's model uses, so the owner may want a provider spending limit or a top-up plan before scheduled discovery runs. **Jev's balance could not be read:** TypeSafe offers no balance or usage endpoint. The owner should check the console (`console.typesafe.ai`), since a Jev account without credit would make Jev unavailable and send every decision to triage.

## What remains open

- **The Jev pin:** whether to move it to 1.16.0. This is a decision for Fable and the owner, informed by calibration on Olo's own material, which no synthetic probe replaces.
- **Jev billing terms:** whether refused requests are billed, the charged price and the organisation's rate limits are still visible only in TypeSafe's console or invoice.
- **The worker's generative configuration:** reasoning off, or an output limit that covers it, plus prices. It belongs with scheduled discovery, which remains excluded.
- **Triage quality and Jev calibration on labelled material:** unchanged; dismissal stays disabled.
