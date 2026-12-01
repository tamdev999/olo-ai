# M4 action boundary (design)

**Status, 2026-12-01: designed, not implemented.** No business action exists, and no action tool is exposed. Nothing in this design is code yet: none of it would have a caller before the first action, and the contribution rubric rejects frameworks and hooks without a consumer. It lands in the same change as the first action, with that action's tests. What exists now and is reused is marked **exists**.

## Where it runs

| Party | May | May not |
|---|---|---|
| Business agent (Hermes, business profile) | read `olo_customer_context`; later, *propose* through one narrow proposal tool | execute, approve, read credentials, reach any other tool (`docs/olo/HERMES_PROFILE.md`) |
| Operator (`hermes olo ...`, a person) | approve or reject one proposal at a time with a fresh grant | approve in bulk or "always" |
| Executor (a separate OS principal, SECURITY_REQUIREMENTS §3) | execute an approved, current proposal once with its own write credential | anything else; it accepts only a request id |

## The seven requirements

| Requirement | Mechanism |
|---|---|
| **Correct tenant and customer** | The tenant is the business profile: one olo.db per profile, read at call time through `get_hermes_home()` (**exists**; two-profile test in `test_business_agent_profile.py`). The brief names its `business` binding and the customer's verified `contact_id` (**exists**: `resolve_customer` returns `verified` only for one unambiguous contact). A proposal stores `business_id`, `contact_id` and `commitment_id`. The executor re-reads the binding and re-resolves the contact, and refuses on any difference. |
| **Fresh authoritative state at decision and execution** | The proposal records a **basis**: the commitment's current ledger version id, status, slot and pending request, read with `olo.ledger.get_current_state` (**exists**). The executor reads it again inside `BEGIN IMMEDIATE` immediately before acting. It never uses the agent's copy, a transcript or memory. |
| **Check against current state** | A precondition per operation, on the fresh basis. For example, confirming a change requires `reschedule_pending` and the same pending request version the proposal named. A failed precondition is a recorded refusal. |
| **Explicit operator approval** | `olo.operator` grants (**exists**): a passphrase enrolled per business, stored as salted PBKDF2, exchanged for a 15-minute grant that is re-verified against olo.db on every decision. The model, agent and cron worker hold no passphrase. An approval binds the SHA-256 of the complete action (`olo.signals.canonical_json`; SECURITY_REQUIREMENTS §1): operation, destination, business, customer, commitment, all parameters, the basis, expiry, idempotency key and schema version. |
| **Auditable action and result** | Append-only `action_requests` and `action_events` tables (triggers reject UPDATE and DELETE), written in the same transaction as each state change, recording approver, grant id, hash, basis and result. The pattern is `operator_decisions` (**exists**). As with every SQLite trigger here, this is not tamper-proof against the OS account (§6). |
| **No duplicate execution after retries** | A unique idempotency key per proposal. The states are `proposed → approved → claimed → executed | failed | refused`. The claim is one conditional UPDATE (`WHERE state='approved'`) inside `BEGIN IMMEDIATE`, so a second claim finds nothing to claim. The provider call carries the key (a Gmail draft or message is tagged with it). After a crash between the provider call and the record, the executor looks for the tagged artefact before acting again. |
| **Reject stale approvals** | The approval is bound to the basis hash and an expiry. Any ledger change to the commitment (a new version, a new pending request) or an expired approval makes execution `refused: stale_basis` or `refused: expired`, recorded. A new proposal and approval are then needed. |

## Prerequisites before the first action executes

1. **SECURITY_REQUIREMENTS §3:** a separate execution principal (OS user or service) that holds the write credential, and nothing the business agent's OS user can read.
2. **A write scope decision.** Olo's grants are read-only today. Any Google write is an OAuth change and needs its own approval.
3. **§4:** approval through `hermes olo` (a CLI the operator runs), not a network endpoint, until §4 is met.
4. **The restricted business profile** (done: `HERMES_PROFILE.md`) with its check passing.

## Smallest viable first action

**Draft (never send) a reply to a customer's pending reschedule request.**
- The business agent, from a `reschedule_pending` commitment, proposes "confirm" or "decline" with a draft text.
- The operator approves one proposal with a grant.
- The executor, under a separate principal with `gmail.compose`, re-checks the basis and creates a Gmail **draft** in the customer's thread, tagged with the idempotency key.
- A person sends it from Gmail, or not. The ledger changes only through normal ingestion of what is actually sent.

It exercises all seven requirements. It is reversible (a draft), it contacts no customer by itself, and it needs one new write scope. It is not started.
