# Business Context & Memory: what Olo knows about the business, and what it enforces

> **Superseded (X0.0, 2026-12-11)** by the four memory layers of the architectural redesign. Layer 2 here (`olo.agent_context`) and period scheduling (ACTION_BOUNDARY §14) were removed. What still holds: the executor enforces approved structured configuration only (its `scheduling` rules), never a recollection, summary or model's reading.

Status: architecture decision, 2026-12-08. Nothing here is built beyond the executor's
`scheduling` rules (ACTION_BOUNDARY §14.3). It records how knowledge about the *business*
relates to the rules Olo enforces, so later work keeps one authority.

## The four layers

Olo keeps four kinds of persistent knowledge. Each is per business, with no sharing between
businesses.

| Layer | Holds | Authority | Where |
|---|---|---|---|
| 1. Commitment ledger | What was agreed with each customer, and what they asked for | **Authoritative** for commitments | `olo.db` (one per business) |
| 2. Customer context | The brief the agent reads about one customer, built from the ledger, with the request's own words | Derived from 1, read-only | `olo.agent_context` |
| 3. Customer memory | Narrative history about customers (Hindsight observations) | Supporting only, never a fact or a date | One Hindsight bank per business |
| 4. **Business context & memory** | What the business is and how it operates: hours, services, notice, buffers, communication preferences, and what Olo has observed about it | See the split below | See the split below |

Layer 4 is not one store. It holds three kinds of knowledge, and they have different authority:

| Kind | Example | May it constrain an action? |
|---|---|---|
| **Business memory**: what the owner said or Olo observed, with its source, owner identity, scope (business) and time | "We're open Monday through Friday, 9 to 5, and need 24 hours' notice" (owner, by email, Dec 8); "the owner usually picks afternoon slots" (observed) | **No.** It informs recommendations and the agent's wording only |
| **Verified owner policy**: an explicit instruction from the verified owner, turned into a structured proposal | `{"hours": {"mon": [["09:00","17:00"]], …}, "min_notice_minutes": 1440}` with its source message | **Not until approved.** A proposal changes nothing |
| **Executor configuration**: the approved, structured rules | The executor's `scheduling` block | **Yes.** It is the only thing the executor enforces |

The rule: **the executor enforces approved structured configuration only.** A recollection,
summary or observation (Hindsight, a model's reading of an email, a learned preference) is never
an input to `SchedulingRules`. A learned preference may become a *suggested* policy that the
owner confirms. It never becomes mandatory by itself.

## Is the executor's `scheduling` the right enforcement interface?

Yes. It has the properties an enforced policy needs, whoever supplies it:

- **Structured and closed.** A fixed schema (`olo.executor.scheduling.SchedulingRules.load`).
  Every field is required with no default; unknown fields, overnight or overlapping hours, and
  non-dividing grids are refused. A wrong policy fails loudly at load, and a missing one refuses
  slot selection (`no_scheduling_rules`). Nothing is ever guessed.
- **Held by the trust boundary.** It is in the executor's own configuration, which the agent
  cannot read or write. Every slot is recomputed from it at proposal and checked again before
  the move.
- **Isolated per business.** One executor, configuration and store per business.
  `business_id` is checked on every request.
- **Explainable.** `describe()` is what the agent and operator are shown, and each choice says
  which rules it applied.

What it does not express yet (each an additive, validated field when a business needs it):
service-specific durations and buffers; closures and holidays; a furthest-ahead horizon;
date-specific hours. Communication preferences are not scheduling and would get their own
block, under the same rules.

What it lacks as a *policy record*: provenance (who set it, from which instruction), versions
and reversal. Today these come from the root-owned file and the release log (the accept release
guard prints the rules in force at each deploy). Editing JSON is the bootstrap, not the intended way for an
owner to change policy.

## The future integration point (not built)

The smallest path reuses the existing executor approval pipeline. It adds no new memory
database, no rules copied into Hindsight, and no agent that writes configuration:

1. **Proposal.** The owner states a policy in a verified owner channel. The agent (or an
   operator) turns it into a structured `scheduling` block and submits it to the executor as a
   new request operation, e.g. `config.scheduling`. The request quotes its source (the owner's
   message, its id and sender) and business. The executor validates it with
   `SchedulingRules.load` at proposal, as it validates every action, and refuses anything
   invalid.
2. **Approval.** The operator sees the proposed rules, the rules in force and the source.
   The owner approves it with one decision, under a grant only the owner holds (as
   `gmail.send` today). The agent never approves.
3. **Recording.** On execution, the executor appends the rules as a new version in its own
   store (`exec.db`): the version, the rules, the source, the approver and the time. Nothing is
   overwritten, so reverting means approving an earlier version again. The ledger is untouched.
4. **Reading.** Slot selection reads the latest approved version through one accessor in place
   of `ex.cfg.scheduling`. Today that value is read in one module (`olo/executor/reschedule.py`:
   `_search`, `_busy_job`, `_slot_found`, `_propose_in_period`), so the change is local.
   `executor.json`'s `scheduling` becomes the initial version.

Business memory (layer 4, narrative) may then record that the owner stated the policy and
which version it became, so the agent can talk about it. The rules themselves are read only
from the executor (`olo_reschedule_slot` returns them).

## Invariants for any later work

- The executor enforces only rules it validated and an authorised operator approved.
- No path runs from Hindsight, a model's output or a learned observation to the enforced rules
  without a structured proposal and an owner's approval.
- Every enforced rule carries its source, approver and time, and can be reverted.
- Business knowledge never crosses businesses: one executor, store, ledger and Hindsight bank each.
