# The context-first agent (M4 natural-language resolution)

Status: implemented behind `olo.context_first`, **off by default**, not deployed. The deployed
path (the phrase grammar in `olo/request_window.py`, the five deployed tools, "earliest slot"
for a period) is unchanged and remains the live path until a cutover is separately authorized.

## Why

The deployed path reads customers' words with code: a request reaches the agent only if the
grammar recognizes its phrase ("next week"), and the executor then picks the earliest slot.
Every new phrasing ("the day after", "after Thursday, not mornings") needed new grammar. The
context-first agent inverts the boundary: **the model interprets, code validates**. Code never
decides what a customer meant; it decides whether a proposal is grounded, owned, fresh, allowed
and changes something.

## Turn shape

1. The trigger routes every request on a verified customer's commitment to the agent (no
   phrase check when the flag is on). It opens a *run* (`olo/context_first/runs.py`) and binds
   it in the turn scope (`agent_scope.held(..., run=...)`), with the customer and commitment.
2. The prompt (`prompt.py`) gives what a model must not compute: the business-local "now", a
   28-day day table with week markers, and the customer's email in an untrusted block. It names
   no customer id. Then the playbook: act / ask / hand off.
3. Five tools (`tools.py`), all bound to the run; none takes a customer:

   | Tool | Answers |
   |---|---|
   | `olo_context` | the customer's appointments as handles (`appt_h1`) with Olo-written labels, which one this request is about, the email (untrusted), the thread handle, slots offered before, proposals awaiting review |
   | `olo_business_rules` | the scheduling rules as citable keys (`scheduling.hours.wed`) |
   | `olo_recall_memory` | the customer brief from memory, as `mem_h*` handles |
   | `olo_find_slots` | every free, rule-compliant slot in a date range (≤31 days) as `slot_h*` handles with labels, echoing the range searched and the appointment's current slot |
   | `olo_submit_proposal` | the one proposal of the run |

4. The model chooses. Code never picks "earliest" in this path.

## The proposal envelope (`proposal.py`)

```json
{"actions": [{"type": "calendar.move_event", "args": {"appointment": "appt_h1", "slot": "slot_h7"}},
             {"type": "gmail.reply", "args": {"thread": "thread_h1", "subject": "...",
              "body": "Your appointment on {{old_date}} is now {{new_time}}."}}],
 "basis": [{"claim": "asked for the day after", "source": "message", "quote": "the day after"}],
 "rationale": "..."}
```

Shapes: move + reply (reschedule), reply alone (answer or clarification, with up to three
`offers`), `operator.handoff {reason}`. No field carries a date, time, event id or recipient:
the model refers to facts only by handles this run issued.

What code checks, and returns to the model as facts when it fails (three attempts, then only a
handoff is accepted):

- handles: issued in this run, of the right kind; the appointment is the run's commitment and
  its ledger version has not changed since it was read;
- the thread is this run's; subject and body bounded;
- basis: every quote is verbatim in the email (normalized whitespace, quotes and apostrophes,
  ≥3 chars), every config key exists, every memory handle was issued; a move needs ≥1 quote;
- no-op: the slot is not where the appointment already is;
- the reply names times only through placeholders (`{{new_time}}` required with a move,
  `{{old_date}}`, `{{offer_1..3}}`), which code fills with Olo's labels; an unknown
  placeholder is refused; offers only on a reply that moves nothing;
- then the executor re-checks everything it already enforced: rules, notice, grid, hours,
  buffers, Calendar busy time, the confirming reply's dates and times (`_reply_disagrees`).

## The critic (`critic.py`)

A second DeepSeek call with fresh context sees only the email, when it was sent, the current
slot and the outcome in words (not the agent's reasoning) and answers whether the outcome
contradicts the customer. An objection counts only if it quotes the customer verbatim; a
grounded objection goes back to the agent once; a second submission goes to the operator with
the disagreement recorded. A critic that cannot run is reported, never fatal.

## Executor additions (BUSINESS role only)

`business_rules`, `find_slots` and `propose_reschedule_to` (`olo/executor/agent_slots.py`).
The last records the move + reply pair for one approval exactly like `propose_reschedule`, with
the reply marked `chosen: "agent"` (part of the approval hash). At send time, a reply so marked
is checked against the move actually carried out (`draft_action.carried_out`) instead of the
phrase grammar; everything else about execution (re-check at execute, drift, send once) is the
existing path. The basis, rationale and critic verdict are recorded as `agent_basis` events on
the request.

## State

`<olo home>/context_first.db` (0600, schema version 1, additive): runs, handles, submissions,
offers. It is evidence and run scope only; the ledger and the executor store stay the sources of
truth. Nothing in it is migrated from or into operational records.

## Isolation

With the flag on, the business profile is offered exactly the five tools above on every
platform and never the deployed five (`no_cache_check_fn`, so the switch is immediate); the
dispatch guard still blocks every other tool; `agent_profile.violations()` requires
`olo_context`. Tested through the installed plugin loader
(`tests/olo/test_context_first_profile.py`).

## Enabling (not done; needs authorization)

```yaml
olo:
  context_first: true
```

in the business profile's `config.yaml`, with an executor connected that moves events and sends
confirmations. Off restores the deployed tools and grammar routing.

## Evaluation

- `tests/olo/test_context_first_*.py`: behaviour contracts (99 tests).
- `scripts/olo/m4/context_first_eval/corpus.json`: a synthetic development corpus of 25 cases across
  relative references, preferences/exclusions, DST/year/week boundaries, ambiguity,
  no-op, unavailable slots, missing rules, injection and out-of-scope requests. Written by the
  implementer: **not held out, not independent**.
- `python -m scripts.olo.m4.context_first_eval.run` (offline): per case, seven proposals no model should
  make must all be refused (enforcement), and a scripted answer must go through (the case is
  answerable). Also run by `tests/olo/test_context_first_corpus.py`.
- `python -m scripts.olo.m4.context_first_eval.run --live` (needs `DEEPSEEK_API_KEY`): DeepSeek drives the
  tools in fixture worlds; scores model accuracy per case. Fixtures only, Google faked.

## Known limits

- One commitment per run: the run acts on the commitment the request was recorded on.
  A customer with several appointments who names another one is handed off.
- A clarification is an unsent Gmail draft on approval (the existing `propose` path); the
  operator sends it. A customer's answer to an offer starts a new run that sees the offer.
- The reply may not mention other dates than the new slot's (`_reply_disagrees`).
- The operator sees the basis and critic only as `agent_basis` events; no UI work yet.
- No Business Vault: business facts beyond scheduling rules are empty.
- The live harness approximates the Hermes turn (same prompt, tools and dispatch, but not the
  persona file or Hermes' own loop).

## Cutover readiness (stage E)

Before a controlled cutover: (1) an independently authored held-out set, scored live without
the implementer seeing expected answers; (2) live dev-corpus accuracy reviewed case by case;
(3) the flag enabled in a non-production business profile and one supervised end-to-end run;
(4) operator card showing basis and critic; (5) then the production profile, with the deployed
path kept until the new one has run clean. Each step needs its own authorization.
