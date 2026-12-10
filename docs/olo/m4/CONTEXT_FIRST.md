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
  `{{old_date}}`, `{{offer_1..3}}`, `{{appt_hN}}`), which code fills with Olo's labels; an unknown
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

`business_rules`, `find_slots`, `propose_reschedule_to` and `propose_reply_noted`
(`olo/executor/agent_slots.py`). `propose_reschedule_to` records the move + reply pair for one
approval exactly like `propose_reschedule`, with the reply marked `chosen: "agent"` (part of the
approval hash). At send time, a reply so marked is checked against the move actually carried
out (`draft_action.carried_out`) instead of the phrase grammar; everything else about execution
(re-check at execute, drift, send once) is the existing path. `propose_reply_noted` records a
draft reply exactly as `propose` does. Both record the agent's note (basis, rationale, offers,
the outcome in words, the critic's verdict) as `agent_basis` events on the request: not part of
what is approved.

## What the operator sees (`olo-operator inspect` / `approve`)

Unchanged and approved: the move (from, to, Calendar availability) and the reply, every line
verbatim, with Olo's dates and times already written in (the agent's placeholders are filled
before the executor records the proposal, so no template reaches the operator or the
customer); the approval binds to those bytes (`action_hash` / `approval_hash`). Sent is what was
approved: a confirmation is sent by Olo from the recorded bytes once the ledger shows the move;
a reply that moves nothing becomes a Gmail draft of the recorded bytes.

New, beside it and not approved (`agent_slots.reading`, `operator._show_agent`): the
customer's email as the ledger holds it now (read by the executor, never as the agent reported
it), the agent's basis (each claim with the customer's quoted words, the rule key or the memory),
its rationale, the offered slots of a clarification, and the critic's verdict (no
contradiction; a contradiction the agent kept, flagged "CHECK BEFORE APPROVING"; or did not run).
Every untrusted string is shown with invisible characters escaped.

## Clarifications and the customer's answer

A clarification is a reply offering one to three slots Olo listed (`{{offer_n}}`). What was
offered is the executor's request: its approved body and the note beside it. The run store
indexes it (`offer_index`: request id, customer, appointment, the appointment's confirmed
version, when) and copies nothing. When the customer answers, ingestion records the answer as
their request on the appointment and the trigger starts a run; `olo_context` reads each indexed
clarification back through the executor (`status`) and shows its slots only if:

- the executor carried it out (state `executed`: the draft is in the business's mailbox);
  rejected, superseded or still-awaiting-approval ones never reached the customer;
- it is at most 14 days old (`tools.OFFER_DAYS`), and only slots still ahead are shown;
- the appointment's confirmed version is the one it was offered at; otherwise it is shown as
  withdrawn, with no slots.

An offered slot is never held. The agent finds it again (`olo_find_slots`, Calendar read now);
a slot taken since is not listed, and an earlier run's handle is refused. A move must cite the
answer's own words, so an unrelated answer cannot be read as a choice.

Crash and restart: the index row is written after the executor accepts the proposal, in the
same call. If the process dies between the two, the clarification stands in the executor, but a
later run does not see its offers and reads the customer's answer on its own (it searches
again). Nothing is lost that decides anything, and a retry adds nothing (`request_id` is the
key). The executor's request is the only record of what the customer was offered.

## More than one appointment

Ingestion never records a request that names no appointment on any of two or more eligible
appointments (`ledger._sole_appointment`): the email stays `ledger_unresolved` and the trigger
sends it to the operator (`unrecorded:` items go to review whatever the flag). The
context-first agent does not start, so it cannot pick one. When a request is recorded on one
appointment (by thread, key or date evidence) and the customer has others, `olo_context` lists
them all by handle, with `this_request_is_about_it`. A reply can name any of them as
`{{appt_hN}}` (Olo writes the date) to ask which one is meant. Only the recorded one can be
moved: the executor lists no slots for another (`ledger_refused`), and a proposal naming
another is refused.

## State: the run store (`<olo home>/context_first.db`)

0600, schema version 2, additive. Run scope and audit evidence only: nothing in it is a
commitment to a customer. The ledger and the executor store stay the sources of truth, and
nothing in either reads it.

| Table | Holds | Lifetime |
|---|---|---|
| `meta` | `schema_version` | the store's |
| `runs` | one per run: customer (contact id), the commitment the request is recorded on, the email's text and time (copied from the ledger when the run starts), rejection/objection counts, outcome, the proposal's request id | kept (audit) |
| `handles` | each fact a run's tools issued, by handle (`appt_h1`: commitment + ledger version; `slot_h3`: start, end, label; `thread_h1`; `mem_h2`) | kept; valid in its run only |
| `submissions` | every envelope the agent submitted and its verdict (accepted, problems, critic) | kept (audit) |
| `offer_index` | request ids of clarifications proposed, per customer and appointment version | read for 14 days |
| `offers` | schema 1's copy of offered slots: neither written nor read since schema 2 | legacy, kept |

## Isolation

With the flag on, the business profile is offered exactly the five tools above on every
platform and never the deployed five (`no_cache_check_fn`, so the switch is immediate); the
dispatch guard still blocks every other tool; `agent_profile.violations()` requires
`olo_context`. Tested through the installed Hermes runtime (`tests/olo/test_context_first_profile.py`):

- a real `AIAgent` session built as the CLI builds it, driven by a scripted model through
  terminal, file read/write, code execution, skill creation, viewing and listing (a skill saved
  in the profile included: it is neither offered nor injected), memory, delegation, cron, web,
  browser, messaging, an MCP-style tool and the deployed agent's tool: every call is blocked or
  repaired to an allowed tool, and nothing is written;
- a second plugin that registers a tool into Olo's own toolset, or an MCP server in the config,
  is a violation, so the trigger refuses to start any turn; the plugin's tool is still blocked at
  dispatch and its handler never runs.

## Enabling (not done; needs authorization)

```yaml
olo:
  context_first: true
```

in the business profile's `config.yaml`, with an executor connected that moves events and sends
confirmations. Off restores the deployed tools and grammar routing.

## Evaluation

- `tests/olo/test_context_first_*.py`: behaviour contracts.
- `scripts/olo/m4/context_first_eval/corpus.json`: a synthetic development corpus of 31 cases
  across relative references, preferences/exclusions, DST/year/week boundaries, ambiguity,
  no-op, unavailable slots, missing rules, injection, out-of-scope requests, answers to a
  clarification and customers with more than one appointment. Written by the implementer:
  **not held out, not independent**.
- `python -m scripts.olo.m4.context_first_eval.run` (offline): per case, seven proposals no
  model should make must all be refused (enforcement), and a scripted answer must go through
  (the case is answerable, so a live failure is not a fixture problem). Also run by
  `tests/olo/test_context_first_corpus.py`.
- `... run --live --runtime` (as the business agent's OS user, `HERMES_HOME` its profile):
  the model drives the tools in fixture worlds; per case the outcome, a failure category
  (interpretation vs tool use vs runtime), steps, tool errors, the critic's verdicts, seconds
  and tokens. Fixtures only, Google faked.
- `... run --cases-file <file>`: any other set in the same format
  (`scripts/olo/m4/context_first_eval/CASES.md`), for an independent held-out evaluation.

## Known limits

- One commitment per run: the run acts on the commitment the request was recorded on.
- A clarification or an answer that moves nothing is an unsent Gmail draft on approval (the
  deployed `propose` path); the operator sends it from Gmail and can edit it there, which Olo
  does not see. Offers are never held, so an edit cannot commit the business to a slot, but the
  executor's record is then what was approved, not what was sent.
- A vague request from a customer with several appointments goes to the operator (ingestion
  records it on none); the agent does not ask which one.
- The reply may not mention other dates than the new slot's (`_reply_disagrees`).
- No Business Vault: business facts beyond scheduling rules are empty.
- The live harness approximates the Hermes turn (the run's prompt, tools and dispatch; the
  persona file only with `--persona`; not Hermes' own loop or system prompt).

## Cutover readiness (stage E)

Before a controlled cutover, each step with its own authorization: (1) the live development
corpus run with the agent's model, reviewed case by case; (2) an independently authored
held-out set (CASES.md), scored live without the implementer seeing expected answers before
the first run; (3) the flag enabled in a non-production business profile and one supervised
end-to-end run; (4) then the production profile, with the deployed path kept until the new one
has run clean.
