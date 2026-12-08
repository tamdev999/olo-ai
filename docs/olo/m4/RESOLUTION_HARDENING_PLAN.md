# M4 Resolution Hardening: flexible reschedule requests (plan)

Status: plan of 2026-12-08, since built (ACTION_BOUNDARY §14 is the record of what was built).
It followed the reply-claims fix (`RESCHEDULE_EFFECTS`, ACTION_BOUNDARY §11.1). The user's
decisions of 2026-12-08 changed the plan as follows:

- **Sole appointment (B):** only a change to an appointment (a `meeting`) is matched this
  way; upcoming commitments of every type still count, and a delivery naming nothing stays
  unresolved (the S1-S4 L3 guard).
- **Rules (A):** `scheduling` is a top-level `executor.json` block with every field required and
  no default: `time_zone`, `hours` (lists of spans per day, never overnight),
  `min_notice_minutes`, `buffer_before_minutes`, `buffer_after_minutes`, `slot_step_minutes`;
  `day_parts` optional. There is no `max_window_days`: the closed set of periods bounds the
  window. Missing rules refuse slot selection (`no_scheduling_rules`).
- **Period (C):** the extraction contract is unchanged (no `proposed_window`, no ledger
  migration, no `EXTRACTION_VERSION` bump). The period is read deterministically from the
  request's own email, as the emailed time already is (`olo.request_window`), at the trigger
  and at every proposal. Weekday phrases ("next Tuesday") are not read: they go to review.
  Mornings, afternoons and evenings are supported, with business-defined spans.
- **Search and selection (D, E):** one read-only tool, `olo_reschedule_slot` (op
  `reschedule_slot`), returns the single earliest valid slot and why; the agent does not choose
  among options. `olo_propose_reschedule` with no start time re-chooses it in the executor.
  The buffers travel in the move as `clear`, checked again before the PATCH.
- **Reply (F):** no new reply mode; `completed_request` accepts a change for a dateless request
  only inside the period asked for.

The plan as written follows, unchanged.

Target request: *"Hey, can I reschedule my appointment? Any day any time next week is good."*
Target outcome: one combined proposal (move + accurate confirmation) for the operator's single
approval, or a safe review / acknowledgement when Olo cannot decide.

## Ground rules (unchanged M4 architecture)

- **The ledger is the authority.** The extractor records only what the customer wrote; Olo code,
  not the model, turns words into dates.
- **The executor is the trust boundary.** It recomputes every fact from the ledger and Calendar
  at proposal, at approval and before its PATCH. The agent proposes, and the operator approves
  one decision (§11). Nothing new is sent and no new Google scope or endpoint is used.
- **Decided, not guessed.** Zero or several eligible appointments, an ambiguous identity, a
  window Olo cannot resolve, or no free slot all end in review or an acknowledgement, as today.
- **Authorized 2026-12-08:** when a verified sender maps unambiguously to one customer who has
  exactly one eligible upcoming appointment, Olo may select it although the email names no date,
  event id or booking key (phase B).

## Phases (each one PR-sized; behaviour tests proven red on the base)

### A. Business scheduling rules (small)
- A `scheduling` block in the **executor's** config (`executor.json`, the `calendar` writer), not
  Hermes `config.yaml`. The executor enforces the rules, it is stdlib-only and runs under its
  own identity, and the agent must not be able to change them. This changes my earlier
  suggestion of `config.yaml`.
  - Fields: `time_zone` (IANA), `hours` per weekday (`{"mon": ["09:00", "17:00"], …}`; a missing
    day is closed), `min_notice_minutes`, `slot_step_minutes`, `max_window_days`.
  - They are parsed into a frozen `SchedulingRules` on `CalendarWriter`. A config that is invalid
    fails at load.
- **Opt-in.** With no block, a window request is refused as it is today, so production does not
  change.
- Tests: load contracts (an invalid day or hour, an overlap, a step that does not divide the
  hour). Docs: a new ACTION_BOUNDARY §14 and the install notes.

### B. Selecting the sole upcoming appointment (small to medium; authorized)
- In `olo/ledger.py` `_find_matches`, add a last step **4** that runs only when steps 1 to 3 find
  nothing. It applies only to `request_change` by a customer whose identity is verified (not
  `ambiguous`).
  - Eligible appointments: the contact's commitments of **any** type that are `scheduled`, not
    recurring, starting after the signal's `occurred_at`, and with no open request.
  - Exactly one eligible: select it, with new evidence `EVIDENCE_SOLE` recorded in
    `signal_resolution`.
  - Otherwise unresolved, saying "N eligible upcoming appointments", which goes to review as
    today.
- The brief and the operator's review say the appointment was matched as *the customer's only
  upcoming appointment*.
- The invariant "absence of evidence never selects a commitment" is updated in the docstring,
  the docs and ACTION_BOUNDARY, citing this authorization.
- Tests: zero, one and two eligible; a past appointment; a recurring one; a cancelled or
  `reschedule_pending` one; an ambiguous identity; and two of different types, which are
  ambiguous.

### C. Relative date windows (medium; bumps EXTRACTION_VERSION)
- **Extractor** (`olo/extractor.py`): a `request_change` with no definite date may carry
  `proposed_window`, the customer's phrase **verbatim**. It is grounded like a date: it must
  appear in the passage, and alternatives are refused. A separate `time_preference` is also
  returned verbatim ("mornings", "after 3"). If it is not null, the request goes to review in
  this phase; the request is not automated past it.
- **Resolver** (a new pure function, in Olo code): turns the phrase into
  `[window_start, window_end]` dates. It uses the signal's trusted send instant in the
  business time zone. The phrases form a closed set: `tomorrow`, `this week`, `next week`,
  `(this|next) <weekday>`, `any day next week`.
  - `next week` means Monday to Sunday of the following ISO week. Phase A's hours decide which
    days are open.
  - Any other phrase, a window in the past, or a window longer than `max_window_days`: no
    window, so review.
- **Ledger:** new `proposed_window_start` and `proposed_window_end` on `commitment_versions`
  (a migration), carried into `pending_*` by `current_state`. `proposed_date` stays null.
- **Trigger** (`olo/agent_trigger.py:399`): it refuses "named no date" only when there is
  neither a date nor a window.
- Tests: resolver table tests at week and month edges, at DST, and on a Sunday send.
  Extraction grounding, refusal of ranges and alternatives, the migration, and the trigger.

### D. Read-only availability search (medium; executor)
- A new business-socket op `slot_options` (stdlib, read-only, audited as an event and not a
  request). Its agent tool is `olo_reschedule_options` in the Olo plugin, not Hermes core.
- From one ledger read: the pending window, the event's duration and zone, and the rules. Then
  one paginated `events.list` per calendar across the window, reusing `_busy`'s query and
  `_occupies` and excluding the event being moved.
- Returns at most 10 free starts on the step grid that fall within hours, after the notice
  period, and keep the event's length, plus the window and rules it searched.
- A page Olo cannot finish reading, or an `Unclear` answer, is returned as `unknown`, never as
  free.
- Tests run against `FakeCalendarServer`: a busy block, all-day events, transparent events,
  pagination, DST and notice.

### E. Choosing among those slots when proposing (medium)
- `olo_propose_reschedule` gains `start` (an ISO instant) for a **window** request only. A
  request with a date keeps today's rule, where the time comes from the request.
- `move_proposal` takes a new branch for windows. `start` must be one of the starts that
  `slot_options` recomputes at that moment. For a window request a busy slot **refuses** the
  proposal, rather than only annotating it as F2 does. The check before the PATCH is unchanged.
- `completed_request` (`olo/draft_action.py:247`) and `move_confirmed` today match on
  `proposed_date`. For a window they accept the business's change when the new start is inside
  the window and is the approved slot. This is the one place Phase E touches confirmation
  logic, and it needs its own tests.
- `_reply_disagrees` is unchanged: the reply must write the new date and time, and it promises
  nothing more.
- The agent's guidance: propose the earliest offered slot unless the customer's own words
  prefer another.

### F. No slot, and other dead ends (small)
- No free slot in the window: the agent sends an acknowledgement with `olo_propose_reply`
  asking for other days. It makes no move.
- Several appointments, an ambiguous identity, or an unresolvable phrase: unchanged (review).
- A live acceptance test runs only at the end, and only on a separate authorization for one
  email, one move and one reply.

## Order and size

A, then B, then C, then D, then E, then F. A and B can start in parallel (separate files). C
needs A's time zone, D needs A and C, and E needs B, C and D.

## Out of scope

Recurring events. Buffers between meetings. Customers' own calendars. Several attendees.
freeBusy or any new Google scope. Time-of-day preferences beyond sending them to review.
Cancellations. Calendar-side reschedules.

## Decisions needed before building

1. The test business's hours, notice, step and maximum window.
2. Whether "next week" means Monday to Sunday (the hours then close the weekend), as above.
3. Whether to propose the earliest slot by default, or let the agent choose among the offered
   slots by the customer's wording.
4. Whether any time-of-day preference sends the request to review in this phase.
