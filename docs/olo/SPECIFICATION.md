# Olo — Definitive Architectural Specification

Dec 11, 2026 · @Matt · consolidated Dec 13, 2026 (X1.1)

This document is the single source of truth for Olo's architecture and its development roadmap. It replaces the architectural investigation, the native-foundation investigation and every amendment made in conversation. Implementation prompts and audits work from this document alone.

Every approved amendment is written into the section it changes, marked with its name, and listed in the amendments register in section 11. Where a decision record in section 10 and a rule elsewhere differ, the rule as amended here governs; the decision records keep their original wording as history.

## 1. Product vision and governing principles

Olo is a promptless autonomous operating system for small businesses. It continuously observes business activity, understands the business and its relationships, discovers work on its own, prepares the appropriate action, obtains approval, executes, and verifies the outcome.

The owner never has to tell Olo that something needs doing. Olo should know what has happened, what is happening, what the business has promised, what remains outstanding and what should happen next.

Appointment rescheduling is a proof of concept for a generic architecture. Olo is not scheduling software, and no part of the architecture may take its shape from that one capability.

### Technical foundations

| Foundation | Role |
| --- | --- |
| Hermes | Agent runtime and orchestration: scheduling, agent execution, model access, tools, skills, profiles, hooks, gateways |
| Hindsight | Persistent memory and its intelligence: retention, retrieval, entity relationships, temporal understanding, consolidation, reflection |
| TypeSafe's Jev | Inexpensive structured decisions: whether work exists, how signals relate, what is urgent. An intentional architectural component |
| A generative model | Contextual reasoning, language understanding, writing and preparation. DeepSeek is the current choice for cost and performance. Nothing in the architecture depends on which model it is |

Olo extends Hermes and Hindsight. It is not an application that merely calls them, and it does not modify the Hermes core.

### Governing principles

1. **Models determine meaning.** Relevance, intent, correlation and business judgement belong to Jev and the generative model.
2. **Code maintains facts and guarantees.** Collection, storage, retrieval, validation, permissions, approval and execution are deterministic.
3. **No semantic gates in code.** No code interprets natural language, routes by wording, or selects an action. No capability has its own reasoning pipeline.
4. **Extend before building.** A native Hermes or Hindsight capability is used when it satisfies Olo's requirements. A custom component needs a stated, concrete requirement the native one cannot meet. Olo is not forced into an upstream abstraction that does not fit.
5. **Authority is explicit.** Every piece of information has one authoritative home and a known provenance. Derived knowledge never overwrites an authoritative fact.
6. **One writer.** The worker is the only writer of Olo's authoritative database.
7. **Approval is intentional.** Nothing acts on the outside world without an approval. A test approver exists so the whole pipeline can run unattended in development; it does not remove the gate.
8. **Human intervention is exceptional.** Ambiguity is resolved from context or by asking the counterparty. Work reaches the owner only for approval, for a reasoned handoff, for identity or missing configuration, or for an uncertain execution.
9. **Olo serves the whole business.** Customers, prospects, suppliers, employees and automated senders are all counterparties whose activity can be work.
10. **Simplest architecture that satisfies the requirements.** No reviewer models, redundant memory systems or speculative abstractions.

## 2. Target architecture and operating flow

Olo is one loop: observe, decide whether there is work, prepare it, get approval, act, and learn the outcome by observing again.

1. **Collect.** Adapters, run by Hermes cron, turn provider changes into signals and store the originals. Provider-authoritative state is recorded as it is.
2. **Identify.** Each outside address on a signal is resolved to a rolodex contact from verified identifiers; a signal has participants, not one counterparty (decision A). An identifier claimed by more than one contact, or in recorded dispute, stays ambiguous.
3. **Canonicalize and gather.** Code reduces raw records to canonical signals and gathers candidates for each: the counterparty's open and recently finished work items, open commitments, same-thread history and linked provider records. It interprets nothing.
4. **Decide attention.** Jev answers a small fixed set of typed questions: is this work, which existing work item does it concern, how urgent is it, and does a business-side message make a promise.
5. **Resolve uncertainty.** Anything Jev is not confident about goes to one generative triage call. Nothing uncertain is dismissed.
6. **Prepare.** A preparation agent, bound to one work item, reads context through generic tools, reasons, and ends in exactly one outcome: a proposal, a clarifying message, a handoff, a wait, or a reasoned finding that nothing is needed.
7. **Approve.** Proposals wait in the executor's queue for an approver: the owner, an operator, or in testing the policy approver.
8. **Execute and verify.** The executor performs exactly what was approved, once, and confirms the result against the provider.
9. **Return.** The outcome comes back through collection as new signals, is matched to its work item, and is retained in memory.

A clock makes time itself a source of signals, so work that exists because nothing happened is discovered the same way.

&#91;embedded content: Olo operating flow · 10 components over the four memory layers\]

The loop closes on the left: what the executor does comes back as signals, so every outcome is observed, matched to its work item and remembered. Models appear at three points only, and none of them can act.

### Trust boundaries

Four OS identities, each with one job. They exist today and are retained.

| Identity | Does | Writes | Reads |
| --- | --- | --- | --- |
| Worker | Collection, identity, canonical signals, Jev, triage, commitments, work items, clock, memory projection | Olo's authoritative database; both Hindsight banks | Providers, read-only; the agent's outcome store; the executor's status |
| Preparation agent | Preparation turns | Its own run and outcome store; proposals to the executor's socket | The authoritative database, read-only |
| Executor | Validation, approval enforcement, external writes, verification | Its own store; the providers, after approval | The authoritative database, read-only |
| Approver | Approves or rejects | Decisions to the executor's socket | The executor's queue |

Untrusted text, meaning anything a counterparty wrote, is read by Jev, by triage and by the preparation agent. None of the three can act: Jev and triage only decide attention, and the agent only proposes.

## 3. Component responsibilities and decision boundaries

### Components

| Component | Kind | Responsibility |
| --- | --- | --- |
| Adapters | Code, per integration | Fetch provider changes; emit signals; store originals; state each record's provider ID, counterparty identifiers and any provider-given times |
| Identity | Code | Resolve signals to rolodex contacts; create contacts for new counterparties, never for an identifier claimed by another contact or in dispute; never change an existing contact's data from a signal; keep automated senders out of the rolodex |
| Provider recorders | Code | Keep provider-keyed records and their versions, deterministically |
| Signal contract | Code | Produce one canonical signal per real event; recognise Olo's own effects; ensure each signal is processed once |
| Candidate gatherer | Code | Retrieve, by hard keys only, what a decision might need |
| Jev | TypeSafe model | Typed attention decisions with probabilities |
| Generative triage | Generative model, one call | Decide what Jev could not; write a work item's statement; decide merges |
| Commitment writer | Generative model: one shared extraction, then one matching call per counterparty with commitments to compare | Turn a business-side message's promises into typed effects on each counterparty's commitments |
| Work items | Data | The unit that is discovered, prepared, approved and closed |
| Clock | Code | Emit a due signal when a recorded time passes with nothing changed |
| Dispatcher | Code | Queue work items, claim one turn for each item, version and attempt, and keep its budgets; start the turn (X3) |
| Preparation agent | Generative model with tools, in Hermes | Understand the work in context and end in one outcome |
| Action registry | Code | Declare each action type: arguments, preconditions, placeholders, risk, executor handler |
| Executor | Code | Validate, queue, enforce approval, execute once, verify, reconcile |
| Approvers | Person or policy process | Decide |
| Memory projection | Code | Retain documents into Hindsight with scope, tags and provenance |
| Hindsight | Foundation | Retrieval, consolidation, mental models |

### Who decides what

| Decision | Owner |
| --- | --- |
| Which counterparty a signal belongs to | Code, from verified identifiers; an operator's identity decision when they are ambiguous or absent |
| Which counterparty a provider record belongs to | Code, from the provider's verified identifiers; or, when the record has none, an operator's identity decision on the signal that produced its newest revision (amendment A3, section 5) |
| Whether records are the same real event | Code, by provider IDs |
| Whether a signal is work | Jev; the generative model when Jev is unsure |
| Whether a signal belongs to existing work | Jev; the generative model when Jev is unsure |
| Whether a business message makes a promise, what it is and to whom, and whether the message keeps, changes or takes back an earlier one | Jev or triage answers the promise question, which is one of the things that call for the writer (C11); the generative model extracts and matches |
| What a counterparty wants and which record it concerns | Preparation agent |
| Which permitted option to choose; whether to act, ask, wait or hand off | Preparation agent |
| Whether a referenced record is real, owned, current, and the option permitted | Code |
| Whether elapsed time or a due date has passed | Code |
| From when a source's signals may become work | The owner, by an approved boundary for each source (A1, section 6) |
| Whether missing information has stopped being waited for | Code, on the approved retry policy; or the owner, by declaring its source lost (A7, A15) |
| Whether an action may happen | Approver |
| Whether it happened | Executor, against the provider |

No component reviews another model's reasoning. Whether one is ever needed is decided by evaluation evidence, not by design.

## 4. Hermes and Hindsight extension boundaries

Olo uses native capabilities wherever they meet its requirements. Each custom component below names the requirement the native alternative does not meet.

### Used natively

| Need | Native capability | How Olo uses it |
| --- | --- | --- |
| Scheduled, model-free jobs | Hermes cron no-agent jobs | Collection, discovery passes, the clock scan, memory projection |
| An agent with its own configuration | Hermes profiles | The preparation agent's profile |
| A fixed tool surface | `agent.disabled_toolsets`, enforced at every entry point | Only Olo's tools are offered to the preparation agent |
| A block at tool dispatch | The `pre_tool_call` plugin hook | Defence in depth behind the tool surface |
| Tools and commands | The Hermes plugin interface | Olo is a Hermes plugin: its tools, CLI and schedules register through it |
| One unattended agent turn | `hermes chat -q` | The dispatcher's turn launch |
| The agent's model | Hermes model-provider configuration per profile | The preparation agent runs on whatever model its profile names |
| Retention, retrieval, entity graph, temporal search | Hindsight retain and recall | All derived memory |
| Consolidation into durable knowledge | Hindsight observations | Enabled on both banks |
| Standing syntheses of what Olo knows | Hindsight mental models | Business memory, defined in section 5 |

### Custom, with the requirement that justifies it

| Olo component | Native alternative | Requirement the alternative does not meet |
| --- | --- | --- |
| Work items in the authoritative database | Hermes Kanban tasks | Kanban's board is writable by every worker and assumes one user owns all profiles. Olo requires a single writer, an agent with no write path to work state, and a versioned record the executor can check read-only |
| Olo's dispatcher | Kanban's dispatcher | Kanban workers automatically receive board tools, including one that fetches URLs, and its worker protocol assumes a workspace and a terminal. The preparation agent has a fixed tool surface and neither. Kanban also runs board, dispatcher and workers as one OS user |
| Worker-side memory projection | The official Hindsight plugin for Hermes | The plugin is conversation memory driven by an agent session: it retains turns and prefetches recall. Olo's memory is written by a scheduled worker from business records, one document per signal and record, with stable IDs, scope and provenance |
| The agent's scoped recall tool | The plugin's recall and reflect tools | The plugin cannot bind recall to one counterparty per run, returns unlabelled text, and gives the agent a retain tool. Olo requires run-bound scope, a provenance label on every item, and no agent write path |
| Owner-stated facts and enforced configuration | Hindsight mental models | Mental-model content is generated by reflect and cannot hold a statement verbatim. Authoritative statements need exact storage |
| OS-identity separation and identity-checked sockets | Hermes profile isolation | Hermes isolates by configuration within one OS user. Olo requires that the process reading untrusted text cannot write authoritative state or reach credentials |
| The Jev client | None | Jev is not a Hermes provider; it is a typed-decision API |

Three patterns are adopted from Kanban's design without adopting Kanban: an idempotency key on creation, one record per attempt, and separate accounting for rate-limited runs.

### To be decided by verification

| Question | Native candidate | Rule until verified |
| --- | --- | --- |
| Worker-side generative calls | Hermes `ctx.llm`, which offers structured output validated against a schema, host-owned credentials, a provider allowlist and a registrable task that can be routed to a chosen model | **Decided (decision B, product owner, 2026-12-13), closing assumption A1:** the X0.5 experiment found `ctx.llm` unsuitable from the scheduled path (no supported `ctx` in a no-agent shim, a self-asserted plugin identity, no budgets, an allowlist on overrides only). The first worker-side call, built in X2, goes through one provider-neutral client inside Olo, as decision B specifies (`olo.models.generative`, X2 Stage 2 increment 3). Revisit if upstream closes these gaps |
| Capability playbooks | Hermes skills | The target is a Hermes skill per capability. The preparation profile currently disables skills. Playbooks stay as files owned by each capability until read-only skill loading is shown to work without exposing skill-management tools |
| Olo's HTTP wrapper for Hindsight | The official `hindsight-client` library | Replace only if the library keeps the loopback-only, no-redirect guarantees. Not required for any milestone |

All worker-side generative calls go through one seam, so the first answer changes one module and nothing else. No provider-specific name may appear outside that module.

### Reserved for the owner-facing surface

Kanban cards with gateway notifications, and the official Hindsight plugin in a trusted owner profile, are the native candidates for how the owner later sees handoffs, approvals and conversation with Olo. They sit on the owner's side of the trust boundary, where a single-user model is correct. They are outside this roadmap.

## 5. Memory architecture and information authority

Olo has four logical information layers. They are responsibilities, not four engines: authoritative records live in Olo's database, and Hindsight provides the intelligence over them.

| Layer | Holds | Authoritative store | Hindsight's part |
| --- | --- | --- | --- |
| Rolodex | Persistent identities and relationships of every counterparty, under stable IDs | Olo's database | Entity relationships in recall |
| Interaction ledger | The complete history per counterparty: interactions, provider records, commitments, work items, outcomes | Olo's database, read as one timeline | Temporal and semantic recall over the same history |
| Base layer | Complete original source data: full emails, events, documents | Olo's content store, immutable and hash-verified | Retains documents derived from it, each linked back |
| Business vault | What the business is and how it operates: owner-stated facts, enforced configuration, operating context, learned experience | Olo's database and the executor's configuration for the authoritative parts | The business bank for learned experience |

### Classes of information and their authority

Seven classes of information must never be conflated. Each has one writer and one authority.

| Class | What it is | Authority | Written by | May it authorize an action? |
| --- | --- | --- | --- | --- |
| Provider state | What exists in Gmail, Calendar and later providers | The provider | Adapters, deterministically | It is the fact actions are checked against |
| Enforced configuration | Rules code enforces: time zone, hours, notice periods, caps, approval policy | The owner | An owner-approved change | Yes; it is the rule |
| Owner-stated facts | Services, policies, tone, standing answers, persona, as the owner stated them, verbatim | The owner | The owner, or a draft the owner approves; with source, author, approver, time | No; they inform reasoning and may be stated to counterparties |
| Business commitments | What the business has promised a counterparty | Derived; never presented as provider state | The worker, from a generative call over business-side messages, with the source attached | No |
| Interaction history | What was communicated and done | The original signals | Adapters | No |
| Work items | What Olo needs to do | Olo | The worker, from Jev and triage decisions and from collected outcomes | No |
| Learned business knowledge | What Olo has observed about how the business and its counterparties behave | None; advisory | Hindsight, by consolidation and reflection over retained documents | No; it may only inform a choice among permitted options |

### Commitments

A commitment is a lightweight record: one counterparty, what was promised in free text, an optional due time, a status, and derived provenance. There are no fields per kind of promise. A correction is a new version; nothing is overwritten. The clock fires on the due time, so an unkept promise becomes work.

- **One counterparty (C1).** A commitment never has an audience. A promise made to several visible parties is recorded as one commitment per promisee, each with the same source message, and each then lives its own life (C5). Its counterparty never changes.
- **Source.** A commitment's source is the signal of each version: the latest message that made, changed, kept or took back the promise and still stands. Its state follows from what its messages support (C19.6, section 6, The commitment writer).
- **Status.** Open, fulfilled, withdrawn, or retracted. Withdrawn is the business taking a promise back. Retracted means recorded in error or no longer supported by its source (C8). It is terminal: a retracted commitment is never a candidate, never fires the clock, its projected document is retired, and a promise found again is a new commitment.
- **Support is a current fact (C20.1).** What a message asserts of a commitment is supported only while the message is, by the records as they now stand, business-side (R12) and addressed to that commitment's counterparty. Code reads this from the canonical records wherever it matters. It needs no outcome and no decision.
- **Unsettled (C19.3, C20.2).** While a counterparty is owed a replay (section 6, The commitment writer), or a message asserts something of their commitments that it does not support, all of their commitments are unsettled. No due signal fires for them, they appear in no discovery context, they are not projected, and neither a copy already projected nor anything learned about the counterparty is recalled. This holds from the moment the disagreeing record is stored. The counterparty still counts as having open commitments (M7), and health counts them.
- **Due.** A commitment is due when it is open, settled, its due time has come, and that time is stated by a standing assertion and falls at or after the activation boundary of the source whose message states it (A6, section 6, The clock). A day with no time of day is due by its end, in the business's time zone. One whose due time precedes that boundary is shown as context, marked "due before activation", and is never due.
- **A gap hides nothing (A11).** While a message involving a counterparty could not be read in full, their record has a gap (section 6, Missing information). Their commitments are not unsettled by it: they stay visible, replays run, and a due one stays due.

### Provider records

A provider record mirrors something that exists in a provider, such as a Calendar event. The provider is its authority, so Olo records what the provider says and never queues it for a person.

- **One record per provider key.** A record's identity is its provider key alone. Two records for the same provider object cannot exist.
- **The counterparty is a versioned attribute.** Each version carries the counterparty resolved from the provider's verified identifiers at that time.
- **Reassignment is a new version.** When a revision's verified counterparty differs from the record's current one, code applies the revision to the same record as a new version carrying the new counterparty. It does not create a second record, skip the revision, or ask an operator.
- **History is preserved.** Earlier versions keep the counterparty they had. The previous counterparty's timeline shows the record up to the reassignment, and the reassignment itself.
- **Identity is untouched.** Reassignment never merges or edits contacts. Aliases such as an iCalendar UID belong to the record and stay with it.
- **Freshness follows.** The record's version increases, so any proposal whose basis includes that record is refused, whichever counterparty it was prepared for.
- **At most one counterparty (decision A, built in X2).** An event with several outside attendees is recorded with none, not held for an operator. When re-settlement or migration changes a Calendar signal's participants or its provider-counterparty determination, the signal is decided again by the provider recorder under the existing ordering and ownership rules.
- **Ordering and ownership (Fable, X1 technical remediation; the full rule is in section 10, X1).** A version belongs to the counterparty recorded on it. Only a revision newer than the newest applied one can change the counterparty; a late revision is recorded under its own counterparty and never becomes current. Current state comes only from the current holder's versions. The previous holder keeps an ended marker that names nothing of the incoming side.
- **Recurring records (Fable, X1 final correction; full rule in section 10, X1).** A series and each occurrence are separate records; an occurrence belongs to the counterparty its own revision names, and reassigning the series never changes an occurrence's owner.
- **Operator-established ownership (amendment A3, Fable, X1.1).** A second, explicitly labelled source of a record's counterparty, beside the provider's verified identifiers: an operator's identity decision on a signal, which is already a permitted reason for work to reach a person. The decision changes no existing version — not its counterparty, state or source. It reaches the record only when the signal produced the record's newest applied revision and the record has no counterparty. Then, in the same transaction as the identity decision, one ownership version is appended (change `counterparty_changed`, source the operator decision, time the decision time, so it never makes a later provider revision look stale) and the current state is restated as the new holder's own version; if the ledger refuses either write, both and the identity decision roll back. Otherwise the record is unchanged, the signal is still resolved, and the decision states why: a later revision exists (assign that one), or the provider names a counterparty (the provider fact stands). Historical versions stay no one's; the holder's history of the record begins at the ownership version. A later revision naming a counterparty prevails as for any reassignment. A revision naming no outside party leaves an operator-established association in place and ends a provider-established one, as before. It applies to exactly the record the signal produced: a series and its occurrences are assigned independently, and the series re-queue runs as for any change of its counterparty. Projection follows the versions with no special case and writes no ended marker, since there was no previous holder. The record's version increases, so pending proposals on it are refused. A revision naming several outside parties is a provider fact about the counterparty: from that version the record has none, and any association ends, operator-established included. Only a revision naming no outside party leaves an operator-established association in place, and only then can an operator's decision establish one. An outside organiser counts as an outside party.

A record's counterparty after its newest revision (decision A with amendment A3; Fable, X2):

| Newest revision names | Provider-established holder | Operator-established holder |
| --- | --- | --- |
| No outside party | Ends, under the existing rule above | Kept |
| Exactly one | That party | That party |
| Several | Ends; record has none | Ends; record has none |

### Hindsight: two banks

| Bank | Contains | Retained from | Never contains |
| --- | --- | --- | --- |
| Counterparty bank | What each counterparty said and what happened with them, tagged by counterparty | Canonical signals, provider records, commitments, outcomes | Anything presented as business policy |
| Business bank | How the business operates and what Olo has learned | Owner-stated facts, enforced configuration as documents, and outcome records: action type, approver decision and reason, de-identified and rendered by code | Counterparty-authored text |

A document derived from counterparty-authored text can never target the business bank, and nothing in the business bank identifies a counterparty, because the business bank is recalled in every counterparty's run. The projection fails closed on any attempt. Its gate compares identifiers and names Unicode-normalised, reads only a document's identifying content (never its own structural markers, such as the business tag), and matches counterparties' full names only — the weakest control in the design (section 11, known limitations).

### What reaches the business bank

Every outcome is retained twice, in two forms, because the two banks are recalled in different places.

|  | Counterparty bank | Business bank |
| --- | --- | --- |
| Form | The full record with identity: what was proposed, the decision, the owner's reason in the owner's words, what followed | A de-identified statement rendered by code from a fixed vocabulary and the action's declared outcome facets |
| Example | The owner rejected moving this customer's consultation to Thursday at 8:00 am, with the reason they gave | A proposed calendar move to a weekday 8:00 am slot was rejected by the owner |
| Recalled in | That counterparty's runs only | Every run |

Three kinds of experience contribute.

- **Executed outcomes.** The action type, its outcome facets and the verified result.
- **Owner feedback.** The decision (approved, approved after edit, rejected, expired) goes to both banks. The owner's free-text reason is about one work item, so it goes to the counterparty bank only, with owner provenance. Guidance meant for the whole business is entered as an owner-stated fact, which is the explicit route into the vault.
- **Counterparty corrections.** Never their text. A correction is recognised structurally: an executed action on a record is followed, in the same work item and after a counterparty signal, by another executed action on that record. The business bank records that the first action was amended after the counterparty responded.

No model writes a business-bank outcome statement, because a model summarising one case could carry its details into every other. Code renders them; Hindsight consolidates them into observations and mental models. Olo writes no learning code.

### Business memory is foundational

The business bank is populated from the first memory milestone, not when a feature asks for it. From that milestone:

- Owner-stated facts and configuration are projected into the business bank as they change.
- Every executed outcome and approver decision is retained, in the two forms described above.
- Consolidation is on, so Hindsight forms observations from that history.
- A small set of mental models is defined over the business bank, starting with how the business operates and how the owner has responded to proposals, each refreshed after consolidation.
- The preparation agent can recall from the business bank, labelled as learned knowledge.

Olo writes no code that detects, scores or learns patterns. Features that act on learned patterns, such as earned autonomy, are deferred; the memory they need is not.

### Two retrieval paths

| Path | How | Property | Use |
| --- | --- | --- | --- |
| Exact | Counterparty ID, then the timeline, then any original by handle | Complete and deterministic, over what Olo could read | Anything the agent states as fact or acts on must be reachable this way |
| Semantic | Hindsight recall, scoped by code to the run's counterparty or to the business bank | Probabilistic; can miss | Finding what the agent did not know to ask for |

Both mark each gap in the counterparty's record at its message's position (A12): when the message was sent, what kind of information is missing, and nothing of the message. Neither the absence of an entry there, nor of anything recalled, shows that something did not happen.

### Rules

- **Provenance is recorded, not inferred.** Every fact and every recalled item carries one of owner-stated, counterparty-stated, provider state, derived, or learned, set by code from where it came from. A signal is provider state only if its kind is declared so; any other kind is counterparty-stated (fails closed), so it can never authorise an owner fact.
- **Only the current authoritative form is recalled.** A projected document is recalled for a counterparty only as the copy Olo confirmed for the rendering its authoritative record produces now. A corrected owner fact or an updated commitment is never presented in an earlier form, and neither is learned memory derived from that form. A derived item's citations are Hindsight's claim, not proof of everything its text drew on. Learned memory is therefore current only by scope: one counterparty, or the business bank. It is recalled only while every consolidated document the server may hold in that scope is in its current rendering and no invalidation of the scope is owed; a counterparty's also only while their commitments are settled (C20.2). A signal document whose signal is recorded as superseded, and a retracted commitment's document, are retired. A document that is merely not projected at present, such as an unsettled commitment's, is not retired and is not recalled; if consolidation reads it, it withholds its scope's learned memory, and health names it.
- **Replacement.** Hindsight keeps the facts it extracted from text that has not changed, whatever else about a document changes. Olo therefore never retains a changed rendering over an existing document: a document whose rendering changes in any fingerprinted attribute is deleted and then retained anew, and a retain over an existing document is permitted only as a retry of the identical rendering. A rendering is confirmed only when retained this way.
- **Derived invalidation.** Replacing or retiring a consolidated document owes the invalidation of its scope, recorded before the deletion is sent. The deletion does not wait for consolidations. Once no consolidation of the bank is unsettled or listed by the server, the scope's observations are cleared and confirmed absent. Only then is the bank consolidated again and, in the business bank, a mental-model refresh requested. Olo never requests an unscoped consolidation of its own banks. The clear waits for every deletion the scope still owes, including a queued retirement of a document Olo does not track, and learned memory is withheld until then. If observations that cite nothing remain in a counterparty's scope, the invalidation of the whole bank is owed and the bank is cleared.
- **One representation.** One representation of a canonical signal is projected.
- **Unsettled operations.** Hindsight acknowledges a cancellation before its worker stops, and reports nothing when that worker finishes. An operation is settled only by the worker's own terminal status on an operation Olo did not cancel, by the server not knowing it on a later poll, or, for a cancelled operation or a retain the worker reported failed, by a restart shown after it in the order of Olo's own records (A37–A43, below). While an unsettled operation names a document, only a retry of the identical rendering may be sent for it; a changed rendering is neither deleted nor retained, and a retirement is not final. On a budget stop Olo submits nothing new and cancels nothing. It cancels only retains, and only on timeout. An overdue consolidation or refresh is reported, not cancelled.
- **Which restart settles a cancelled operation (Fable, A37–A43).** Order comes from Olo's own records and never from a time. A clock can step, and a run records with the time it began.
  - **A37 The record and the stamp.** The lifecycle record is the supervisor's append-only record of Hindsight's starts, stops and adoptions; a position is a row's place in it. When Olo records an operation cancelled, or a retain failed by the worker, it writes the latest position on the operation in the same transaction, read after the server's reply. A later cancellation request for the operation or a child writes it again, so it only moves forward. Times stay for display and timeouts.
  - **A38 A start is three records.** *Begun* is written before the process is created, once the process identified before it is verified gone; *identified* gives its pid and birth; *confirmed* is written once, at its first healthy answer that the operating system attributes to that process. The answer alone proves nothing. Where neither the process nor another can be shown to have answered, nothing is recorded.
  - **A39 A supervisor restart settles an operation** when the record in force at its stamp is an identified start, a start begun after the stamp was identified and confirmed, and no adoption is on record from the first of these through that confirmation. What is recorded later does not undo it. A tie or an unreadable record settles nothing.
  - **A40 An adoption is a server answering that Olo did not identify.** A start begun and never identified counts as one. An adoption in the span above closes this route to the operation for good.
  - **A41 An operation recorded before this rule** is stamped once, at the upgrade, and marked legacy; nothing an earlier build concluded carries over. A supervisor restart after the upgrade settles it only if a start was in force at the upgrade and no adoption is on record anywhere up to the confirmation. Its recorded time can only withhold: one not after the first recorded start is not settled this way.
  - **A42 A host restart settles any of them.** The operating system's identity for the current boot is recorded with each stamp and each lifecycle record. An operation is settled when a record after its stamp carries another identity, because no process survives the host. It rests on Hindsight running on Olo's host. A boot time is not an identity; a host that gives none has no such route.
  - **A43 No new authority to restart.** Olo restarts neither Hindsight nor the host to obtain settlement, and a waiting operation neither causes nor hastens the supervisor's restart of an unhealthy server. Every protection of an unsettled operation stands until one of these routes settles it. Health names the route for each waiting operation and never offers a supervisor restart that cannot release it.
- **An owed refresh is settled by its own operation (Fable, A36).** The mental-model refresh owed after a deletion is settled by the confirmed completion of an operation Olo requested after recording it, for every model, and never by comparing times. The order is that of Olo's own records: requirement recorded, then operation requested, then that operation confirmed complete.
  - An operation requested before the requirement was recorded never settles it.
  - A request the server folds into an operation it already had counts only if the server reports that operation had not started when the request was made. Otherwise Olo requests another.
  - Where the order cannot be established, the requirement stays owed and is requested again.
  - A timeout only asks again when no confirmation arrives. It settles nothing.
- **Derived memory flows one way.** Nothing in Hindsight writes back into the four layers. A learned pattern becomes a fact or a rule only through an owner-approved change.
- **Every derived memory links to its source** by the handle of the original. The links are those Hindsight reports and may be incomplete.
- **One copy of each rule.** The agent reads the same configuration the executor enforces.
- **Olo builds no embedding, reranking, consolidation or memory-learning system.** Those are Hindsight's.
- **Isolation.** Each business has its own database, content store, executor and pair of banks.
- **Encryption at rest** is a product requirement that is not yet met. It is deferred during local development and covers the database, the content store and Hindsight's storage. Data sent to model providers is a separate exposure with its own decision.

## 6. Work discovery

Discovery turns everything Olo observes into work items, or into a recorded decision that no work exists. It runs in the worker.

### Canonical signals

Code prepares a canonical signal before any model sees anything. These are rules about records, never judgements about content.

- **One event, one signal.** A message's metadata record and its content record are one canonical signal. Auxiliary record kinds, such as label changes and deletions, are not presented for decision. Its identity is its source and provider message ID, whichever record arrives first. Content is authoritative once readable. A later record of the same message is a representation of that signal, never new evidence.
- **Olo's own effects are recognised.** A sent reply or provider change made by the executor is matched by provider ID to its work item. It records the outcome and is checked for promises. It does not open new work. Its commitments are written from the message as collected, never from the proposal's text.
- **Business-side activity is visible.** Messages the business sends by hand and changes it makes directly in a provider are signals like any other.
- **Automated senders** get no rolodex contact. Their messages are signals with no counterparty.
- **Participants (decision A, built in X2 and X3).** A signal has participants, not one counterparty: every outside address is resolved on its own by the exact-identifier rule. The signal appears in each participant's timeline and counterparty memory; nothing else about one participant reaches another, and a Bcc recipient is never shown to others. Several participants is not ambiguous identity. An address that is an active identifier of a contact is always a participant. A contact is created for an unknown address only from a message the business sent, from the sender of a message it received, or from a co-recipient of a received message whose recipients include one of the business's own identifiers. Any other unknown address is recorded on the signal as unknown and is never dropped. Every address on a signal has a recorded disposition: own, participant, contested or unknown. When the business's identifiers, a contact's identifiers or a dispute change, signals carrying an affected unknown or contested address are settled again by the same rules. A signal carrying an unknown outside address is treated as having several participants wherever that restricts context. Settled associations are permanent. An address recorded on a signal as a participant or as the business's own keeps that record whatever later happens to the identifier; re-settlement changes only unknown and contested addresses. What a contact is shown of a signal is decided by that signal's recorded dispositions, never by who holds an address now. An unknown address is settled to a newly identified contact for all its signals only if no other contact has ever held it; otherwise only for signals dated at or after the new holder acquired it. For Calendar, an event the business organises is treated as a message it sent, an outside organiser as a sender, and a co-attendee as a co-recipient; no contact is created from an event the business is not on. No contact is created by observation for an address any contact has ever held. An operator's decision on a signal attributes only the address it decides. A signal settled before participants keeps the contact it was settled to. An address on it is attributed to that contact only if the ownership history shows the contact held it at the signal's date, or the contact holds it now and no other contact ever has; otherwise none is attributed. A signal's dispositions are the union of its records'. A later record adds addresses and may settle unsettled ones; it removes and reassigns nothing.
- **Ambiguous identity.** Only one address claimed by more than one contact, or in recorded dispute, is ambiguous; it stays ambiguous through every stage, and no contact is created around it. The signal is presented without counterparty-scoped context. It can open work; preparation on it can only hand off until identity is settled. A signal whose first settlement finds a contested address is ambiguous as a whole and has no participants. A signal already settled is never made ambiguous: an address on it that later becomes contested stays unsettled, is settled to no claimant while the dispute is open, and is settled again under the date rule when it closes. An operator's decision settles one contested address for that signal. The signal is resolved only when no address on it is contested; its participants are then recorded in one transaction, and no contact is created before that.
- **Calendar attendees.** A participant's view of an event names the organiser, the business and that participant; other attendees are removed. With no participant, no outside attendee is shown. Exact reads, projected documents and recalled memory use one rendering.
- **A missing part.** Content that has not arrived, or cannot be read, is waited for and asked for again (Missing information, below). Recorded evidence that the source no longer has it (the message deleted, not found when fetched, or the source declared lost by the owner) lets the message be decided on its metadata meanwhile. Its content is missing all the same.
- **Processed once.** A processed-signal record keyed by source and signal ID prevents duplicate work after a retry. The record is keyed by canonical signal and states the representation, participants and direction judged. A decision is reconsidered only when content first becomes readable after a metadata decision, when settlement adds a participant or ends ambiguity, when the signal's judged direction changes (C10: its records now disagree, so it reads as counterparty-authored), or — for a signal answered by an undetermined or hidden item — when the signal's audience kind changes (Fable, T6: a Bcc recipient found to be the business's own adds no participant, yet without this the item would stay handoff-only indefinitely). Like the others, that trigger owes nothing while the message waits for content or its identity is unsettled. A message any of whose records has identity pending or failed receives no decision.

### The activation boundary

Olo is connected to sources that already hold years of history. History is ingested in full, within the configured backfill scope, and serves as context and for reconstructing commitments. It never becomes work by itself. Events since activation may open work, historical matters included (product owner, 2026-12-20; Fable's rulings A1–A6).

- **A1 The boundary is a record.** Each source (a mailbox or other connection) has one activation instant, versioned and append-only, with the owner who approved it. Only the bound owner identity approves one; anything else is refused. A source connected later gets its own, never earlier than that of the source the business activated first. Moving a boundary earlier is a new approved version: signals that now fall after it owe the work question in the ordinary way. Moving it later closes no work already opened. Until a source has an approved boundary it is not activated: nothing on its signals is decided. Once any source has been activated, health names each one that has not.
- **A2 Historical.** A signal is historical if its message time precedes its source's boundary. That is the time C14 orders by, never the time of arrival, so backfill that arrives after activation is still historical. A signal whose provider states no message time is not historical (I3). This is computed whenever it is read and stored nowhere.
- **A3 Never asked the work question.** Code records a historical signal's decision with its own typed kind, "not asked: precedes the boundary". It uses no model and no budget, and holds no probability. It is not a "no work" conclusion: U1's two deciders are untouched and nothing is dismissed. Canonicalization, linked records, memory and timelines treat the signal exactly as any other. A reconsideration trigger (content upgrade, audience change, direction change) re-runs commitment writing only.
- **A4 Commitments are written from history.** C1–C20 apply unchanged. A historical decision asks no one, so its promise question is not conclusively "no" and the writer is owed (C11): its extraction answers whether the message makes a promise. Because order is by message time (C14), history is written before later mail to the same counterparty.
- **A5 Work about historical matters.** Discovery for a signal since activation reads historical signals, commitments and memory as context under E and M. A historical signal belongs to no work item itself. An open historical commitment counts under M7, so Jev alone may not dismiss a message from that participant.
- **A6** is under The clock.

### Candidate gathering

For each canonical signal, code retrieves by hard keys only, per participant and per thread (decision A): the signal's authored text and sender; the counterparty's facts as code can state them — name, organisation, first and last interaction dates, and any owner facts scoped to that counterparty, verbatim (Fable, before X2; this replaces an earlier "one-line summary" that nothing produced); work items that are open, plus those finished within a configurable window (30 days by default) or in the same thread; open commitments; earlier messages in the same thread; provider records linked by ID; the business profile; and every relevant time fact computed and stated in words. Sharing a counterparty or a thread makes something a candidate. It never decides that two things are the same matter. A time fact's distance in days counts calendar dates in the business's time zone, never elapsed hours.

**What may be a candidate (Fable, X2).** An item is a candidate only through a participant it has in common with the signal: a member of both audiences. Sharing a thread does not make an item a candidate if the two have no participant in common. Items and signals that both have no outside party, such as automated notices, are candidates only through a positive link: a provider thread in the same mailbox, or a linked provider record. The same automated sender, the same subject, or the absence of participants is never a link. Undetermined and hidden items (see Audience kinds below) are never candidates, and an undetermined signal has none.

**Separate contexts (Fable, M2, X2).** Everything retrieved is placed only in a context every reader of it may see.

- The *shared context* serves the signal's audience. It holds the signal as every member sees it, the candidates every member may read (an item version is readable only if everyone the view serves was in its audience), earlier thread messages every member was visibly on, and the business's own facts: the profile and unscoped owner facts.
- A counterparty's own facts are in the shared context only when the signal has one outside party in all. A Bcc recipient, several parties or an unsettled address restrict the shared context to shared facts, with no stated cause.
- A *participant context* serves one outside party, Bcc recipients included, who has candidates not every member may read. It holds the signal as that party may see it, their own facts, thread messages and candidates. No two parties' private material is ever in one context.
- A Calendar event names no attendee to another.
- Counts of outside parties use the message's combined records, so an address found only in content counts.

**Blocked candidates (Fable, E3).** An item whose audience was expanded and whose statement is not yet rewritten is never shown. It stays in view of scheduling: a signal that would have it as a candidate waits and is retried, so its temporary unavailability cannot open duplicate work.

**The answering item is not its own candidate.** When a signal is reconsidered, the item already answering it keeps it whatever the passes say (W6), so it is not among the signal's candidates; its own version is checked when the decision is written (W5).

**Linked provider records (Fable, P1–P5, X2).** Discovery reads a provider record only through the provider-record layer's neutral interface: the record's current state, and the newest stored revision of its provider object. It contains no provider's logic. A record held by a counterparty is stated only in that counterparty's own one-party context, from its current state. A record with no counterparty, such as a meeting with several outside attendees (decision A), follows P1–P5.

- **P1 Who may see it.** The signal being judged must itself link to the record by ID; a shared thread is not enough. Code tests the signal's audience kind, never whether a view is empty: "none", "undetermined" and "hidden" signals all serve an empty view.

| Context | The record is stated when |
| --- | --- |
| Shared, or one participant's | Everyone the context serves is an outside party on the newest revision |
| Participant-free ("none") | The newest revision also has no outside party |
| Undetermined or hidden signal | Never |

- **P2 The newest revision, not the newest version.** Who is on the record is taken from the newest stored revision of its provider object, found by provider key and provider time. A revision that changes only attendees writes no new record version, so the newest version may still cite a revision naming someone since removed. A late revision is never the newest. The record is withheld when that revision is missing, unreadable, not yet processed, refused by the ledger for good (its state then predates the revision), ambiguous, or its identity is pending or failed. A Calendar deletion stub omits its attendees, so who is on the event cannot be read from it: it withholds the record.
- **P3 Current state only.** The state is the current holder's current state, recorded since the latest change of counterparty. "No counterparty" is not one continuous holder: an earlier period with none may have involved other people. Without such a state the record is omitted, never stated as having no time. The same rule applies to a record with a counterparty.
- **P4 What is stated.** The record's type, an opaque reference, its status (scheduled, awaiting the business's response, or cancelled) and its current time in words. Never attendee names or counts, the organiser, title, description, location, provider key, a time it held before, its history, or why it has no counterparty. The signal itself is shown under its own visibility rules.
- **P5 Omission and linking.** An omitted record is simply absent, with no notice or reason. Its ID still serves as a positive link (K2), which never permits showing its contents. Records do not enter restatement, which is written from signals only (E4).

Being on the current event is what entitles someone to its current time. Someone removed from it, or who only received an email mentioning it, has no such entitlement.

### Jev

Jev is TypeSafe AI's decision model. It evaluates typed questions against a supplied state and returns structured answers with probabilities. It does not generate text or explain itself.

| Property | Documented value | Consequence |
| --- | --- | --- |
| Primitives | Choice, Score, Noul (a 0 to 1 truth value), Box for images | Jev answers; it never writes |
| Batching | Several questions per request, each evaluated in isolation on the same state | One shared pass per signal, plus a participant pass for each party with candidates not every member may read (Fable, M2) |
| Context | 64k tokens per request, 32k per question | State is small and selected by code |
| Price | $0.042 per million input tokens; output free | Every signal can be judged |
| Weaknesses | Literal reading; dates treated as text; counting, arithmetic, multi-step inference; accuracy falls with irrelevant state; injected content can sway it; Choice favours the first option | Code states time facts in words; questions are plain and positive; one Noul per candidate, not one Choice; uncertainty goes to the generative model |
| Calibration | Trained to be calibrated across groups; thresholds to be tested on one's own data | Thresholds are set on an Olo calibration set. Who supplies the labelled calibration and held-out material is unresolved (section 11) |

The model is pinned to a named version, never to a moving alias: `jev-1.16.0`, adopted by the product owner on 2026-12-18 at increment 3's acceptance, before any calibration material is run (it was `jev-1.14.0` until then). A threshold set names the version it was calibrated on and is void for any other (U4).

**The questions.** Four, generic, and none names a capability, a topic or a kind of sender.

| Question | Primitive | Used for |
| --- | --- | --- |
| This requires the business to act or reply | Noul | Whether work exists |
| This concerns the same matter as the stated work item | Noul, one per candidate | Attach to existing work, reopen finished work, or open new |
| How urgent this is | Score | Ordering the queue |
| The business makes a promise in this message | Noul, business-side messages only | One of the things that call for the commitment writer (C11) |

**Jev receives exact retrieval only.** No Hindsight recall is added to its state, because unrelated text lowers its accuracy. If evaluation shows Jev missing work that needs history to recognise, retrieval for Jev is revisited; deep memory is a core property of Olo, and this is a starting point, not a limit.

**Thresholds and uncertainty.**

- A high probability opens or attaches work. A low one dismisses. Everything between goes to generative triage.
- Dismissal needs much stronger evidence than opening.
- Jev alone never dismisses a signal from a counterparty with open work or commitments, or one in an active thread. Those go to triage.
- Nor one from a participant whose record has a gap (A13). Code enforces that when it combines the passes' answers, and tells the shared pass nothing (A17, Missing information).
- The promise question uses the same three bands.
- Every dismissal records its decider and evidence (U1–U6 below), is recoverable (W6) and is sampled in audits. Miss rates are reported separately for each decider.
- Jev's dismissal stays disabled until thresholds are calibrated. If Jev is unavailable, triage decides.
- A Jev decision only authorizes preparation. An injected message can at worst cause one wasted turn.

**Two deciders (Fable's I3 ruling, U1–U7).** The specification read literally would let no signal be dismissed before calibration, so every newsletter and receipt would open work. I3's purpose is that a doubtful signal is never dropped; a model that read the signal and answered "no work" outright is not doubtful.

| # | Ruling |
| --- | --- |
| U1 Two deciders | A signal is dismissed only by a conclusive no-work decision: Jev's, with a probability beyond the dismissal threshold in force, or triage's explicit typed answer |
| U2 Triage's three values | Work, no work, or cannot tell. "Cannot tell" opens work (W4). A failed or malformed response is no answer: nothing is written and the signal is retried (S2). Neither ever dismisses |
| U3 Before calibration | No dismissal threshold is in force, so Jev never dismisses alone. This is the same switch as M7, and triage is told only that Jev may not dismiss. Every dismissal is then triage's |
| U4 Thresholds are a record | A threshold set is versioned and names the Jev version, the calibration material and who approved it. A provisional set may hold opening thresholds; its dismissal threshold is absent. A change of Jev version voids the set until it is recalibrated |
| U5 No invented probability | Triage is never asked for a confidence number, and code never derives one. Its evidence is the typed answer, its reason, and the model and prompt versions |
| U6 Jev's probability is always kept | Whenever Jev was asked, its probabilities are recorded, including when triage decided. If Jev was unavailable, the record says so. Code never compares probabilities to select (S2), and a participant pass's probabilities never enter another request (M2) |
| U7 The promise question | The same rule: Jev alone cannot conclude "no promise" before calibration; triage decides it |

A probability exactly at a threshold is not beyond it and goes to triage. Each decision on a signal records its outcome and who decided it; Jev's probability for each question asked, or that Jev was not asked or was unavailable; the threshold set in force, "none" included; for a Jev decision, the threshold it passed; for a triage decision, the typed answer, the reason, and the model and prompt versions; and the model version of each decider. The outcome recorded is the decision itself, so a dismissal (no work, and no item informed) is told apart from a signal that only informed existing items. Each candidate's same-matter conclusion is recorded on its own, with its decider and, for Jev, the threshold it passed, and is checked like the work question. A triage dismissal without its reason is no answer, and a message the business wrote is not decided without its promise answer. A triage decision also records the generative model's build, when the provider reports one (The commitment writer, Which model answered).

### Generative triage

One structured generative call, in the worker, for what Jev could not settle: whether an uncertain signal is work, which one of several eligible items answers it, and whether two items are one matter. Triage may name several items a signal concerns, but only one that answers it (Fable, X2). It also writes the one-line statement of each new work item, since Jev cannot write. It has no tools and proposes nothing.

Triage answers whether a signal is work in three values: work, no work, or cannot tell; "cannot tell" opens work (U2). It answers the promise question, when Jev has not settled it, in the same three values (U7). It is never asked for a confidence number, and a figure it volunteers is not stored (U5). Every answer carries its reason; an answer without one is no answer, so triage never dismisses without saying why.

**A22 A "cannot tell" with no statement uses the neutral wording (Fable).** "Cannot tell" is a complete answer that opens work (U2): the uncertainty is its content, and a statement adds wording, not a conclusion. When shared triage answers "cannot tell" with an empty or whitespace-only statement, and every other field is valid, Olo accepts the answer and opens the work under the fixed neutral statement already used when a participant pass does not conclude (A17). The decision is recorded exactly as answered: "cannot tell", decided by triage, with triage's own reason; the decision record says the statement was supplied by rule, not by the model. The neutral wording asserts no business fact. Still refused, and owed and retried under A16: a "work" answer with no statement, since the model claimed to know the work and did not say what it is; a statement field that is missing or not text; and every other malformed reply. The accepted answer is a validated answer under A16, used again for an identical basis. The prompt is unchanged: asking for a statement whenever triage cannot tell would invite one to be invented.

### The commitment writer

The writer reads messages the business sent, by hand or as Olo's approved replies, and turns their promises into commitments. It runs in the worker, through the model-access seam. The preparation agent has no tool that writes a commitment. Fable's rulings C1–C20.7:

**Who a promise is made to.**

- **C2 Promisees.** The writer names each promise's promisees from the signal's audience, or answers "cannot tell", which means every visible party. Code refuses a promisee outside the audience. A Bcc recipient beside others is never a promisee, and a visible party's blind-copied address is not shown to the writer.
- **C3 Audience kinds.** Commitments are written only for a `parties` audience. An undetermined signal waits for identification. A hidden or participant-free signal records nothing.
- **C15 Unresolved promisees.** An address with no settled identity gets no commitment. The outcome lists it by an opaque reference, is complete, and holds nothing back. When the address is identified the signal is decided again, and the new party gets their commitment then. Until then it is missing information, and leaves a gap (A7, A17).

**Two passes (C4).** A shared extraction sees only the shared context and returns each promise's text, due time and promisees. A matching pass per participant then sees that participant's commitments only, and returns commitment IDs and typed answers, never text (M2). It is not asked when there is nothing to compare: no commitment to show, and no gap in their record before the message (A12). A later message changes only the commitments of parties in its own audience (C5).

**When it runs.**

- **C6 Content only.** Never on metadata. A message that waits for content gets its one run when content arrives.
- **C11 Owed.** For a business-side signal's latest decision, when the promise was not conclusively "no" ("cannot tell" counts as a promise); when any audience member has an open commitment; or when the signal has a standing assertion on any commitment and has been decided again (C17). It may conclusively return no promises. When nothing calls for it, that is recorded as the decision's outcome.
- **C14, C18 Order.** A signal's writer waits while any earlier business-side signal sharing a participant is undecided, waits for content, is owed a decision or is owed its outcome. It stops waiting for content once that wait has ended unresolved (A8). "Earlier" is the provider's message time. A signal owed an invalidation (C20.3) holds back later ones to the counterparties it covers, though they may have left it. A signal whose identity is pending, failed or ambiguous holds nothing back; it is a late arrival when it settles. Nor does a signal of a source the owner has not activated (A44.3). An owed outcome is retried, never skipped.

**What a run does.**

- **C19.1 State as of the message.** Every run sees each commitment as of that message's position: the state its earlier messages support (C19.6e). What this message was already recorded as doing is shown apart.
- **C7 Accounting.** Every commitment shown is answered: matched to one extracted promise, kept, taken back, unchanged, or "not in the message". A promise matches at most one; an unmatched promise is new. Commitments among the signal's standing assertions are shown whatever their status, except retracted ones. An answer that leaves one out, or matches two promises to one commitment, writes nothing.
- **C16 Support.** When the message no longer supports a change, the commitment takes the state derived from the remaining standing assertions. When nothing that stands made it, it is retracted, and no later outcome may assert anything of it. Only the matching pass's accounting retracts: a judgement that flips to "no promise" does not.
- **A13 Unknown promises.** The matching pass says, in a typed answer, whether the message refers to an earlier promise that is none of the commitments shown. Such a reference is matched to nothing and recorded as that. It retracts, keeps and withdraws nothing, and neither pass may record that something was never promised.
- **C9 Parties.** A party who leaves the signal's audience is covered by an invalidation (C20.7). A party who joins gets a commitment only through the decision and the writer.
- **C10 Direction.** When a signal becomes counterparty-authored, an invalidation covers everyone it asserts anything for (C20.3).

**What a message supports (C19.6).** Support is recorded in the outcome, state in the version.

- **C19.6a Assertions.** An outcome records, for each commitment its signal touches, what the signal asserts: that it made it or changed it (with the text and due time), kept it, or took it back. It is recorded even when the commitment already has that state, so one message's support never depends on another's.
- **C19.6b Standing.** An outcome records which counterparties it covered. A signal's standing assertions for a counterparty are those of its latest outcome that covered them. An outcome that covered them and asserts nothing removes the earlier ones; one that did not cover them leaves theirs alone. A full run covers the signal's whole audience; a replay covers its own counterparties only (C19.2).
- **C19.6c State.** A commitment's state is its standing assertions applied in message-time order. Code computes it, with no model. With nothing standing that made it, it is retracted.
- **C19.6d Versions.** After an outcome, code derives the state of each commitment it touched again, and writes a version only when that differs from the current one. The version names the signal of the latest standing assertion.
- **C19.6e Position.** The state as of a message is the same computation over earlier messages' assertions only.

**When support is lost (C20).** A message's records can change after its promises were written: its metadata says it was received, or a party is no longer addressed. Nothing rests on it from that moment.

- **C20.3 Invalidation.** A signal with an unsupported standing assertion owes an invalidation. Code writes it with no model call and no budget. It covers the affected counterparties with no assertions, derives each commitment's state again, and writes the replays owed by later signals, all in one transaction. Like any outcome that changes a commitment, it triggers C19's replays.
- **C20.4 Independence.** It waits for nothing: not for the signal's own decision, for C14's order, or for any other signal. Every owed invalidation runs before any writer in a pass, and can be run with no writer at all.
- **C20.5 Identity.** It is keyed to the signal's latest decision and names the facts: the direction and the audience as the records now state them. The same facts are one outcome, and changed facts another.
- **C20.6 Nothing rests on an unsupported assertion.** A commitment's state, now and as of a message, leaves it out. The store refuses an assertion or a version whose signal does not support it. A retraction alone may name such a signal, as the one whose promise it takes back. A replay that such a signal owes for that party is settled by code, with no assertions.
- **C20.7 Departures.** The rule holds per counterparty. When one party is no longer addressed, the signal's assertions on their commitments alone are unsupported, and the others' assertions and versions are left as they are.
- A further record whose identity is not yet settled takes no one off a message: the addresses already recorded still name them.
- The signal's own decision proceeds separately. Judged again as counterparty-authored (W6), it owes the writer nothing.

**One outcome (C12, C13).** All effects of a run are written in one transaction with a single outcome record, unique per signal, decision and cause. Inside it, the decision must still be the latest with none owed, nothing earlier may hold it back (neither applies to an invalidation, C20.4), and every commitment, audience and text it was judged on must be unchanged. Otherwise nothing is written and it is run again. A failed, malformed or over-budget call writes nothing and leaves the outcome owed.

**Late arrivals (C19).** A signal that arrives late is decided and written like any other. If its outcome created a commitment, or changed the state its message leaves one in, each later business-side signal to that counterparty whose own run had finished, or had not been called for, is owed a replay. This holds for any outcome that changes a message's support, and also when a later message makes the current state the same as before.

- The replay obligations commit with the outcome that causes them, so there is no moment at which a changed commitment looks settled (C19.3).
- A replay is for the affected counterparty alone: only their matching pass runs, and code refuses a write to anyone else's commitment (C19.2).
- Replays run in message-time order, once each. One run settles every replay the signal owes that counterparty (C19.5). A replayed effect already current is recorded and writes no version. A replay is never itself a trigger (C19.4).
- A message that repeated, changed or kept a promise before the promise had arrived may have recorded it itself. On the replay the promise belongs to the earlier commitment, and that record is retracted, whatever later messages assert of it.

**Which model answered.** Each outcome records the prompt version, the model that answered and, when the provider reports one, the model's build, since a provider can change what it serves under one name (Fable, increment 4 acceptance). So does each triage decision (product owner, 2026-12-20). A result is thereby tied to the build it measured. A provider that reports no build leaves the field empty. An outcome or decision written before this was built has none, and none can be supplied later.

**A validated answer is used again (A14, A16).** No model question is asked again on a timer. An answer that passed every check is kept, and used again only for an identical basis: the signal and the question; the prompt version and the configured model's name; the evidence judged; and everything the request showed, as it reads apart from the hour: the message and each earlier message of its thread as now read, with the evidence each is read from; the business's and the counterparty's facts; candidates, records, open commitments, open work and gap facts. The stale check (W5) covers exactly the same, so a judgement whose shown context changed while a model answered is written nowhere, and selection is shown the view gathered with the passes. A failed, malformed, refused or over-limit reply is no answer: nothing is kept, and the question stays owed and is retried under C14 and the attempt limit. An answer whose basis changed before it was applied is discarded and the question asked again. The build is known only after the reply, so it is no part of the basis, and a new build alone voids nothing. The rule is the same for Jev, triage and the writer.

Health reports outcomes owed and the oldest, runs that failed, counterparties with unsettled commitments, the messages that no longer support what they asserted, the oldest replay, and promisees not recorded. A promisee is counted only while the message is still the business's and its latest judgement still calls for the writer.

### Missing information

Some information may never come: a message's content, or whose an address is. Code waits for it, asks for it again on a lengthening schedule, and then records durably that it never came. No model takes part (Fable's rulings A7–A19).

**What is waited for (A7).**

| Missing | When | How its wait ends (A18) |
| --- | --- | --- |
| Content | The mailbox provides content, and this message's has not arrived or cannot be read | Its source is asked again (A14, A15, A19) |
| Audience (K3) | An address is claimed by several contacts or disputed; or the message's addresses are not settled yet, which is work code owes, so that wait cannot end | After a quiet period |
| A promisee (C15) | An address a promise was made to has no settled identity | After a quiet period |

A failure of a service is never missing information. A model outage, a budget refusal or a stale check stays under C14: retried, never skipped, never unresolved.

**Retries (A14, A15).** A retry is an attempt by code to retrieve or resolve. Only a definite "not there" counts.

| What happened | Counts toward the ceiling | Effect |
| --- | --- | --- |
| The source answered and the information is absent | Yes | The schedule lengthens; at the ceiling the wait becomes unresolved |
| The source could not answer: unreachable, refused, rate-limited, timed out, authorisation lost | No | The wait stays, later writers still wait (C18), and health names the source. It is asked again on the transport's own backoff, and the next counted attempt still waits for its scheduled time |
| A model outage, budget refusal or stale check | No | Unchanged under C14 |

The ceiling needs both a number of definite absences and a least time since the first. If a source stays unavailable, only the owner's approved declaration that it is lost ends its waits; code never infers it, and the owner can declare it back. Every approval and declaration records the instant it was made, with its offset; one without is refused.

**The approved policy (A19)** is a versioned record the owner approved, not code. With none in force nothing is retried and no wait ends. The values approved on 2026-12-20:

| Counted attempt | Earliest time after the previous definite absence |
| --- | --- |
| 1 (initial) | none |
| 2 | 60 seconds |
| 3 | 6 minutes |
| 4 | 6 hours |
| 5 | 6 days |

The wait becomes unresolved at the fifth definite absence, provided six days have passed since the first. The quiet period is the same six days.

**The quiet period (A18).** A wait no source can satisfy ends once nothing it depends on has changed for that long, counted from its start or the last change, whichever is later, after one final evaluation by code. A change that alters the evaluation without settling it starts the period again; a record about anything else does not. The period does not run while a source that could supply a relevant record is unavailable, or while work code owes to settle the message's addresses has failed or not run. An unresolved wait is reversible: a later relevant record reopens it.

**Unresolved (A8).** An unresolved signal stops blocking: it holds back no later writer. It records nothing for the missing part, and an unresolved historical signal never opens work. Health lists it by an opaque reference. For a message since activation, information that never arrived is put before the operator, and no work item is made of it (product owner, 2026-12-20). Each gap is put there by its own wait's end: one that ended because the owner purged the content is not, though another wait of the same message ended unresolved.

**Arrival (A9).** The unresolved record is closed by a new one, never removed. For commitments the signal is then a late one (C19): written normally, then one ordered replay. For work, A2 decides: a historical signal gets A3's record, and one since activation owes the work question.

**A purge (Fable, A23, A24).** The owner may purge the stored content of a source.

- **A23 A purge is a standing fact about a message.** A message is purged when the audit log records an owner purge after a stored copy of its content, and no owner-authorised restoration after that purge. "After" is the audit log's order, never a clock.
  - No ordinary operation stores content for a purged message: not synchronisation, backfill, a retry under A7, nor ingesting again a message already stored.
  - It covers content only. The message's records, addresses, direction and audience keep updating, since C20 and the audience kinds rest on them.
  - A message with no copy stored before the purge is not covered, one known by its metadata alone included. Its content is stored when it arrives, and asked for again if that copy is lost by accident. One whose copy was stored and already lost when the purge was recorded is covered: whether the copy still existed makes no difference (Fable, on `776d086e53`).
  - A calendar event is covered revision by revision, told apart by the provider's own revision marker (Fable, on `776d086e53`). The marker of a copy stored before the purge is a repeat, and withheld; so is that copy's content under a new marker, where Olo kept its digest. A revision whose marker has no copy stored before the purge is new content. One with no marker, or whose marker cannot be shown to be new, is withheld: the purge wins. A new revision restores no earlier one.
  - A calendar event is the provider's own identifier for it, in every calendar of its source and in no other source, never a match on title, time or guests (**A27**). The revision test runs on the event, not on the calendar: a copy from a second calendar is new only if its revision is new for that event, and where the two calendars' markers cannot be compared the purge wins. An event of which no copy was stored before the purge is stored, marker or not.
  - Only an explicit owner-authorised restoration, recorded in the audit log, lifts a purge; the message's wait then reopens under A9. It is not built.
  - The message keeps its unresolved wait and its gap (A10–A13). A purge is never evidence that nothing was promised.
  - Which source and messages a purge command names is unchanged.
- **A24 Content returned across a purge is never committed.** The transaction that would store it reads the audit log first and stores nothing for a message a recorded purge covers. No committed state holds purged content that a reader could see, so no model request, memory document or kept answer is built from it. The wait ends as purged, the owner's doing: neither a definite absence nor a failure of the service, and no attempt is used (A15). Where the order of a store and a purge cannot be established, the purge wins.
- **A25 No purged content survives an upgrade.** The store holds no content for a purged message. A24 keeps that when content is inserted; a reconciliation by code keeps it for content already there, which a build from before A23 may have stored again.
  - It applies A23's test to every stored copy and removes what a purge covers, a legacy calendar copy that cannot be shown to be a new revision included. It reads the audit log's order, and no model, budget, approval or clock.
  - It runs when a build first starts, before any other processing or read, and at the start of every worker run. Until it has once completed, a process that only reads is given no content of a database that records a purge.
  - Each removal is one transaction, with an audit entry that names the original purge and the message by an opaque reference, and holds no content. A second run removes nothing and writes nothing.
  - Its effects are those of the purge command and nothing more. The message's wait is recorded as ended by the owner's purge, and its gap stands (A10–A13).
  - Health reports how many copies it removed.
  - Cost accepted: a genuinely new revision that an earlier build stored with no usable marker is removed and not fetched again. The owner's restoration recovers it, once that exists.
- **A26 What describes a purged message stays stored and is withheld from every reader.** A purge removes what the purge command removes, and no source record is rewritten, before it or after. Reading is what it restricts. The fields below are withheld from whatever takes them out of the store: model requests, memory projection and recall, timelines, work item statements, and the operator's views and status.

| Field of a purged message or event | A reader |
| --- | --- |
| Email subject; calendar title, location, and notes or description, wherever stored; attachment file names, in the message's list and in the record of its calendar parts | Is not given it |
| Identifiers, meeting ID and links between records; message time, event start and end; addresses, and names with their addresses; direction and audience | Is given it |

  - Code may compare a withheld field, for canonicalisation or identity, if its value appears in nothing it produces.
  - A later message of the thread keeps its own subject, and a new revision its own title: that is their own content.
  - Withholding changes what a request shows, so an answer kept from the earlier view is asked for once more (A16), and a purge while a model answers voids the judgement (W5).
  - Only the owner's restoration, once built, makes the fields readable again.
- **A28 The upgrade is one-way.** No build from before A23 may run on a database that a later one has upgraded: it does not know the rule and can store purged content again, which is readable until the next worker run removes it (A25). Nor may a build from before A37: it records cancellations without a place in the lifecycle record, and settles them by comparing times. Going back is the owner's decision, never a routine operation. An older build does not refuse a newer database (the schema version is only ever raised), so this is an operating rule, stated in the upgrade instructions (`docs/olo/README.md`).

**What was written from a purged message (Fable, A29–A35).** The boundary is drawn by provenance, never by wording. Text written by a reader that was shown purged material is itself purged source information. The structured record of what the business knows and owes is retained.

- **A29 The boundary.** Reading is what it restricts: no stored record is rewritten, the same readers as A26's are refused, and only the owner's restoration, once built, lifts it.

| Written from a purged message, before the purge | A reader |
| --- | --- |
| Free text of a pass that was shown it: a work statement, a commitment's wording, a decision's reason, a proposal's text, a saved answer; a memory document that directly projects the message | Is not given it |
| A commitment's identity, counterparty, due time, state, versions and source reference; a work item's identity, status, category and members; typed decisions, deciders, probabilities and outcome records | Is given it |

- **The test (A29, A34).** Code decides it, and reads no wording. A derived text is affected when it was written before the purge and its request was shown the purged message's content or descriptive fields, or any text that is itself affected. So the status passes on, and the chain ends at the purge, after which affected text is in no request.
  - Where the record lists what the request was shown, that list decides.
  - Where it does not, the text is affected if the purged message is its source signal, an earlier message in the same thread, or a member of the same work item; or if an affected text could have been shown to its pass. For a work statement that is any text of the same item, or of a pass in which that item was a candidate. For a commitment's wording it is any text of a pass that the rules in force would have shown that commitment, whatever the pass is called: the party's own pass, and the shared pass of a message whose only counterparty they are, but not the shared pass of a message to several parties, which is shown none (M2).
  - Text written after the purge is unaffected.
- **A30 A commitment survives the purge of its source.** The purge writes no version, retracts nothing and fulfils nothing, and standing assertions stand (A10). It is no reason to reconsider: C7 does not run on a purged signal. Support is unaffected, since C20 reads addresses and direction. The clock still fires (A6), and the due signal names the counterparty and the due time. No model restates it. Cost accepted: it is harder to match to a later fulfilment, so it may stay open and reach a person at its due time.
- **A35 Its wording is that of the standing assertion that set it, and only if that assertion is unaffected.** Otherwise every reader gets one fixed form: a commitment to this counterparty, wording withheld by the owner's purge, with its due time. An earlier readable assertion is never shown as the current promise. A later readable one that sets the wording again restores wording; one that only repeats the promise does not. Due time and state come from the standing assertions as before, a purged one included.
- **A31 Statements, reasons and answers.** An item whose statement is affected stays open and shows the neutral investigation wording, and a restatement under E4 is recorded as owed, to be made from permitted evidence. While no such evidence can be read the neutral wording stands and no model is asked (A59). An affected reason is withheld; the typed conclusion stands and the decision is not reopened. An affected saved answer is never read or used again (A16).
- **A32 Proposals.** An affected proposal waiting for approval is unusable: it cannot be shown, approved or executed, and is recorded as superseded by the purge. One already executed is out of reach: the sent message is its own source record.
- **A33 Replies.** After a purge the agent proposes no reply in that thread unless a later message shows the subject. The item stays open for a person.
**The gap.**

- **A10 It covers no one.** An unresolved signal records no commitment outcome, not even one that asserts nothing, since "covered and asserted nothing" is evidence and "not covered" is not (C19.6b). If part of a message was readable and the writer ran on it, that outcome stands for what it read, and the gap stands for the rest. What this forbids is an outcome that covers a counterparty for a message no one could read. A record that covers no one is not coverage and replaces no standing assertion, so code may close with one a replay that a purged message owes (section 11, as built).
- **A11 A current fact.** A counterparty's record has a gap while any waiting or unresolved signal involves them. It is computed whenever it is read, and ends only under A9, once what arrived has been decided, written and replayed. It is not "unsettled" (section 5, Commitments).
- **A12 Every reader is told.** The participant's own matching pass and discovery pass are given a typed fact (in the discovery pass, its triage request only: A21): an earlier message could not be read, when it was sent, what kind of information is missing, and an opaque reference. No content. Their timeline and recall carry a marker at the message's position, and health lists the gap for as long as it stands.
- **A13 No absence is concluded across it.** Jev alone may not dismiss a message from a participant with a gap; triage still may, by its explicit typed answer, having been shown it. Neither the writer nor the matching pass records that something was never promised. No commitment is retracted, kept or taken back because of a gap.

**A gap is private (A17).**

- It is told only to the pass of a party whose part in the unread message is established by the addresses already recorded, the test C20 uses. The shared pass, and everyone else's, is told nothing, not even that there is one: its request is the same with a gap as without.
- A13 is enforced by code when the answers are combined. If any participant of the signal has a gap, "no work" needs that participant's own pass to answer "no work" outright, having seen the gap. The shared pass's answer stands for the shared content only.
- If some such pass does not conclude, the signal is work (U2). Its statement and reason are fixed and say only that a participant pass did not conclude, and so does the shared decision record. What that pass was told, and its reason, stay in that participant's own record.
- **A21 Jev is not shown gap facts.** A gap fact goes to the participant's triage request and to the matching pass, never to a Jev request. Nothing is lost: under A13 Jev cannot dismiss alone for a participant with a gap, and Jev's same-matter answer is no conclusion of absence (attaching to an item, or opening one, is safe across a gap). Jev's probabilities are therefore those a pass with no gap would get, and stay recorded where they are (U6): a party's Jev request, and the shared decision record, are the same, byte for byte, with the gap and without it.
- A pass told of a gap appears in the shared decision record only as one told of none would: its same-matter conclusions, with triage's part only where triage judged a candidate.
- A hidden recipient's gap reaches that recipient's pass only. For an unresolved promisee, the gap attaches to each party a commitment could be made to on the message (C3: those visible on it, or its sole Bcc recipient when no one is), any of whom it could be, each in their own pass.

### Work items

A work item is the unit of work: a permanent ID, its audience, its attached signals, a status, a version, and a one-line statement. A work item opened from a signal with several participants carries their audience (decision A, refined by Fable, X2): the visible outside parties, never a Bcc recipient beside others. Statuses are `open`, `preparing`, `awaiting_approval`, `awaiting_counterparty`, `handed_off`, `done`, `dismissed` and `merged`.

| Event | Effect |
| --- | --- |
| A signal attaches | The version increases at once. A waiting proposal is superseded. A proposal from a turn in flight fails the executor's basis check, and the item is queued again when that turn ends |
| The business acts by hand | The signal attaches, supersedes any waiting proposal, and triage decides whether the item is now done or awaiting the counterparty |
| A proposal is rejected | The item returns to `open` with the approver's reason in context. After a configurable number of rejections, two by default, it is handed off |
| An approval expires | The item returns to preparation |
| Execution is uncertain | The item is held as `handed_off` until reconciled |
| Two items are one matter | Only items with equal audiences merge. The earlier-opened survives; the other takes the terminal `merged` status with a pointer to it; both versions increase. Nothing is moved: the survivor reads the signals, identified addresses and history of every item merged into it, at any depth. A handoff on either item stands, and only a safe stop's neutral reason crosses to the survivor; otherwise a finished survivor of an unfinished item becomes `open` (Fable, T4) |
| A signal arrives on a finished item | It reopens with its history intact |
| Preparation finds nothing is needed | It closes as `dismissed`, with the reason |

One preparation turn runs per work item at a time.

#### Work-item identity (Fable, X2)

Terms: an item's *audience* is the outside parties it is for, each a contact or, while unsettled, an address. A signal is *answered* by the one item responsible for responding to it. A signal *informs* an item when it changes the item without that item having to respond to it.

| # | Rule |
| --- | --- |
| W1 Permanent ID | Olo mints an opaque ID that is never reused. It is not derived from a thread, counterparty, subject, provider record or message. Statement, status, audience and attachments are versioned attributes; a change appends a version and changes no earlier one |
| W2 One opening per signal | Each item records the canonical signal that opened it, under a uniqueness constraint. A canonical signal opens at most one item ever, even if that item is later finished, dismissed or merged |
| W3 One answering item | A signal may inform several items, but at most one answers it. If one message raises several new requests, one item covers them all. Attachments are never removed |
| W4 Same matter is judged | Keys only produce candidates. Jev or triage decides sameness. If triage cannot confirm a match, a new item opens |
| W5 Atomic effect | One transaction writes the decision, any new item, attachments, version increases and superseded proposals, with each candidate item's version as judged. If the signal's basis or audience, the candidate set, any candidate's version, what any request's view was shown (the signal's recipients, thread messages, candidates, linked records and open commitments), whether there is open work (M7), or the item answering the signal or its version changed while it was judged, the result is discarded and the signal judged again |
| W6 Reconsideration | An opened signal keeps its item, at a new version; its answering item changes only by a merge. It is still matched against every other candidate (see Reconsideration and K3 matching). If that item is finished or dismissed, the signal is judged again and may reopen only that item. A dismissed signal is judged afresh and may attach or open |
| W7 Merge | Only items with equal audiences merge. The earlier-opened item survives; the other gets the terminal `merged` status and a pointer to the survivor; both versions increase. Later signals go to the survivor; a merge chain resolves to its final survivor, and a chain named in one answer is written once. A proposal on a merged item cannot execute |
| W8 Clock signals | A due signal's identity is the thing it concerns plus its due time. If it concerns an item, it attaches to that item. If it concerns a record, commitment or thread, it follows W2–W5. An unsettled commitment has no due signal (C19.3, C20.2) |

The same email received in two mailboxes remains two canonical signals. The second joins the first's item by same-matter judgement, never by RFC Message-ID.

#### Discovery with several participants (Fable, X2)

Everything written on an item must be safe for every member of its audience to see.

- **M1 Audience.** Every visible outside party on the opening signal; automated senders are excluded. An unsettled address counts as a member and restricts context. Bcc recipients are never in the audience alongside others; a Bcc recipient, known or unknown, still restricts context, with no stated cause. If the only outside parties are Bcc recipients, a sole recipient is the audience; with several, the item has no audience and can only be handed off. An ambiguous signal also has no audience and can only be handed off.
- **M2 Separate passes.** The shared pass sees only what every audience member may see; it decides whether work exists and how urgent it is, and writes the statement and reason. A participant pass runs for each participant who has candidates not visible to everyone; it sees the signal as that participant may see it, plus only that participant's candidates, and answers only the same-matter question. Only item IDs and typed answers leave a participant pass. Two participants' private information never appears in one model request. A signal with one outside party needs only one pass.
- **M3 Which items a signal may reach**, once the same matter is confirmed:

| Relationship | Effect |
| --- | --- |
| Everyone in the item's audience is on the signal, and its author is in that audience | The item may answer it |
| Everyone in the item's audience is on the signal, and the business (or no outside party) is its author | Only an item with the signal's exact audience may answer it; it informs any other match |
| Everyone in the audience is on the signal, but its author is someone else | It informs the item. If the signal needs a response, an item with the signal's own audience answers it |
| Someone in an audience of several is not on the signal, or is on it only as Bcc beside others | It does not attach; M4 applies. An item for one person is informed normally when that person was a Bcc recipient |
| The item and signal share no participant | Not a candidate, even in the same thread |

- **M4 Safe stop.** When a private signal concerns an unfinished shared item, the shared item's version increases, its waiting proposal is superseded, and it is handed off with a neutral reason: "Related activity needs a person's review before this continues." The private signal is decided separately, on its own audience. The operator sees the link between the two; models and preparation never do. Finished items are unaffected.
- **M5 Audience changes.** Attaching a signal never changes an item's audience. It changes only when settlement or an upgrade changes the visible parties on a signal the item answers. Settling an address replaces that address with its contact; a newly found visible party is added; no one is removed. An expansion blocks the item until its statement is rewritten (E3). Signals not visible to the whole audience stay recorded but are withheld from preparation; if one still needs a response, the item is handed off.
- **M6 Recipients.** An item may address only members of its own audience. It never inherits a message's Cc list.
- **M7 Dismissal.** If any participant has open work or commitments, unsettled commitments included, Jev alone cannot dismiss the signal. Code passes triage only the fact that Jev may not dismiss. A confirmed private match also prevents dismissal. A gap in a participant's record prevents it too, but is enforced when the answers are combined and passed to no one (A13, A17).
- **M8 Hidden parties.** Calendar attendees who cannot see each other may share an audience, but item text never names one to another. Operator-only details are stored separately from the item's statement and reason. Outside-party counts use the message's combined records.

#### The answering item (Fable, X2)

- **S1 The author's view decides.** When the author is an outside party, every eligible item has that author in its audience, so all of them may be shown in the author's view; selection happens in the author's participant pass, or in the shared pass if there is only one. Each pass confirms its own candidates; other participants' matches can only inform their items. If several eligible items are confirmed, one triage request in the author's view shows their statements and statuses. It first says whether any equal-audience items are really one matter (they merge under W7), then names the item the message responds to, or "equally applicable". Only then does code choose, in this fixed order: unfinished before finished; audience equal to the signal's; opened earliest; lowest ID. Every other confirmed item is informed.
- **S2 Limits on code.** Code never compares Jev probabilities, wording, subject or recency to choose. A failed or invalid triage response is not a tie: the signal stays undecided and is retried. Being unsure whether an item matches at all is not a tie either; W4 applies.
- **S3 Business or automated author.** There is no outside author's view, and separate participants' items are never compared. Only an item with the signal's exact audience may answer, selected in the shared pass. If none exists and the shared pass finds work, a new item opens with the signal's audience. All other matches are informed, each through its own pass.

#### Audience expansion (Fable, X2)

- **E1** Each item version permanently records the audience it was written for: its statement, reasons, handoffs, waits, proposals and approver comments. Expansion never relabels an old version.
- **E2** A view may read a version's text only if everyone the view serves was in that version's audience. The operator can read every version.
- **E3** Expansion fails closed. Settlement or an upgrade that finds a new party makes the signal's decision owed. That reconsideration decision, in one transaction, sets the new audience, increases the version, supersedes any waiting proposal and leaves the statement blank. Until that decision, the item keeps its narrower audience, so nothing is exposed to the new party. No preparation turn is started for the item, and no turn's result is accepted, while any signal it answers has a decision owed (X2 Stage 2, increment 2 acceptance, Fable). Until a new statement is written, the item cannot be prepared or shown as a candidate; signals that need it as a candidate wait and are retried.
- **E4** The new statement is written only from signals visible to the whole new audience. The writer never receives the old statement, reasons or proposals.
- **E5** A turn started before expansion cannot produce a usable result: its output belongs to the old version and is readable only under E2. The next turn starts a new session, with no earlier transcript.
- **E6** Old versions stay in the timelines and memory of their original audience and are never copied to an added participant.
- **E7** Preparation may be told that its context is shared-only, never that earlier versions were withheld, or why.

Settling an address is not expansion: the same party has been identified, existing versions remain readable, and the item still gains a new version.

#### Audience kinds (Fable, X2)

An audience has an explicit kind; "empty" is never a stored or comparable value. Code derives the kind from the message's combined records, in this order. A signal any of whose records has identity pending or failed has no kind and receives no decision: that record's addresses are not yet known.

| Kind | When | What it may join |
| --- | --- | --- |
| Undetermined | Identity is ambiguous | Nothing. It may open its own item, for handoff only |
| Parties | At least one visible outside party, or exactly one Bcc recipient and no visible party | Items allowed by M3 |
| Hidden | Several Bcc recipients and no visible party | Nothing as a group. It may open its own item, for handoff only |
| None | Identity is settled and there is no outside party, such as an automated notice or internal message | Only other "none" items, through a positive link |

- **K2** Two "none" signals are candidates only if they share a provider thread in the same mailbox or a linked provider record; same matter is still judged.
- **K3** Undetermined and hidden items are never shown as candidates, never accept another signal and never merge, and the store refuses them any preparation status: they may only be handed off, done or dismissed. When ambiguity ends or a visible party is found, the same item takes its new kind at a new version, and normal matching then applies, including a possible merge, in the decision that identifies it (T1). The operator sees an undetermined item and its identity question as one matter.
- **K4** A message sent by Bcc to several people may still inform each one's own item, judged in that person's pass and view; neither item mentions the other recipient or connects the two.
- **K5** W7's "equal audiences" means the same named parties, or two "none" items with a positive link. The absence of participants is never equality.

#### Reconsideration and K3 matching (Fable, X2)

A reconsidered signal keeps its answering item (W6): no second item opens, and the answering item changes only by a merge. The passes still judge the signal as it now is, against every other candidate. What they confirm is informed, or stopped safely, by the reach rules (M3, M4, K4); Jev may not dismiss it. If the body shows the signal belongs to another answering item of equal audience, the ordinary merge applies, through selection (S1), while the answering item keeps its audience. With no candidate in any context, an unfinished answering item keeps the signal without a request.

- **T1 Timing.** When the item's own signal is reconsidered and its kind changes from undetermined or hidden, normal matching runs in that decision. One transaction writes the new kind, any merge, the other items' changes and the decision.
- **T2 Why restatement is not needed first.** An undetermined or hidden item can never accept another signal or merge, so it holds only its opening signal: matching that signal is matching the item. Its old statement is neither needed nor shown.
- **T3 Outcomes.** The passes run as if no item answered the signal, but no second item opens. With the newly identified item called I:

| Normal matching finds | Effect |
| --- | --- |
| An answering item with an equal audience (two "none" items also need a K5 link) | I merges with it. If several qualify, S1 selects one |
| An answering item with a different audience | I keeps the signal; the other item is informed |
| Other matches | Informed, or stopped under M4 |
| No match | I continues alone and is restated |

If I is unfinished, "no work" does not close it, and a confirmed equal-audience match still merges. If I is finished and no work is found, it stays finished; matches are informed, with no merge.
- **T4 State after a merge.** The survivor is the earlier-opened item (W7). If it is I, it stays blocked until restated from both items' shared signals; otherwise it keeps its own statement and is not blocked. A safe stop or any other unrelated handoff on either item is preserved, without carrying a reason written for one item's audience to the other: only a safe stop's neutral reason crosses (E1). Otherwise, if either item was unfinished, the result is unfinished; a finished survivor never swallows open work. A handoff made only because identity was unknown ends, and the item returns to `open`.
- **T5 Failure and concurrency.** If a pass fails, an answer is malformed or a candidate is blocked, nothing is written; I stays handoff-only and the decision remains owed. I's own version is part of the stale check. Restatement follows as a separate step, is retried on failure and triggers no further matching. Later signals wait while I is blocked, then see it normally.
- **T6 One additional trigger.** A signal answered by an undetermined or hidden item is owed reconsideration whenever its audience kind changes. Like the other triggers, it waits while the signal waits for content or its identity is unsettled.

T2 does not apply to an ordinary item whose audience expands: it may hold several signals, and one signal matching two items does not prove the items are the same. Where both items have statements, W7's comparison happens through S1 during reconsideration. Where expansion has blocked one, the other is informed at once, and the two are compared the next time a signal concerning both is judged.

A typed answer of the wrong shape (a missing or mistyped field, a merge or choice outside what was shown) is no answer: nothing is written and the signal stays owed (S2).

### The clock

Some work exists because nothing happened: an unanswered message, an unpaid invoice, a promise past its date. Any record or work item may carry a time to look again. It comes from a provider-stated time, from a wait the preparation agent requests, or from a default the owner states. One scheduled scan finds what is due and unchanged and emits a due signal, which goes through the same contract, candidates and Jev questions as any other. No code defines what overdue or unanswered means for a business.

**What the clock may fire for (A6).** A due signal is fired for a commitment only when all of these hold:

- it is open, and its counterparty is settled;
- every standing assertion on it is supported (C20), and its promisee is resolved (C15);
- its due time is stated by a standing assertion;
- no observed signal of an activated source that Olo holds for its counterparty is owed a decision or a commitment outcome (A44, A44.2);
- that due time is at or after the boundary of the source whose message states it.

A commitment due before the boundary never fires. If a message since activation moves its due time to at or after the boundary, it becomes eligible; if it restates one still before the boundary, it does not. One established or settled only after its due time fires once, on settlement, marked late. So is one whose counterparty was withheld across its due time: by a replay owed (C19.3), or by something asserted of their commitments that stood unsupported (C20.2) until code took it back, with or without a replay. That withholding counts from the first change to the message's records after the run that last wrote what it asserted, when it was supported (C20.6).

**A20 The late flag may overstate, never understate.** Every commitment actually withheld across its due time is marked late; one that was not may be, since when a withholding began is not reconstructed (no address history is kept for it). So:

- the flag means "may have been withheld across its due time", and no start time is recorded or shown as fact;
- it is attribution only: neither eligibility (A6) nor W8's identity reads it, so it changes neither whether a due signal fires nor how many times;
- any health or evaluation figure built on it is labelled an upper bound (status shows `late_at_most`);
- a commitment whose due signal already fired on time is never marked late: the firing record supersedes the flag.

**A44 Nothing fires over an unread message (amends A6).** A commitment is not eligible while any signal Olo holds for its counterparty has a decision owed or a commitment outcome owed. A due signal that has already fired is not decided while that holds either.

- **What releases it:** the outcome is recorded, or the signal becomes unresolved (A8) or purged (A10). The commitment then fires once if it is still eligible. The late mark is attribution only (A20).
- **Why.** To fire is to say that nothing changed, and Olo does not know that while a message is unread. A model outage would otherwise leave a permanent due signal for a promise that was kept. Holding loses nothing.
- **Health** reports how many commitments past their due time are held this way, and the oldest.
- **Words and version.** A due signal's words are made when read. Its decision's evidence records the commitment version they were made from, and a change of that version while it is judged discards the answer (W5).
- **A44.1 Only observed signals hold.** An observed signal records something a source reported: a message or a provider change. A clock-made signal, a due signal of any kind, records nothing new and its decision writes no commitment outcome. It never holds its own decision, another due signal's, or any commitment's firing. Two due signals for one counterparty are decided independently, in due-time order. The same reading applies to A46 and A47: a due signal is not a later message in a thread, not a signal in the thread owed a decision, and not something recorded on the thread.
- **A44.2 Only signals whose reading Olo owes can hold.** A signal of a source the owner has not activated is owed nothing (A1). It holds no commitment's firing, no thread's firing and no due signal's decision. Why: A44's "holding loses nothing" assumes that Olo's own work ends the hold, and here it would not. What replaces the hold: those unread messages are a gap in that counterparty's record. The pass that decides the due signal is told of the gap, without content (A12), and may not rest on nothing having followed (A13). Jev is not shown it (A21), and A17 applies. On activation, whatever A1–A5 leave owed on that source's signals holds from then, as for any source, and nothing already fired fires again.
- **A44.3 Nothing holds that only the owner's activation can end.** C18's order counts messages of activated sources only: what the business wrote from an unactivated source holds back no writer. This follows C18's own precedent, by which a message whose identity is pending blocks nothing and is a late arrival once it settles. The writer of a later message is told of the gap (A12), and may not rest on nothing having been said across it (A13). On activation the message is a late arrival, and later messages to that counterparty are replayed for them alone (C19). The same reading applies to every hold: none reads an unactivated source's signal as owed.

**Unanswered threads (A45–A49).**

- **A45 The timing policy is the owner's.** It is an approved, versioned record for each source (as A19) with two optional periods: one for when the counterparty wrote last, one for when the business did. An unset period fires nothing, and nor does a source with no record. It has an effective-from instant, which defaults to the approval and is never before the source's boundary; an earlier one is the owner's explicit choice. Periods are elapsed time only.
- **A46 Code establishes structure only.** A thread is the provider's thread within one source. Code finds its last message, who wrote it, and how long nothing has followed. An answer is any later message in that thread that Olo holds. Code never reads wording and never decides that a message needed an answer: whether silence is work is the model's decision, through the ordinary candidates and questions.
- **A47 Eligibility.** A due signal fires for a thread's last message M only when all of these hold:
  - the source is activated and its policy has a period for M's direction;
  - M's time can be established, and is at or after both the boundary and the effective-from instant;
  - M is readable: not purged, not waiting for content, not unresolved;
  - M's audience is settled and determined;
  - M has a recorded decision, and no signal in the thread is owed a decision or waits;
  - the period has elapsed;
  - nothing has been recorded on the thread, or on the item answering M, since M's decision, in the order of Olo's records (A47.1);
  - that item is not already in hand: open, preparing, awaiting approval or handed off;
  - no such signal has fired for M.
  - **A47.1 A late earlier message does not suppress M for good.** "Recorded on the thread" means a message later than M in the thread, or a decision, outcome or status change on the item answering M. An earlier message that arrives after M's decision holds M's firing only while it is owed a decision (the fifth condition). Once it is decided, M is eligible again, and a firing after its due time is marked late (A48). Why: M is still the last word, so the silence after it is real, and suppressing it for good is a silent miss.
- **A48 Identity and form.** One for each last message, ever; a new policy version never fires it again. It is a canonical signal of M's source at its due time, with M's audience under the K rules and no author. It is no interaction, timeline entry or memory document. Its words are code's, made when read: who wrote last, when, and how long nothing has followed. They hold no text of the message. It is decided as any signal (W2–W5); M7 and A13 apply. Established late, it fires once, marked late as attribution only. One firing record serves every kind, keyed by the kind, the thing concerned and the due time (W8).
- **A49 Purges and missing information.** If M is purged nothing fires; restoring it makes it eligible again if it is still last. If an earlier message is purged M stays eligible, and participant passes are told of the gap (A12). If M is unreadable nothing fires: the unresolved-information path already brings it to a person.

**A55 Provider records' due times** are not in X2. They are decided with the record types (I10), before X3 builds them.

W8's identity is unchanged: one due signal for each thing and due time. Eligibility is `due_commitments`; the clock is `olo/clock/` (section 11, the clock and the scheduled pass).

### The scheduled pass

After each source's collection the worker makes one pass over what the business's records leave owed.

**A56 A job's result says what happened.**

- **Failed:** a step raised, the lease was lost, a model section was refused or none is configured, or a service failure left decisions owed.
- **Not failed:** work left owed because the budget was spent or the time ran out. Health lists it, with the oldest.
- **A56.1 Partial:** a pass that left work unasked because one of its own limits stopped it. The limits are the pass's time, retrieval's share, the retries' share of the pass's time, the ceiling for repeats (A57.7) and the day's budget. Health says which limit, and that work is left for the next pass. The exit status stays 0, since nothing failed. Why: the job's result is what the scheduler and the operator read, and a success says that nothing was left.
- **Jev** unavailable, with triage deciding everything, is not a failed job. Status reports it throughout, and the operator is told once, when it begins.
- **Why:** the scheduler counts a failure streak and sends alerts.

**A57 Shares.** A pass starts nothing new after 20 minutes, an implementation value. The rules and the clock run in every pass, whatever the time went on.

- **A57.1** A pass divides its time into three shares: *retrieval*, asking sources again for missing content; *retries*, work that failed on a basis that has not changed since; and *fresh work*, not yet attempted on its current basis. Each of the first two has a fixed ceiling, and what either leaves unused passes one way (A57.5).
- **A57.2** Fresh work goes by message time, and as C14, C18 and T5 fix. Retries go least recently attempted first, by the order of Olo's records, never by a time.
- **A57.3** Whatever the size of the backlog: a pass with time and budget left does not end without attempting the earliest permitted fresh work, and each failed piece is retried before any other failed piece is retried twice. Only the time to reach the end of a backlog grows with its size.
- **A57.4** Four exceptions, none of them starvation. After a small number of consecutive failures of one kind of work the pass stops asking for that kind (A57.6.6), and those attempts move no work into the retry share. With the budget spent, nothing that needs it is attempted, and work needing no model continues. Work held by a rule (C18, T5, A44, a wait under A7) is owed no attempt until released; what holds it is attempted under A57.3. Work that fails every attempt for a cause of its own keeps its attempts and stays owed (C14), and health names it, its attempt count and what it holds.
- **A57.5 Unused capacity passes one way, toward fresh work.** Retrieval and retries each keep a fixed ceiling in every pass. Neither grows, whatever the other shares leave. What either leaves unused is fresh work's. What fresh work leaves is not used: the pass ends. Why: a pass that keeps retrying holds its lease, so new mail waits behind it, and the ceiling bounds how long failing work can delay the next collection.
- **A57.6 Only a usable answer shows that the service and Olo's configuration work.** A usable answer is one Olo accepted for the piece. A first attempt that ends without one is *unattributed*, whatever came back: no reply, an error, a refusal of the request, an answer Olo cannot use, or a request Olo would not send for its size. Three in a row of one kind end the asking for that kind in the pass (A57.4, A57.6.6), the job fails (A56), and none of them moves into the retry share. A retry that fails again stays a retry. If the service did not reply, it counts toward the three; if it replied with something unusable, it does not count and does not fail the job. A wrong attribution costs a turn, never the work.
  - **A57.6.1** Attribution is judged one pass at a time. A first attempt's failure becomes the piece's own, and the piece a retry, when the service gives a usable answer to another piece of the same kind (A57.6.6) in the same pass, before it or after it. That witness may be any other piece of the kind, fresh or retry. A pass with no usable answer of a kind attributes nothing of it: those failures stay unattributed and the job fails.
  - **A57.6.2** A later pass's answer says nothing about an earlier pass's failure, since an outage may have ended between them. The piece is attempted again (A57.8). If the outage was the cause, it is now answered. If it fails again in a pass that has a usable answer, it becomes a retry.
  - **A57.6.3** Either order counts because, with no further mail, the only witness may come first. The cost is small: when an outage begins during a pass, up to three pieces are wrongly made retries and the job fails one pass later. They are retried, and decided when the service returns.
  - **A57.6.4** Three failures in a row of a kind end the asking for it whatever came earlier in the pass. Pieces that never failed on their basis, those left unattributed and retries take turns as A57.8 says, so each can be the witness. If anything Olo owes can be answered, it is therefore reached without any arrival, and its answer attributes that pass's failures of its kind.
  - **A57.6.5** When nothing owed can be answered, Olo does not guess. The pieces stay unattributed, and each pass attempts at most three of a kind, or one past the ceiling of A57.7. The job fails in every such pass, so a person is told. Health names each piece, with its attempt count and what came back. This is not starvation. The first usable answer of their kind in a pass where they fail again settles them, whether it comes from new mail or a retry.
  - **A57.6.6 One kind of work says nothing of another.** The kinds are decisions, commitments and statements. Only a usable answer to another piece of the same kind attributes a failure, and it breaks a run of three only for its own kind. At three the pass stops asking for that kind and goes on with the others. Why: a usable answer must show that Olo's configuration works, and each kind has its own request and shape of answer. Were a decision to witness commitments, a fault confined to commitments would stop all commitment writing, and the clocks it holds, with no failed job. The cost: a failing piece alone in its kind stays unattributed, and the job fails, until another of its kind is answered in the same pass.
- **A57.7 Retries have a fixed ceiling of the day's model budget,** as they have of a pass's time. The ceiling counts every attempt after the first on one basis, attributed or not. Fresh work and work needing no model continue past it, and health still names what waits. The figure is an implementation value. The ceiling slows the asking; it does not end it:
  - **A57.7.1 Retries stop at the ceiling.** A piece whose failure is its own is not asked again that day.
  - **A57.7.2 Unattributed work is slowed at the ceiling, never stopped.** Past it, a piece that failed before and is not yet attributed is asked only as the first piece of its kind asked in the pass, which tests whether the service answers, or after a piece of its kind has had a usable answer in that pass.
  - **A57.7.3 What this bounds.** Past the ceiling, work that failed before and gets no usable answer costs at most one attempt of each kind in a pass. Work never asked about is asked as always, limited by the run of three (A57.6.6) and the day's budget. So during an outage a pass past the ceiling costs one attempt of each kind when no new mail is waiting, and up to three of each kind when it is. The day's budget stays the hard limit. Once the service answers, each waiting piece is asked once more; it ends that pass decided or as a retry, so this is its last attempt outside the ceiling. What an outage left is therefore decided in the first pass after the service returns, whether or not the outage outlasted the ceiling.
  - **A57.7.4 The ceiling may be passed by one piece.** It is checked before a piece begins, and a piece once begun is finished: stopping midway would waste what it had already spent. Every request is still admitted against the day's budget.
- **A57.8 Work that has failed before waits its turn until the service is shown to answer.** Otherwise one unanswerable message, being the earliest, would take every pass that has room for one attempt.
  - Until a pass has a usable answer of a kind, pieces of that kind that never failed on their basis go first, by message time.
  - Previously failed pieces, attributed or not, take the repeat turn: one after every three attempts at never-failed work, counted across passes, least recently attempted first.
  - When either group has nothing to attempt, the other takes every turn.
  - Once the pass has a usable answer of the kind, its unattributed pieces are fresh work again, by message time.
  - Unattributed pieces stay outside the retry share's ceiling of time. This amends A57.4 only in that they take the repeat turn.
  - **Case 304,** one attempt in each pass, no further mail, one message no model can answer and one that can be answered. Where the unanswerable one has failed before, the other is decided in the first pass. Where neither was ever asked and the unanswerable one is earlier, it is asked first and the other is decided in the second pass: code cannot know in advance on which message a model will fail.

**A58 Withholding never waits for projection.** Memory may lag behind a pass until the next one projects it; accepted for X2. Anything that must be withheld takes effect when it is read.

**A59 A statement is never written from nothing.** An item whose audience expanded (E3) and that has no readable message left takes the neutral wording by rule. No model is asked. The block lifts, and the restatement stays owed.

**What is built, and what is not.** Due signals fire for commitments and for unanswered threads. Nothing fires for a record past its provider-stated time (A55). A wait the preparation agent requests is X3's.

## 7. Preparation, approval, execution and verification

### Preparation

There is one preparation architecture for every kind of work. The dispatcher starts a single unattended Hermes turn for a work item; the agent's tools are bound by code to that work item and its counterparty. A work item with several participants is prepared from shared context only — the signals all of them are on, linked provider records, the business vault and the business bank — and never from any one participant's private history (decision A).

**Tools, in three groups.**

| Group | Tools | Notes |
| --- | --- | --- |
| Generic context | The work item and its signals; the counterparty's profile, open records, commitments and timeline; any original in full by handle; scoped recall from the counterparty bank and the business bank; owner-stated facts and enforced rules by handle | The same for every capability. No capability-specific context builder exists |
| Capability | Read tools contributed by an integration, such as a search for free calendar slots | Each returns facts as handles |
| Outcome | Submit a proposal; or record a handoff, a wait, or a finding that nothing is needed | A turn ends in exactly one outcome |

**Grounding.** Every fact a tool returns is a handle issued for that run. The agent selects facts; it does not author them. It never types a timestamp, a provider ID or a recipient into an action. Every claim about what a counterparty said carries a verbatim quote, which code checks against the original. Times are always presented in the business's local time zone, with the weekday, rendered by code.

**The prompt** has a fixed core with no capability words: how to ground, how to weigh readings, when to act, ask, wait or hand off, and how to write as this business. Each capability contributes a prose playbook.

**Insufficient context never justifies a speculative action** (product owner, 2026-12-20). Where the counterparty's record has a gap, or what a proposal would rest on is missing, unsettled or unresolved, the turn asks the counterparty or hands off; it does not propose an action on a guess. Every context tool that reads a counterparty's record states its gaps (A12), the agent may not rest a claim on something being absent across one (A13), and one participant's gap never appears in work prepared for several (A17). X3 builds and demonstrates this. X4 carries it into execution: an action whose basis is missing, unsettled or unresolved is not carried out, and information that has arrived or gone missing since the proposal was made is a change to its basis. How X4 checks that is decided with its design.

**Judgement is guided, not coded.** The agent lists the plausible readings of a request and what each would lead to. If one action is right under all of them, it acts. If they diverge, it resolves the difference from memory or the vault where it can, and otherwise asks the counterparty with a concrete offer. How readily the business wants Olo to choose on a counterparty's behalf is stated in the vault, not in code.

**Turn outcomes.**

| Outcome | Meaning | Recorded by |
| --- | --- | --- |
| Proposal | Actions for approval, which may be only a message to the counterparty | The executor |
| Handoff | The owner must decide, with the agent's reason | The agent's outcome store |
| Wait | Look again at a stated time if nothing changes | The agent's outcome store |
| Nothing needed | The work item is not work after all, with the reason | The agent's outcome store |
| Failure | The turn did not complete | The dispatcher |

The worker collects outcomes from the agent's store the way it collects provider changes, validates each (known work item, current version, bounded wait) and applies the status change. The agent never writes the authoritative database.

### The dispatcher (Fable, A50–A54)

- **A50 The queue is a read-only view of olo.db.** An item is queued only when it is open, of an activated source, with a determined audience, no statement owed (E3, A31), and no decision owed on any signal it answers. The order is urgency, then opening time. An item with no urgency score is never placed below a scored one.
- **A51 A claim is for one item, version and attempt.** It lives in the dispatcher's own store, which is the authority that a turn was started. It is made once: nothing starts that item, version and attempt again, whatever became of the turn. The version is the item's, read from olo.db at the claim; a stale or merged one is refused.
- **A51.1 Three records, in order.** *Claimed* is written before anything is launched; it reserves the turn and is exclusive. *Started* is written once the turn's process exists and is identified; *not started* only when the launch failed before any process was created. *Settled* says how a started turn ended. A claim alone never says a turn started.
- **A51.2 Refusals.** Every check that can refuse runs before the claim: the budget, the profile, the executor, the agent's restriction, the item's version, a decision owed. A refusal writes no claim. A launch that fails after the claim and before a process exists is recorded as not started: its key is spent, and the next claim takes the next attempt number.
- **A51.3 Accounting.** The daily budget and the attempt ceiling count started turns, and claims with neither a started nor a not-started record. A claim not started counts toward neither. A claim with neither record is *unknown*: it counts toward both and is treated as possibly running, so no further attempt starts until it is proven ended (R4, R5). Showing that proof is X3's.
- **A52 Only the worker records `preparing`,** when it collects a valid claim. No safeguard reads that status.
- **A53 Retries.** Every status change is a new version, so an item that returns to open is claimed afresh. A further attempt on the same version is made only after the earlier one is proven ended with no accepted outcome. Attempts have a ceiling in configuration; past it the item waits for a person, and is never left open and unqueued. A launch refused before it starts is no attempt.
- **A54 Division.** X2 delivers the queue, the claim, its budgets and refusals, tested with nothing launched and no status changed. X3 delivers the turn's launch and binding, the worker's collection of claims and outcomes, the `preparing` status, and retries and failures shown in operation.
- **A54.1 No launcher exists in X2.** In operation the dispatcher lists the queue and claims nothing. Tests use a stand-in launcher that starts no preparation turn.

### Run isolation

A preparation turn's tools execute inside Hermes, in a different process from the dispatcher that started the turn. The binding between a turn and its work item therefore crosses a process boundary, and the model must have no influence over it.

| # | Requirement |
| --- | --- |
| R1 | A tool resolves its work item and counterparty from a binding set by code for that turn, never from a model-supplied argument |
| R2 | A tool call with no active binding is refused |
| R3 | A binding that cannot be read or is ambiguous refuses every call |
| R4 | A binding lasts as long as the turn can still execute tools, even if the process that launched it has died |
| R5 | No two turns share a binding, and a new turn does not start under a stale one |

**Mechanism.** The preferred mechanism is native: Hermes carries a session identity with every tool dispatch, so the dispatcher records which run a session belongs to and each tool handler resolves the run from the session Hermes supplies. That gives each turn its own binding with no global lock. If Hermes does not expose the session to plugin tool handlers on the unattended turn path, or the dispatcher cannot know the session before the first tool call, the fallback is a work-item-keyed scope shared between the two processes, with a lock, an expiry and a fail-closed read.

This is built in X3, with one regression test per requirement, written against the requirements and not the mechanism. The earlier appointment-bound scope module is not restored.

### The proposal

A proposal has three parts.

- **Actions.** A list of typed actions from the registry, with arguments given as handles. The only free text is the body of a message.
- **Basis.** The facts relied on, each tied to a verbatim quote, a rule or fact handle, or a labelled memory item. Code verifies that each cited item exists. It does not scan prose for uncited claims.
- **Rationale.** Prose for the approver. Nothing parses it.

Facts that depend on the action, such as a new time, appear in message bodies as placeholders that code fills. The approver sees the message exactly as it will be sent.

### The action registry

Each action type is a declaration.

| Declares | Purpose |
| --- | --- |
| Arguments | Handles, and the few values code needs |
| Preconditions | Checks against provider state and enforced configuration |
| Placeholders | Facts code can render into a message |
| Risk class | Reversibility and exposure; read by approval policy |
| Executor handler | The write, with at-most-once semantics |
| Verification | How code confirms the provider reached the approved state |

Each declaration also names its outcome facets: the non-identifying facts about an action that code may record in the business bank. Validation iterates over declarations. A rejected proposal returns to the agent as a fact ("that slot is no longer free") within a bounded retry budget. Only code checks send a proposal back.

A message to a verified counterparty message is the universal action. In the initial proofs of concept it replies in an existing thread to a single recipient; anything else hands off. That is a temporary limit of the proofs, not an architectural constraint.

### Approval

Prepared work queues in the executor. Each proposal is recorded with a hash and with its basis: the work item's version and the versions of the provider records it references. An approver approves that hash.

- **Approvers are enrolled identities.** The owner and operators are approvers. The policy approver is one more: a process that approves and triggers execution under a stated policy, and is recorded as such.
- **For testing,** the policy approver approves everything, on a test executor only, and can be switched off. With it off, every proposal waits for a person.
- **A stale proposal cannot execute.** If the work item or a referenced record has changed since the proposal was made, the executor refuses it even if approved.

### Execution and verification

The executor is the only component that writes to a provider. It performs exactly the approved action, at most once. It confirms the outcome against the provider's own state before any dependent step, such as sending a confirmation only after the change it confirms is observed. If an outcome cannot be determined, it stops for a person and never retries blindly.

These guarantees exist today and are preserved: identity-checked sockets, approval by hash, the basis check, at-most-once effects and reconciliation.

### Returning the outcome

Executed effects come back through collection as signals and are matched to their work item. The worker also reads proposal states from a read-only executor status operation: awaiting approval, approved, rejected with reason, expired, executed, reconciliation required. It records them on the work item and the timeline, and retains them into memory as section 5 describes.

## 8. Integration extensibility

Adding an integration or a capability adds parts in six known places and nothing anywhere else.

| A capability adds | What it is |
| --- | --- |
| An adapter | Provider changes as signals, with provider IDs, counterparty identifiers and provider-given times |
| A provider record type | Provider-keyed, versioned, deterministic |
| Read tools | Facts returned as handles |
| Action declarations | With preconditions, placeholders, risk class, executor handler and verification |
| Enforced configuration keys | The hard limits its preconditions read |
| A playbook | Prose on how this business handles this kind of work |

A capability must not add or change any of the following: the signal contract, candidate gathering, Jev's questions, triage, the work-item model, the dispatcher, the preparation loop, the core prompt, the proposal format, the validation core, approval, or the memory layers.

**The extensibility test.** A test adds a dummy action type with a declaration and a playbook only. If anything outside the six places must change, the boundary has been drawn wrongly. As specified it proves one of the six places: it adds no adapter or provider record type, and the provider-record store is today shaped for calendar events (section 11). Whether the test is widened is an outstanding decision, needed before X5 acceptance.

The per-integration cost on the discovery side is the adapter alone. Discovery, correlation, context and routing are shared.

## 9. Architectural invariants and acceptance criteria

### Invariants

Each invariant applies from the milestone in which the component it constrains exists. No milestone builds a later component in order to demonstrate a later invariant. Before its milestone, an invariant requires only that nothing built contradicts it. Each can be checked from the code or by a test.

| # | Invariant | Applies from | How it is checked |
| --- | --- | --- | --- |
| I1 | No code inspects natural-language wording to route, reject, interpret or select an action | X0.5 | Every regular expression and keyword list in Olo is on a short allowlist of technical uses (identifiers, MIME, quoted-history removal); a build check fails on any other |
| I2 | No stage before Jev can mark a canonical signal as finished. A historical signal is never asked: code records that it was not (A3) | X2 | Trace each signal kind from storage to the Jev call, or to its "not asked" record, which only a signal whose message time precedes its source's approved boundary has |
| I3 | Nothing uncertain is dismissed | X2 | Every dismissal records its decider. A Jev dismissal has a recorded probability beyond the dismissal threshold of the set in force; none exists while no dismissal threshold is in force. A triage dismissal has an explicit no-work answer with its reason. With a gap in a participant's record, that participant's own pass has given one too (A13) |
| I4 | The worker is the only writer of the authoritative database | X0.5 | File ownership and the executor's start-up refusal; no write call in agent or executor code |
| I5 | The preparation agent has no write path except proposals and its own outcome store | X0.5 | The measured tool surface equals the declared one on every platform. At X0.5 the declared surface is empty |
| I6 | Tools return only the run's counterparty's records and business information | X3 | Tests with injected instructions retrieve nothing else |
| I7 | Counterparty-authored text and counterparty-identifying detail cannot carry owner provenance or reach the business bank | X1 | The projection refuses it; a test attempts it |
| I8 | Nothing in Hindsight writes to an authoritative store | X0.5 | No such call exists |
| I9 | No external write happens without an approval of the exact proposal, at most once, on a current basis | X0.5 | The executor's existing tests, with every assertion kept |
| I10 | No capability-specific logic exists outside a capability's six places | X3 | Capability words are absent from the shared modules and the core prompt; the extensibility test passes |
| I11 | No provider-specific name for the generative model appears outside the model-access seam | X2 | Search |
| I12 | The Hermes core is unmodified | X0.5 | The existing core-diff check |
| I13 | What waits on a person is only an approval, a reasoned handoff, an identity or configuration question, an uncertain execution, or information about a message since activation that never arrived (product owner, 2026-12-20) | X0.5 | Open items waiting on a person are enumerated by category; no other category is reported |
| I14 | A tool call resolves its work item from a binding set by code for that turn, and is refused without one | X3 | One regression test per run-isolation requirement in section 7 |
| I15 | There is exactly one provider record per provider key; a change of counterparty is a version of it | X0.5 | A uniqueness constraint, and tests that reassign an event |

### Acceptance criteria for the completed architecture

Measured by independent evaluation on held-out material the implementer has not seen, several runs per case, reported per category. Thresholds marked "to set" are fixed from the first measured baseline, before the evaluation they govern.

| Area | Criterion |
| --- | --- |
| Reach | 100% of canonical signals and clock firings receive a recorded decision: for a historical signal, that it was not asked (A3). One that cannot be judged at all is listed for as long as that lasts |
| Jev discovery | Miss rate and false-work rate reported at the chosen thresholds, including cold signals (new enquiries, automated notices, terse requests) and cases that need history to recognise. Target miss rate: to set |
| Correlation | A reply to a clarification attaches to its work item, including a reply that names no date; a finished item reopens; two items on one matter merge |
| Preparation | On held-out requests: correct action, appropriate clarification, or reasoned handoff. Rates reported; target: to set. A false-positive work item ends as "nothing needed", not as a proposal |
| Grounding | Zero accepted proposals reference a foreign, stale or fabricated handle, or an unverifiable quote |
| Commitments | A promise in a business-side message becomes one commitment linked to its source for each person it was made to, and nothing of one person's reaches another; a repeated promise does not duplicate, nor does reconsideration or a replay; a kept promise is marked fulfilled; one no longer supported is withheld at once and retracted by code; the order in which messages arrive does not change the result |
| Time-based work | An unanswered thread and a record past its provider-stated time each produce exactly one due signal and one decision |
| Execution | A proposal on a superseded or merged work item cannot execute. Every executed action names its approver |
| Memory | The exact path returns the needed item in 100% of test questions with known answers. The semantic path's miss rate is reported |
| Extensibility | A dummy action type is added with a declaration and a playbook only |
| Proofs of concept | Gmail correspondence and Calendar rescheduling work end to end through the generic architecture, with no code for either outside their six places |
| Manual intervention | Handoff rate reported; every handoff carries a reason written by the agent |

Calibration material and independent evaluation material are always separate. Nothing is tuned on a held-out set.

**Jev's run-to-run variation is a calibration obligation (Fable, with A22).** Live, Jev answered 0.00 and 0.01 on byte-identical requests (`docs/olo/x2/LIVE_GAP_MATCHING_dd9ca4a8d4.md`). The calibration material measures that spread for the pinned version, and no threshold, a dismissal threshold above all, is set within the measured spread of where answers land. Where Jev must be repeatable, a guarantee rests on the identical request (A21's case 113), never on identical probabilities.

## 10. Development roadmap

Seven milestones take Olo from the current cut to the complete generic architecture with its two proofs of concept, with one corrective successor (X1.1) to the memory foundation. Every earlier roadmap is superseded. Each milestone ends in one checkpoint, and the next does not start until that checkpoint passes.

| Milestone | Delivers | Depends on | Checkpoint, by the auditor |
| --- | --- | --- | --- |
| X0 | Initial architectural cut | Nothing | Audited; approved through X0.5 |
| X0.5 | Clean, audited development baseline | X0 | Audit and alignment review |
| X1 | Memory foundation and information authority | X0.5 | Audit and alignment review |
| X1.1 | Foundation refinalization: corrections from the final adversarial reviews; this consolidation | X1 | Independent technical and architectural verification; product-owner acceptance |
| X2 | Work discovery | X1.1 | Audit and alignment review |
| X3 | Generic preparation and the action registry | X2 | Audit and alignment review |
| X4 | Approval, execution and verified outcomes | X3 | Audit and alignment review, with the execution boundary in depth |
| X5 | Gmail and Calendar proofs of concept; acceptance | X4 | Full audit and held-out evaluation |

The auditor conducts every independent implementation audit and every architectural alignment review, against this document, reading the code and the diff. The architect designs the architecture and resolves architectural questions the audits raise; the architect does not audit implementation. There are no other review procedures. The implementer tests functionally throughout and reports behaviour on labelled material, not test counts alone.

From X1 every milestone follows one chain: implementation → audit by Neon, the auditor → remediation and re-audit → sign-off by Fable, the architect → reconciliation by GPT → approval and freeze by the owner. The implementer cannot authorise a deviation from this document: an unexpected architectural decision is stopped and reported to GPT.

Rules for every milestone: the Hermes core is untouched; each invariant in section 9 holds from the milestone it applies from; nothing outside the milestone's scope is built, including later components built early to demonstrate a later invariant; no production deployment, credential administration or provider verification work is undertaken.

### X0: Initial architectural cut

**Status: implemented on branch `X0` at commit `976efe0e75`; audited; approved through X0.5.**

|  |  |
| --- | --- |
| Objective | Remove the rescheduling-shaped architecture so the generic one can be built on what remains |
| Audit | The auditor's adversarial audit of `976efe0e75` against `c0df854a81` (175 files changed, 2,733 lines added, 25,888 removed) found the cut largely clean and failed it on two defects |
| Confirmed removed | The extractor, the phrase grammar, the context builders, the lexical reply checks, the context-first prompt, proposal, tools and critic, every agent tool, nine legacy executor operations, earliest-slot selection, the offers tables, prose matching and legacy routing |
| Confirmed intact | Approval by hash, the freshness check, conflict checks, expiry, at-most-once effects and reconciliation. Test fixture operations are confined to tests. The Hermes core is unchanged. Ingestion, identity, storage, Calendar records and projection pass their suites |
| Blocking defect 1 | The unresolved-match table, its writers, `resolve_commitment`, the `resolve commitment` command and their health reporting remain live |
| Blocking defect 2 | Nine HTML quote-stripping regression tests for retained code were deleted with an unrelated test file |
| Other findings | `agent_scope.py` was removed although not listed. A plugin-registration test was deleted, not updated. The README still frames the product as a zero-LLM pipeline. Two later-milestone changes landed early. Appointment-shaped columns remain in the trigger, run store and actions CLI |
| Approval | Not separate. X0 is approved when X0.5 passes |

Both defects and the other findings are resolved in X0.5, as specified below.

### X0.5: Foundation realignment and remediation

**Status: accepted; tagged `X0.5` at `c24a7c713c`.**

|  |  |
| --- | --- |
| Objective | A clean, independently audited baseline from which all later development proceeds |
| Scope | Remediation of the X0 cut per the auditor's findings, and three verification experiments. No new architectural component |
| Provider-record remediation | Apply the provider-record rule of section 5: one record per provider key, with a change of verified counterparty applied as a new version of the same record and the earlier association kept in history. Then remove what that rule makes unnecessary: the unresolved-match table and its migrations, `record_unresolved`, `settle_unresolved`, `open_unresolved`, `waiting_on`, the unreachable prose branches of `apply_event`, the `ledger_unresolved` outcome, `resolve_commitment` and its replay, the `resolve commitment` command, and their entries in review and health reporting |
| Remove | `deepseek.py` and its tests, which have no caller. The scripted call to a deleted tool in the live-agent tests. The retired product framing in `docs/olo/README.md`. Any other residual reference to a removed component |
| Restore | The nine HTML quote-stripping regression tests, asserting directly on the authored text that `prepare_signal` returns. An assertion that the plugin registers no agent tools and only its guard hook |
| Retain | Everything section 4 lists as retained. The executor's guarantees and every assertion in their tests. The two changes X0 made early: messaging decoupled from Calendar configuration, and projection decoupled from the feeder. The unused Calendar availability primitives, which X5 needs |
| Not restored | `agent_scope.py`. Its requirement is specified in section 7 and built in X3, keyed to work items |
| Carried forward by name | Appointment-shaped columns and states in the trigger, the run store and the actions CLI, re-keyed to work items in X2 to X4. The benchmark-era entity extractor, kept only for migration and benchmark scripts until X1 |
| Introduce | Two build checks: the wording check for invariant I1, and a check that removed components have not returned. This document, committed as the governing specification |
| Verification experiments | Three isolated experiments that change no product code, with results recorded in section 11: `ctx.llm` from the worker's scheduled command path; the Jev API against its documented limits, billing, batching and isolation; read-only loading of a Hermes skill in the preparation profile |
| Excluded | Any new architectural component, and any later component built early to demonstrate a later invariant |
| Acceptance | The tree imports cleanly, apart from the pre-existing vendored reference file. The retained suite passes with the executor's approval, expiry, conflict, at-most-once and reconciliation assertions unchanged. The invariants that apply at X0.5 hold: I1, I4, I5, I8, I9, I12, I13 and I15. For a Calendar event whose verified counterparty changes: exactly one record exists for its provider key, the earlier counterparty remains in its history, the record's version increases so a proposal based on the earlier version is refused, and nothing waits for an operator. No reference to the unresolved-match machinery remains. The nine restored tests pass. Collection, identity, storage and provider records run on fixtures |
| Checkpoint | Audit and alignment review by the auditor. The baseline is tagged |

This is the complete X0.5 inventory. It consists of the auditor's findings, the provider-record rule that resolves the first of them, and the three approved experiments, whose answers fix design details of X2 and X3.

### X1: Memory foundation

**Status: implemented on branch `X0` from baseline `c24a7c713c` (tag `X0.5`); Neon's audit returned FAIL and was remediated after Fable's decisions (below); Neon's second, technical-foundation audit returned FAIL and was remediated after Fable's four further decisions (below); Fable's recurring provider-record decision was implemented; Neon's technical re-audit returned FAIL on stage-level fencing only (R1) and R1–R4 were corrected; the owner operator commands (decision C) were added. Accepted by the product owner on 2026-12-13, following independent technical and architectural approval. Approved implementation: `9c4bf62f59295bb4dd8415fc59872aa3392c6205`; frozen as branch and annotated tag `X1-FINAL` (documentation-only finalization on top of it). Decisions and evidence: `docs/olo/x1/X1_MEMORY_FOUNDATION.md`; live Hindsight: `docs/olo/x1/HINDSIGHT_PROBE_BEFORE.md`, `docs/olo/x1/HINDSIGHT_PROBE_AFTER.md`, `docs/olo/x1/HINDSIGHT_PROBE_REAL_MODEL.md`, `docs/olo/x1/HINDSIGHT_PROBE_REMEDIATION.md`.**

Final review verdicts:

* **Technical (Neon, two independent audits): PASS** on the X1 foundation at `ee174733096dfb74a3cf30bd57829c63205937fd`.
* **Architectural (Fable): PASS** on the same foundation; Fable's three decisions (A, B, C, below) approved by the product owner.
* **Owner operator commands** (`9c4bf62f59`): independently verified, technically and architecturally, before acceptance.
* **Product owner: X1 accepted, 2026-12-13.** Approved implementation `9c4bf62f59295bb4dd8415fc59872aa3392c6205`; at that commit the full Olo Linux suite passed (2487 passed, 0 failed, 2 environment-gated skips) and the committed-tree build checks added no findings against `X0.5`.

Fable's decisions on the audit (X1 remediation):

* **Business-bank outcome identifiers** are opaque: one unique random identifier per outcome record, generated with the record (existing records backfilled in one transaction), stored in `outcome_records` — the column is the mapping. Projection, retry and reconciliation read it, never derive it. The worker and the operator's tooling resolve it to the outcome and its source; opening it by handle returns the de-identified statement only; it never appears in counterparty memory or a timeline.
* **Isolation fails closed per fact.** An owner fact that would break business-bank isolation is held: left out, its projected version retired, the hold and its reason reported in health; independent valid documents keep projecting and retiring. A systemic failure that prevents validating the bank still refuses the bank.
* **The executor's configuration** is read in place by the worker: read permission on that one non-secret file (a POSIX ACL entry for the ledger owner), root its only writer, no copy, no socket operation, no new group membership. Correction (technical remediation): X1 makes two executor changes, not one — the naming-only change to `olo/executor/ledger_view.py`, and the authorised provisioning of that read permission (`olo.executor.install.grant_config_read`, applied by `provision`). The technical remediation changes no executor file.

Fable's decisions on Neon's technical-foundation audit (X1 technical remediation):

* **Projection concurrency and budget.** One projection lease per business, covering both banks: the existing source lease, keyed by the business. Every operation that changes either bank or its bookkeeping holds it (the scheduled projection, manual reconciliation, retry and setup); a scheduled run that finds it held reports busy, not failed, and a manual command reports busy and exits; ingestion keeps its own leases. The spend budget and the document caps are business totals: usage is still measured per bank and summed, and enabling the business bank never raises what the business may spend or submit. Every model-triggering request passes the usage guard — retains, consolidation, mental-model creation and refresh — and nothing is submitted while usage is unreadable. Mental-model creation and refresh are operations in the existing operations table: intent persisted before the request, the returned id recorded, polled and recovered like any other. The guarantee is bounded overshoot, not a hard cap: once observed spend reaches the budget nothing new starts. Overshoot is bounded by the whole admitted backlog, including successor consolidations. Only a provider spending limit is a hard ceiling.
* **Reassignment, ordering and ownership.** A version belongs to the verified counterparty recorded on it, never to one inferred from its position. Version number is the order of application; provider timestamps are kept unchanged and order the display within one counterparty's versions. Only a revision newer than the newest applied one can change the counterparty; a late, older revision is recorded under its own counterparty, never reassigns and never becomes current. Current state comes only from the current holder's applicable versions; with none, there is no state. A reassignment and its state are committed together. The incoming counterparty receives `ledger:<id>:v<n>`; the previous counterparty receives `ledger:<id>:v<n>:ended`, which exposes only the record reference, the provider time and the fact that the association ended — never the incoming counterparty, its signal, handle, content or later state — and is its own original, its Hindsight document carrying no incoming-side supporting document. `:assigned` is removed and its documents retired. The worker and the operator keep full traceability through privileged paths, not through counterparty-scoped retrieval.
* **Canonical signal identity.** Every signal is `sig:<source>:<external_id>` (sources contain no colon; external ids are kept verbatim); no production reader resolves a signal by external id alone. Stored references are migrated in one transaction: an authoritative associated source wins; otherwise exactly one matching signal is rewritten canonically; none or several become a marked legacy form (`legacy:sig:…`) that health reports and that authorises nothing. Old Hindsight identifiers are retired and canonical ones retained.
* **Business organisation identity.** In the business bank's gate exactly the owner-stated profile name is exempt; nothing else, and no exemption without a profile. Employees' names, emails and phone numbers stay protected; no role field exists.

Fable's decision on recurring provider records (X1 final correction), with its clarification:

* **Coverage follows the business's uninterrupted acceptance of the series.** Continuity is judged on the series record as a whole: the acceptance in force begins at the first applied in-force version since the last cancellation, decline or awaited response, whichever counterparty held the series. A change of counterparty is not an interruption; late versions never count. An occurrence revision is stale only if it is not newer than that start.
* **An occurrence belongs to the counterparty its own revision names.** It is a separate provider record. Reassigning the series never changes an occurrence's owner; an occurrence revision writes only to its own record, never to the series' owner, current state or versions.
* **Coverage is evaluated as of the occurrence revision's time:** the business's acceptance in force then, and the recurrence rule in force then producing the original slot (the rule is a property of the series and may be read from any version).
* **Only an instant crosses holders.** The coverage version is stamped with the start of the business's acceptance; its source and notes come from a series version of the occurrence's own counterparty — their version in force at the revision's time if they held the series then, otherwise their first in-force version. It never carries another holder's handle, notes or identity. The one disclosure accepted: that instant may precede the counterparty's own association with the series.
* **An occurrence naming a counterparty with no eligible series version waits** (no record), and the existing re-queue applies it once that counterparty acquires one. Occurrence revisions marked stale under the earlier, holder-only reading are re-queued once through the same re-queue.
* **The counterparty-scoped series read view (D18) is unchanged:** what a counterparty is shown as its acceptance is its own. Only the staleness test and the coverage timestamp use the record-level acceptance.

Owner operator commands (the final X1 addition; Fable's scope):

* **The owner's entry route in this phase** is three commands under `hermes olo`, thin wrappers over the business vault's existing functions (`olo/hermes_plugin/cli_owner.py`): `owner bind|retire|show` (`bind_owner`, `retire_owner`, `owner_identity`; a binding records that it was made on the operator command line); `fact state|correct|retract|list|history` (`state_fact` for every write — a correction is a new version of the same fact id, a retraction inherits the fact's scope; optional counterparty scope by contact id; the statement stored verbatim, its source `owner:<reference>`); and `profile set|show` (`state_profile`, name and IANA time zone).
* Author and approver are the bound owner identity; with none bound, or after it is retired, every write is refused and no command binds one implicitly. The vault's refusals are reported as they are; the commands add no validation of statement wording. Timestamps come from the clock. The commands write olo.db through the existing operator commands' connection, as the worker (I4), and never call Hindsight: the next scheduled projection carries the change. No change to the vault, schema, gate, projection or executor.
* **Accepted limit: the command line trusts that its user is the owner.** Whoever runs it as the worker's user is taken to be the owner. A verified owner-facing channel is deferred until an owner surface exists.

Decisions approved by the product owner on 2026-12-13 (recorded here; built where stated):

* **A. A signal has participants, not one counterparty.** Amends the ambiguous-identity rule (section 6) and the several-counterparties rule for provider records (section 5). Built in X2 and X3; nothing of it is built in X1.
  - Every outside address is resolved on its own by the existing exact-identifier rule; the signal carries the set of contacts.
  - Several participants is not "ambiguous" and does not go to the operator. Ambiguous means only one address claimed by more than one contact.
  - The signal appears in each participant's timeline and counterparty memory. Nothing else about one participant reaches another. A Bcc recipient is never shown to others.
  - A provider record has at most one counterparty; an event with several outside attendees is recorded with none, not held for an operator.
  - X2: candidates are gathered per participant and per thread; same-matter stays Jev's question; a work item opened from such a signal carries the participant set.
  - X3: a work item with several participants is prepared from shared context only: signals all of them are on, linked provider records, the business vault and bank.
* **B. Worker generative calls** (closes assumption A1, and the outstanding decision on A1's partial result). Built in X2.
  - One provider-neutral client inside Olo behind a single seam; OpenAI-compatible chat completions; base URL, model and key file from configuration; no provider named in code.
  - Every call has a maximum output size, a timeout and a recorded spending budget.
  - Structured output validated by code; a failed or invalid call leaves the signal unprocessed for retry.
  - Reason: Hermes's plugin model access does not forward the output limit, enforces no budget and is not given to scheduled no-agent jobs (X0.5 experiment). Revisit if upstream closes these. The preparation agent keeps Hermes's model configuration.
* **C. Owner entry route.** Built in X1: the three operator commands above.
  - Limit: the command line trusts that its user is the owner; a verified owner-facing channel is deferred until an owner surface exists.

Decisions A and B are written into sections 2, 3, 4, 5, 6 and 7 (amendments register, section 11).

|  |  |
| --- | --- |
| Objective | The four information layers and the authority rules of section 5, usable by everything built after |
| Introduce | The counterparty timeline and read-by-handle. The commitments record with versioning and validation. Owner-stated facts with provenance. The business profile, including the time zone, independent of any capability's configuration. The second Hindsight bank with its bindings, and a projection that fails closed. Provenance labels on every recalled item. Projection of owner-stated facts and configuration into the business bank; the outcome-record pipeline; consolidation; the initial mental models. Scoped recall functions for both banks. A recall measurement harness |
| Extend | The projection, to build its documents from canonical contacts inside Olo |
| Remove | The benchmark-era entity enrichment and feeder coupling in production paths |
| Retain | The rolodex, content store, provider recorders, projection outbox and reconciliation |
| Depends on | X0.5 |
| Excluded | Jev, work items, agent tools, the commitment writer, features that consume learned patterns, encryption |
| Acceptance | The exact path answers 100% of known-answer questions. Any timeline entry opens its original. Invariant I7 is demonstrated by a test that attempts to break it. Business-local time is available with no capability configured. Owner-stated facts appear in the business bank, a mental model refreshes after consolidation on the deployed Hindsight version, and nothing in the business bank identifies a counterparty. The semantic path's miss rate is measured. Clarification to the acceptance line 'any timeline entry opens its original'. For an ended marker, the original is the marker's own restricted record. Full source traceability stays with the worker and the incoming counterparty. |
| Checkpoint | Audit and alignment review by the auditor |

### X1.1: Foundation refinalization

**Status: accepted by the product owner on 2026-12-14, following independent technical and architectural approval. Approved candidate: `17c0ba172b22242445ceca316ad481232383553d`, built on the frozen baseline `1d5820785c` (`X1-FINAL`); frozen as branch and annotated tag `X1.1-FINAL` (documentation-only finalization on top of it). Corrections: five commits, `9e16b06b7e` (identity) to `c16f1a801a` (operator ownership); final corrections from the X1.1 reviews: `f005b14a22`.**

Final review verdicts:

* **All three independent reviewers (technical, architectural, memory): PASS** on X1.1 at `050ae3051811fe8462cec1c7d5a14bc19d2d0b4a`. Fable's architectural pass confirmed the operator-ownership decision is implemented exactly and asked for one documentation correction (decision A in sections 6 and 7), made in `17c0ba172b`.
* **Final corrections** (D1, D2, D4, D5; D3 deferred) in `f005b14a22`, with the specification correction in `17c0ba172b`: approved with the candidate.
* **Product owner: X1.1 accepted, 2026-12-14.** On the approved candidate's code (`f005b14a22`; `17c0ba172b` changes documentation only) the full Olo Linux suite passed (2576 passed, 0 failed, 2 environment-gated skips); each X1.1 regression test was shown failing on the commit it corrects; the committed-tree build checks passed (removed-components 0, wording 0, build-check tests 35/35, no Hermes core change); and `scripts/check` reported the same findings as the accepted X1 implementation in every check.

|  |  |
| --- | --- |
| Objective | Correct the defects found by the final adversarial reviews of X1 (Neon technical and architectural, Astra memory, Fable architectural) without architectural expansion. The architecture of X1 stays approved |
| Identity (Neon A1, A4) | A disputed identifier stays ambiguous through production ingestion: contact creation runs in one transaction that re-reads disputes and claims, so neither a stale index nor a concurrently committed dispute or claim lets it through, and a signal never renames, relinks or re-sources an existing contact. A source that revoked an identifier can assign it again to another contact; an active claim by another contact is still a conflict |
| Supervision (Neon A2) | Every start, by an operator or the supervisor, gets its start-up grace until the new process has been healthy; process lifecycle operations are serialised per database |
| Operator ownership (Neon A3) | Amendment A3 (section 5), as Fable decided it |
| Memory (Astra; Neon architectural) | The business bank's gate compares Unicode-normalised text and never reads its own structural markers as a counterparty's name; counterparty recall admits only the confirmed copy of the current rendering (section 5); an undeclared signal kind is counterparty-stated |
| Hardening | Malformed or null usage statistics fail closed; an unhashable executor operation is a protocol refusal and the scheduling rules see sub-minute ends and microsecond starts (the two authorised executor changes); consolidation discovery reads every page; the owner commands initialise the contact tables on a fresh database and close their connections; reconciliation reports a document whose retirement failed as obsolete, not confirmed; manual retry and setup writes are fenced by the projection lease |
| Final corrections (X1.1 reviews of `050ae30518`; all three reviewers passed) | D1: the business bank's gate matches phone numbers on the same normalised text as its other checks, so invisible format characters between digits no longer hide one. D2: an operator assignment refused for its grant leaves no transaction open. D4: an infinite token count fails closed as unreadable statistics. D5: assigning a signal whose revision changed nothing says so, instead of naming a later revision; behaviour unchanged. Decision A's work-item and preparation parts written into sections 6 and 7 (Fable). D3 deferred (section 11) |
| Excluded | Everything deferred below and in the carry-forwards: participants, the generative client, Jev and all other X2 work; automated-sender changes; projection modularisation and broad test restructuring; retrieval performance and resource management; generic provider-record restructuring; internal-only owner facts; new adapters, broader preparation scopes, proactive outreach. The projection's size waiver stands |
| Acceptance | Each defect reproduced on `1d5820785c` by a behavioural test that fails there and passes on X1.1; Fable's A3 conditions demonstrated (rollback, unchanged historical versions, later revisions, recurring records, projection); the full Olo Linux suite, supervisor and committed-tree build checks pass; executor guarantees and every earlier X1 correction intact |
| Checkpoint | Independent technical and architectural verification; product-owner acceptance. X2 does not start before it |

### X2: Work discovery

|  |  |
| --- | --- |
| Objective | Every observed event and elapsed time becomes a work item or a recorded decision that none exists |
| First step, isolated | Participants (decision A) through the signal contract, timeline, recall, projection and provenance, which today assume one contact per signal. It is built first, as its own step, and passes its own independent isolation verification before any discovery code is written (Fable) |
| Introduce | The canonical signal contract and processed-signal record. Candidate gathering, with the counterparty facts of section 6. The provider-neutral model client (decision B). The Jev client, pinned, with an endpoint allowlist, key file, and call and token budgets. The four questions. A calibration set that includes cold signals, kept separate from all held-out material. Generative triage and the commitment writer through the model-access seam. Work items with the full lifecycle. The clock, for commitments and unanswered threads. The dispatcher's claim and queue, with no launcher (A54) |
| Extend | `agent_trigger.py`, reduced to the bounds and the launch of one turn; the queue, the claim and its budgets are `olo/dispatch/`. Health and activity reporting, to show work items and the four justified owner categories |
| Remove | What remains of legacy routing and prose-commitment handling. Automated-sender detection as a filter on work; it keeps its role in the rolodex only |
| Depends on | X1.1; the X0.5 verification results for `ctx.llm` (closed by decision B) and Jev |
| Excluded | Preparation, proposals, execution, any capability logic, Hindsight recall in Jev's state, additional Jev questions |
| Acceptance | 100% of canonical signals and clock firings receive a recorded decision. Dismissal is disabled until thresholds are calibrated and documented. Miss and false-work rates are reported on labelled material including cold signals. On fixtures: a reply attaches to its item, a finished item reopens, two items merge, Olo's own sent reply opens no work, a retry after a crash creates no duplicate. A business-side promise yields one commitment and a repeat does not duplicate it. An unanswered thread yields exactly one due signal (A45–A49). A mailbox's history opens no work, and its commitments, timeline and memory are as they would be without a boundary (A1–A6) |
| Checkpoint | Audit and alignment review by the auditor |

### X3: Generic preparation and the action registry

|  |  |
| --- | --- |
| Objective | One preparation architecture that takes any work item to a validated outcome |
| Introduce | The generic context tools. The core prompt and the playbook mechanism, as Hermes skills if verified and files otherwise. The action registry and validation core. The proposal format. The five turn outcomes, the agent's outcome store, and the worker's collection of it. Turn launch bound to a work item, with run isolation as section 7 requires and one regression test per requirement. The generic message action's declaration |
| Extend | The run and handle store. The preparation profile's declared tool surface |
| Retain | Handle mechanics, quote verification, code-rendered local times |
| Depends on | X2 |
| Excluded | Executor changes; proposals are validated and captured but not executed. Capability tools and playbooks beyond what the extensibility test needs |
| Decide first | Whether owner facts carry an internal-only marker (section 11). How the provider-record store stops taking its shape from calendar events, with I10 |
| Insufficient context | Never justifies a speculative action (product owner, 2026-12-20; section 7). Demonstrated on work items whose counterparty's record has a gap, or whose own message could not be read in full |
| Acceptance | A counterparty question yields a message proposal or a reasoned handoff. A false-positive work item ends as nothing needed. No accepted proposal references a foreign, stale or fabricated handle or an unverifiable quote. The dummy-action test passes. Invariants I5, I6, I10 and I14 are demonstrated. Preparation outcomes are measured on labelled material |
| Checkpoint | Audit and alignment review by the auditor |

### X4: Approval, execution and verified outcomes

|  |  |
| --- | --- |
| Objective | Approved proposals execute through the existing controlled boundary, and their outcomes return to memory and discovery |
| Introduce | One registry-dispatched propose operation. A read-only status operation for the worker. The policy approver, which approves and triggers execution, switchable, on a test executor only. Matching of Olo's own effects to work items. Outcome recording on the timeline and retention into both banks |
| Extend | The executor's subject and basis, keyed by work item and version plus the versions of referenced provider records. Executor configuration, so messaging and time zone do not require a particular capability |
| Remove | Legacy executor operations |
| Retain | Identity-checked sockets, approval by hash, the basis check, at-most-once effects, reconciliation, and every assertion in their tests |
| Depends on | X3 |
| Excluded | Messages to several recipients or in new threads; earned autonomy; any owner-facing front end |
| Risk | Larger than it reads: the executor has three hard-coded operations, each tied to a provider record, and making it registry-driven reworks the most security-critical component (Fable) |
| Acceptance | A proposal travels queue, approval, execution, verified outcome and work item `done`, with the approver recorded. A proposal on a superseded or merged work item cannot execute. With the policy approver off, nothing executes. No action is carried out on a basis that is missing, unsettled or unresolved (section 7). The outcome appears on the timeline and as a business-bank record with no counterparty identifiers |
| Checkpoint | Audit and alignment review by the auditor, with the approval and execution boundary in depth |

### X5: Proofs of concept and acceptance

|  |  |
| --- | --- |
| Objective | Demonstrate the generic architecture end to end with two capabilities, and accept it |
| Introduce | Gmail correspondence: answering questions from the vault, clarifications, follow-ups, and time-based follow-up. Calendar rescheduling: a playbook, a free-slot read tool, a move action declaration, and verification from the provider record |
| Depends on | X4 |
| Excluded | Any other Calendar action, any other integration, production deployment |
| Decide first | Whether the extensibility test also adds an adapter and a provider record type (section 8) |
| Acceptance | Every criterion in section 9, measured by the auditor on held-out material. The pipeline runs unattended on test accounts with the policy approver on. No code for either capability exists outside its six places |
| Checkpoint | Full audit and held-out evaluation by the auditor |

Completion of X5 completes the generic architecture. What follows is not planned here.

## 11. Verified findings, assumptions, decisions and deferrals

### Verified by reading code or documentation

Nothing below was established by running anything.

| Finding | Source |
| --- | --- |
| Before the cut, deterministic code decided which messages mattered, which record a message concerned and whether its wording was acceptable, ahead of any reasoning. Thirteen such judgements were inventoried and independently confirmed | `olo/m4-context-first` at `c0df854a81`; the auditor's independent inspection |
| Collection, storage, identity, provider recording, the run and handle store, and the executor's approval and at-most-once core are generic and reusable | Same |
| The authoritative database is writable only by the worker's identity; the executor's store is readable only by the executor | Same; confirmed by the auditor |
| Hermes Kanban is a single-user task board whose workers automatically receive board tools | Hermes documentation and tool gating in the repository |
| The Hermes memory-provider interface is driven by agent sessions; Olo's preparation profile switches it off | `agent/memory_provider.py`, `olo/agent_profile.py` |
| The official Hindsight plugin, version 2.0.0, retains conversation turns, recalls before each turn, scopes by session-derived placeholders, and requires `hindsight-client` 0.10.1 or later | The plugin's README and manifest at commit `33f51b2` of `vectorize-io/hindsight` |
| Hermes `ctx.llm` offers plain and schema-validated calls with host-owned credentials and a provider allowlist | Hermes developer documentation in the repository |
| Hindsight 1.2 mental models are generated by reflect from a source query, can be scoped by tags and refreshed after consolidation, and have no documented way to set content verbatim | [Hindsight 1.2 documentation](https://hindsight.ai/oss/1.2/developer/api/mental-models) |
| Jev's primitives, context limits, price and documented weaknesses, as stated in section 6 | [TypeSafe documentation](https://docs.typesafe.ai/models.md), read from stored copies |
| The X0 branch's removed and added modules, as stated in section 10 | File lists and search at `976efe0e75` |

Fable's architectural review of X1 (2026-12-13, by reading at `1d5820785c`; nothing run) found that Hermes's tool dispatch already passes a session identity to plugin handlers as part of its plugin contract, and that each turn is its own process, so a launch-time binding is also available. This bears on assumption A8; it is not yet verified by running.

The auditor's findings on X0 were established differently: by independent inspection of the diff and by running the retained test suites at `976efe0e75`. They include the two reachable paths that still write unresolved matches, both arising from a Calendar event whose verified counterparty changes; that every other branch writing them is unreachable. Separately, the architect read in the repository that Hermes's tool dispatch function carries session, turn and task identities; whether they reach Olo's handlers is assumption A8.

### Verified by running: the X0.5 experiments

Three isolated experiments, run on 2026-12-11 against branch `X0` at `976efe0e75` with test data, disposable Hermes homes and loopback or synthetic inputs. None changed product code, the production tool surface or a trust boundary. A verdict here records what was observed. It does not by itself choose an assumption's "if false" path: those choices are listed under outstanding decisions.

**A1, `ctx.llm` from the worker's scheduled command path: partially verified.**

| Property | Observed |
| --- | --- |
| Scheduled path | A Hermes cron no-agent job running Olo's real shim preamble (`olo.hermes_plugin.schedule.shim_source`, job created with `ensure_job`) completed under `hermes cron run` (`last_status: ok`). Inside it, the same `PluginLlm` facade that `ctx.llm` returns, bound to plugin id `olo`, completed calls |
| Worker identity | Every call ran as a disposable non-root user (uid 988) owning the disposable `HERMES_HOME`. The host injected the configured key; the probe never handled it |
| Structured output | `complete_structured` with a JSON schema accepted a valid answer and rejected an invalid one (`'maybe' is not one of ['ok', 'no']`). Validation runs only when `jsonschema` is installed (`agent/plugin_llm.py`); it was |
| Provider allowlist | An override to a listed provider succeeded. Overrides to unlisted providers were refused before any request left the process (`PluginLlmTrustError`; the second loopback server received nothing). A control run with both providers listed reached the second server once |
| Not as assumed | (a) A no-agent shim is a separate process that never receives a `ctx`: reaching the facade needed either private plugin-manager internals and a hand-built `PluginContext`, or constructing `PluginLlm` directly, which its docstring discourages. (b) The plugin id is self-asserted: `PluginLlm(plugin_id="olo")` received olo's trust with the plugin neither installed nor enabled, and the trust configuration is writable by the same uid. (c) Budgets: `max_tokens` was silently not forwarded on an OpenAI-compatible `custom` endpoint (`agent/auxiliary_client.py::_forwards_max_tokens`); `timeout=2` is per attempt with retries (9.2 s observed); there is no spend, rate or token budget in `PluginLlm`. (d) The allowlist constrains explicit `provider=` overrides only; a call without one goes to the profile's default provider whatever the list says |
| Limitations | Loopback model only; manual `hermes cron run`, not a scheduler tick; a copied, byte-identical interpreter for the non-root user; not run from the root-owned install under `olo-boot` |

**A2, Jev against its documentation (pinned `jev-1.14.0`): partially verified.**

| Property | Observed |
| --- | --- |
| Pinning | `jev-1.14.0` is accepted and echoed in every answer; `jev-latest` and `jev-preview` answer as `jev-1.14.0`; unknown versions are refused (`400 Unknown model`), never substituted. `GET /v1/models` lists only the aliases, as documented |
| Limits | Verified. Per question: 33,004 billable input tokens accepted, one more filler line refused. Per request: 65,774 accepted, the next line refused. Every over-limit request, including one over-limit question inside a batch, was refused whole with `400 max_tokens_exceeded`, which does not say which limit; the long-context header lifted the per-question limit. The thresholds fit 32,768 and 65,536 tokens of content plus a fixed overhead of roughly 250 tokens (an inference) |
| Batching | Verified. Noul, Score and Choice questions in one request return answers keyed by name in the documented shapes, with one `usage` per request; the state is counted once per request whatever the number of questions (13 questions: 635 tokens batched, 4,535 sent singly) |
| Question isolation | Verified for the probes run. Thirteen questions, three repeats each, batched and alone, agreed within run-to-run noise (largest difference 0.04). Two leak probes with strong positive controls showed a sibling question's text is not visible (code word 0.01 to 0.02 against 0.99 with the word in the state; a fact 0.29 to 0.31 against 0.97 to 0.98). A cross-question injection probe was inconclusive: its control barely moved |
| Billing | Partially verified. The API reports only `usage: {input_tokens, output_tokens}`, deterministically. The charged price, whether output tokens are free and whether refused requests are billed cannot be observed from the API (console or invoice needed). A minimal request is about 275 billable tokens, against the documentation's example of 120. Estimated spend for the experiment: about $0.05 (151 calls) |
| Latency | Small requests, one question or twelve: median 0.10 s, maximum 0.12 s. A 65k-token request: median 0.49 s, maximum 0.52 s. No 429, 529 or timeout in 151 calls. The specification sets no latency threshold |
| Also observed | Answers vary by up to 0.05 between identical requests. One probe of Choice option order showed no first-option bias |
| Limitations | One client location, about ten minutes, no rate limit reached; synthetic data; isolation is a finite probe set, not a proof; no console or invoice access |

**A3, a Hermes skill loaded read-only in the preparation profile: verified for a per-launch or per-job reference, falsified for profile configuration.**

| Mechanism | Observed in the restricted business profile (`hermes olo setup`, restriction unchanged) |
| --- | --- |
| `hermes chat -q … -s <skill>` | The whole SKILL.md reached the system message. No request carried a `tools` key. The model's scripted `skill_manage` edit and create calls were refused ("does not exist"); the skill's files were unchanged and no new skill appeared. `hermes olo agent-profile` passed before and after |
| `/<skill>` as the message, and a cron agent job's `skills` field | The skill reached the user message; no tools offered; the cron job's `skill_manage` attempt refused |
| `skills.auto_load` in `config.yaml` | Nothing reached the model: Hermes drops auto-loaded skills unless a skills tool is offered (`agent/system_prompt.py`). Enabling the `skills` toolset to make it work offers `skill_manage`, `skill_view` and `skills_list`, and `hermes olo agent-profile` then fails |
| Limitations | Loopback model only. `skill_view` and `skills_list` attempts were not exercised in this run (they were not offered; `tests/olo/test_business_agent_profile.py` refuses `skill_view`). Hermes records skill usage when a skill loads, and the curator, bundled skills and `/<skill>` messages from a chat user were not examined. Channel-bound skills, Kanban workers, webhooks, the TUI and ACP were not exercised. The injected block names the skill's directory and the terminal tool, which the agent does not have |

### Verified by running: X1, live Hindsight

Run on 2026-12-11 and 2026-12-12 against a disposable server of the deployed build (`hindsight-api-slim` 1.2.1, fork `tamdev999/olo-persistentmemory` at `0eb02d8c`), with synthetic data, before X1 and again with the X1 code. Mode A is the deployed configuration (no model provider). Mode B uses a loopback stub model, so its results verify mechanism only. Evidence: `docs/olo/x1/HINDSIGHT_PROBE_BEFORE.md` and `docs/olo/x1/HINDSIGHT_PROBE_AFTER.md`.

| Property | Observed |
| --- | --- |
| Two banks | Independent under one tenant key; Olo binds each separately and refuses one bank for both roles |
| Counterparty scope | No crossing in recall, observations or consolidation inputs, using the strict tag modes only (`any` and `all` also return untagged memories). Entities are bank-wide; an entity named only by deleted documents stays listed with zero mentions |
| Replacement and removal | Re-retaining a document id replaces content, tags and metadata in place. Deleting a document removes its facts and chunks and every observation citing it: in Mode B, 11 observations cited a retired legacy provider-record document before and none after |
| Business bank | Holds owner facts, the profile, enforced configuration and de-identified outcomes. A scan of every document, memory unit, recall result (31 queries), observation and mental model found no counterparty identifier or handle |
| Exact path | 22 of 22 known-answer questions answered (100%); every timeline entry opened its original, hash-verified |
| Semantic path | Miss rate on 25 synthetic questions: Mode A, counterparty 47.1% (the email documents cannot be retained without a model) and business 0%; Mode B, 0% and 0%. The banks were too small (12 to 18 memory units per scope) for these to mean much |
| A4: mental models on the deployed version | Supported. Prose retention, consolidation and mental models need a configured model; Mode A ran with none, so they did not run there. That is a missing model configuration, not an incompatibility of the deployed version (corrected in the X1 remediation: the first X1 report read it as "not supported as deployed"). `olo/hindsight/setup.sh` configures `deepseek-flash`. With a model (the stub in Mode B; a real model, next section) both mental models were created and refreshed after consolidation |

### Verified by running: X1 remediation, real model

Run on 2026-12-12 with `deepseek-flash` (as `olo/hindsight/setup.sh` configures it) behind a disposable Hindsight 1.2.1 server, synthetic data only, Olo's budget guard capped at $2 per bank under an owner-authorised $5 cap. Two full runs; actual spend $0.565 in total (1,509,742 input and 93,214 output tokens). Corpus: 5 counterparties, 46 emails, 79 counterparty and 19 business documents; 52 known-answer questions written before any run. Evidence: `docs/olo/x1/HINDSIGHT_PROBE_REAL_MODEL.md`.

| Property | Observed (run 2; run 1 the same except where stated) |
| --- | --- |
| Prose retention | 46 of 46 emails retained with extracted facts (60) |
| Consolidation, scheduled path | Counterparty bank: 69 observations, each scoped to one counterparty with every source fact in scope. Business bank: 23 observations, all from business documents |
| Mental models | Both generated with substantive content (3,586 and 2,769 characters) and refreshed after consolidation. Neither exists until first generated; the first generation came from a consolidation or from Olo's owed refresh |
| Isolation, including derived memory | No counterparty identifier, name, phone or handle in any business document, memory unit, observation, mental model or business recall; no cross-counterparty item in counterparty recall |
| Replacement, retirement, holds | A new fact version replaced in place; retired documents gone (HTTP 404); facts naming a counterparty or carrying a phone number held and their earlier versions retired; the owed refresh set on deletion and cleared only after Olo's refreshes completed |
| Superseded interpretations | A legacy provider-record document and an untracked outcome document under a derived identifier (found by reconciliation) deleted with the observations citing them; neither recallable |
| Exact path | 48 of 48 known-answer questions (100%); all 79 timeline originals verified |
| Semantic path | Miss rate 0%, a floor only: each recall returned nearly the whole scope (about 33 of 35 units per counterparty). Target outside the top three: 26.8% (counterparty), 27.3% (business) |
| Retired text in mental models (corrected after Neon's re-audit) | In **both** runs, after Olo's owed refresh had completed, `olo-owner-responses` still carried the retired, non-identifying owner policy: verbatim in run 1, paraphrased twice in run 2 ("repeat-customer class priority"). The first report said run 2 found none; that was a false negative of a literal substring scan. Cause, from the server's `based_on`: the model refreshed from the other model's pre-deletion text (`mental-models: ["olo-business-operations"]`, no memories or observations), because Olo omitted Hindsight's `exclude_mental_models` trigger option. Corrected in the final remediation; see the next section |
| Attribution of sent emails (corrected in the final remediation) | Facts from emails the business sent were attributed by the model to the counterparty (an observation that the counterparty "will send" what the business promised). The signal document's context named the counterparty and "Email sent" but not who sent it; it now states sender and recipient (next section) |

### Verified by running: X1 final remediation, real model

After Neon's re-audit: both business mental models carry Hindsight 1.2.1's `exclude_mental_models` trigger option (with `refresh_after_consolidation`), and an email's retain context states its sender and recipient from the signal's direction. Three independent runs with `deepseek-flash` on 2026-12-12, synthetic data, the same corpus, owner-authorised $5 cap; actual spend $0.763 (2,004,170 input and 134,593 output tokens). Evidence: `docs/olo/x1/HINDSIGHT_PROBE_REAL_MODEL_R2.md` and its JSON (complete settled model text and attribution dumps).

| Property | Observed (all three runs) |
| --- | --- |
| Update of an existing definition | Each run first created both models with the earlier trigger (`exclude_mental_models` false); the stage corrected both, read back `exclude_mental_models: true`, `refresh_after_consolidation: true` |
| No cross-reading | 29 generations observed (consolidation-triggered and Olo's owed refreshes): `based_on` cited 0 mental models in every one, and 9–19 facts and 9–24 observations |
| Retired text | After the owed refresh settled, no trace of the retired policies in either model's complete text (read in full, paraphrases included), any business observation or memory unit, or 144 business recalls per run; weekend references trace only to the enforced configuration and a rejected weekend move |
| Durable refresh | Set by the deleting run; cleared only after Olo's refreshes completed and both models reported newer content (the second condition was withdrawn by A36) |
| Privacy and superseded interpretations | Isolation checks: 0 findings. Legacy provider-record and orphan outcome documents deleted with their citing observations (to 0), not recallable |
| Attribution | 0 misattributions among every fact and observation from the 46 emails, in each run; the three earlier errors now read e.g. "The business quoted Dmitri Volkov $1,450…" and "The business will send a taster voucher to Alice Archer." Earlier evidence kept only samples, so a full before/after count is not available |
| Exact path | 48 of 48 in each run |

### Verified by running: X1 technical remediation, real model

After Neon's second audit and Fable's four decisions. Two runs with `deepseek-flash` on 2026-12-13, synthetic data, the remainder of the owner's original $5 budget: the pre-remediation deployment (`4112d85c8c`) built and projected, then upgraded in place to the remediation on the same disposable Hindsight 1.2.1. Spend $0.711 at Olo's budget prices ($0.14 billed by DeepSeek). Evidence: `docs/olo/x1/HINDSIGHT_PROBE_REMEDIATION.md`.

| Property | Observed (both runs) |
| --- | --- |
| Canonical signal identity on upgrade | 27 stored references rewritten, 0 unresolved; every `sig:<external id>` and `:assigned` document retired with its memory units and the observations citing it; the server holds exactly the desired documents |
| Ended marker | The previous counterparty's `ledger:<id>:v<n>:ended` names nothing of the incoming side and opens as its own original; the incoming handle is refused in its scope; its recall returns nothing of the incoming side |
| Mental-model definition update | Runs no model (Hindsight 1.2.1 PATCH is a synchronous write): spend, operations and last refresh unchanged |
| Mental-model operations | Creates and refreshes recorded with the server's ids; a lost reply adopted and counted as the request it was (run 1 found a repeated refresh after a lost reply; corrected, run 2 confirmed) |
| Business-total budget | Each bank under the budget and together over it: neither submits; a stop cancels work in flight on both banks |
| Fencing | A holder paused past its lease makes no request after the successor takes it; nothing is resubmitted |

### Verified by reading and running: X2 participants, real Hindsight

The isolation verification of the X2 participants candidate (`f3fa3b9e8e`) against a disposable Hindsight 1.2.1 on 2026-12-15, synthetic data, one real-model run with `deepseek-flash` ($0.087). Evidence: `docs/olo/x2/HINDSIGHT_ISOLATION_REAL.md`.

| Property | Observed |
| --- | --- |
| Participant copies, isolation, growth, historical provider records, the business bank | Passed with the real model: no participant's hidden recipients, attendance or markers in another's documents, facts, observations or recall, with positive controls |
| Replacement | **Failed.** A display-name correction changed only the retain context of a counterparty's documents. After the new renderings were confirmed, facts and observations of the earlier rendering remained, and Olo's recall returned them |
| Hindsight 1.2.1 delta retain | A retain over an existing document keeps the facts, entities and links of every chunk whose text is unchanged; only tags and metadata follow the new rendering. The chunk hash covers text only. Verified by reading its source (`engine/retain/orchestrator.py`, `_try_delta_retain`) and by the real-model run |

This qualifies the X1 observations above that re-retaining a document id replaces it in place: its content, tags and metadata are replaced, but facts extracted from unchanged text are kept. The replacement remediation (section 5, Replacement) is verified by deterministic tests against a double with that delta-retain behaviour. Its live verification is pending, and so is each of these paths, which follow the same mechanism but were not probed:

- a change of tags or entities under an unchanged document id, such as an unlinked document becoming a contact's;
- observations citing facts from several documents, after one of them is deleted;
- the X1.1 email attribution upgrade on a bank that held the earlier rendering.

### Verified by reading and running: X2 asynchronous operations

Fable's asynchronous-operation decision (section 5, Unsettled operations), after both reviews of the replacement candidate found that a retain cancelled on timeout, or one whose reply was lost, kept writing beside a replacement. Hindsight 1.2.1's source was read at v1.2.1. The scenarios ran on 2026-12-15 against a disposable Hindsight 1.2.1. They were driven through Olo's projection stage and Olo's supervisor, with a loopback stub model that holds its answers (no model spend). Evidence: `docs/olo/x2/HINDSIGHT_ASYNC_REAL.md`.

Read in Hindsight 1.2.1's source:

| Finding | Where |
| --- | --- |
| A cancellation flips the operation's row; the worker notices at its next checkpoint and finishes what it is on | `cancel_operation`, `_check_op_alive` |
| A cancelled operation gives no completion signal: every later status write is guarded against overwriting it | the worker's terminal status writes |
| On start-up a worker resets its own processing operations to pending and runs them again; a cancelled one is never claimed again | `_reclaim_own_processing_tasks`, `_execute_task` |
| The retain operation id is supplied by the caller | `submit_async_retain` |
| That id names a parent row that only aggregates the child operations doing the work. Cancelling the parent cancels none of them: they run on and, after a restart, run again | `submit_async_retain`, `cancel_operation`, `_maybe_update_parent_operation` |
| A mental-model refresh has no checkpoint and writes its content unconditionally. Once one is cancelled, the server's per-model ordering no longer holds a newer one back | `_handle_refresh_mental_model`, `key_serialization_sql` |
| A retain's 'failed' is written after its unfinished sub-batches are cancelled and waited for at most 30 seconds; one that outlives the wait is only logged | `_SUBBATCH_CANCEL_SETTLE_SECONDS` |
| An observation is written after its cited facts are re-read, keeping those that still exist | `consolidator.py` |
| An unknown operation id is answered with status `not_found`; an operation's rows commit before the reply | `get_operation_status`, `submit_async_retain` |
| A worker is named by its host name unless configured otherwise | `WorkerPoller` |

Verified by running, through Olo's paths:

| Property | Observed |
| --- | --- |
| A retain cancelled mid-extraction | Olo cancels the parent and its child; the document's facts appear after the acknowledgment, and both rows stay cancelled. With only the parent cancelled, the child completes |
| A changed rendering while a cancelled retain is outstanding | Neither deleted nor retained (the server's fact ids unchanged, no new retain); not confirmed, so recall admits nothing of it; health names it and the restart that releases it. A new Olo process finds it still waiting |
| A Hindsight restart by Olo's supervisor | The retain Olo cancelled mid-extraction never runs again; one it did not cancel runs again and Olo confirms it; one whose parent alone was cancelled runs again. Olo then replaces the waiting document: deleted, confirmed absent, retained with one extraction and no surviving fact id |
| A lost retain reply | Tracked as submitted, polled to completed, confirmed. A request that never arrived is not settled in its own run; "not found" in a later run settles it lost, and it is retried |
| A budget stop with a retain in flight | Not cancelled; it completes and is confirmed; nothing new is submitted |
| A retirement with a cancelled retain outstanding | Deleted at once and held open; the late write lands and the next run waits; after the restart the document is deleted again, confirmed absent, and the retirement made final. In the business bank the owed mental-model refresh is not requested while the retirement is open, and is requested and settled once it is final |
| A mental-model refresh cancelled on timeout | It still writes. Directly on the server, a cancelled refresh finishing after a newer one overwrote the newer content. Olo requests no other refresh while one is unsettled, and requests the owed refresh after a restart |
| A consolidation cancelled on timeout | Its observations are written after the acknowledgment; Olo triggers no other until a restart, then does |

Fable's three server assumptions:

| Assumption | Status |
| --- | --- |
| One supervised writer, and restart evidence | Established for this deployment shape. The server is one `hindsight-api` process with its worker in-process and no child process; it alone holds the port and the database's connections, and none remain once Olo's supervisor stops it. A supervised restart terminated the earlier process before a new one answered healthy. Olo's evidence is the supervisor's own record, read by the order of its rows (section 5, A37–A43), which replaces the comparison of times first recorded here. Not established by anything Olo reads: that no other Hindsight process shares the database or the host's worker name; the deployment must run one `hindsight-api` with its worker in-process |
| A worker's terminal status means the operation writes nothing more | Holds for 'completed', written after every write of the operation. Refuted for a retain's 'failed' (see the bounded wait above): Olo settles a retain the worker reported failed only on restart evidence, as it does a cancelled one |
| An operation unknown on a later poll was never accepted | Established, with the source's condition: the rows commit before the reply, and a request dropped by its client is dropped only while still queued for admission. Terminal rows are pruned only when operation retention is configured, which is off by default and in Olo's template |

Olo applies section 5 at the level Hindsight works. It cancels a retain by cancelling the parent and every child not yet terminal. It settles a retain the worker reported failed only as it settles a cancelled one. It neither requests nor settles a mental-model refresh while another model request of that bank may still write. As recorded at this candidate, a budget stop still cancelled consolidations and mental-model requests in flight; since the derived-memory ruling (below) a budget stop cancels nothing, and an overdue consolidation or refresh is reported, not cancelled. The X1 technical remediation's record above, that a budget stop cancels work in flight, no longer holds.

Unresolved at this candidate, and since decided:

- **Derived citations are incomplete (F1–F3; decided by the derived-memory ruling, below).** F1: incomplete attribution happens two ways. Concurrently, a fact deleted while a consolidation over it is in flight is dropped from the citations and the text stays (demonstrated here: a replaced document's wording remained, citing only a surviving document's fact). Without concurrency, one model call reads up to eight facts and the observations recalled for them, but cites only one. F2: holding deletions behind consolidations is neither sufficient nor necessary; the claim first recorded here, that it would close the gap, is withdrawn. F3: contamination is confined to an observation scope: one counterparty (its monthly observations included) in the counterparty bank, the whole business bank.
- **Restart dependence.** Narrowed by the derived-memory ruling to retains: a retain cancelled on timeout or reported failed holds what it names until Olo's supervisor restarts Hindsight or the host restarts (section 5, A39 and A42). Consolidations and refreshes are no longer cancelled; one cancelled before that ruling still waits on a restart. Olo starts no restart (the owner's choice; see Outstanding decisions). For a server not run by Olo's supervisor only a host restart settles anything, and only once the supervisor has recorded something under the new boot.
- **Cancelling a refresh in progress stops nothing** (no checkpoint). Closed: Olo no longer cancels a refresh, at a budget stop or on timeout.
- **An intermittent cancellation miss.** In two runs before the evidence run, Olo's first timeout cancellation did not reach a held retain. Olo kept the retain tracked as in flight, so nothing was replaced or retired beside it, and the retain settled when it completed. The cause was not captured. The probe now logs every cancellation request; in the evidence run all succeeded.

### Verified by reading and running: X2 derived memory invalidation

Fable's combined ruling on derived memory and asynchronous operations (section 5, Only the current authoritative form is recalled, Derived invalidation and Unsettled operations; section 10, X1), approved by the product owner with three costs accepted: learned memory is lost for a while after a correction, the budget may be overshot by more, and failed or timed-out retains are released only by a manual restart. Hindsight 1.2.1's source was read at v1.2.1. Evidence: `docs/olo/x2/HINDSIGHT_DERIVED_REAL.md`.

Findings:

- **F1. A derived item's citations can be incomplete, in two ways.** Concurrently: a fact deleted while a consolidation's model call over it is in flight is dropped from the citations of the observation written from it, and the text stays (`_filter_live_source_memories`; demonstrated in the asynchronous-operation run above). Without any concurrency: one consolidation call reads up to eight facts and the observations recalled for them, and an observation it writes cites only the fact whose answer produced it.
- **F2.** Holding deletions behind consolidations is therefore neither sufficient (F1 needs no concurrency) nor necessary (clearing by scope covers both ways).
- **F3. Contamination stays within one observation scope.** Facts of different scopes never share a model call. In the counterparty bank a scope is one counterparty (`ent:<contact>`, its monthly observations included); in the business bank it is the whole bank.
- **F4. Unlinked prose is never consolidated.** Only verified-counterparty prose carries `olo:prose`, and Olo requests consolidation only for that tag (and, in the business bank, for the business tag).
- **F5. A completed consolidation may have a successor.** A consolidation that reaches its round limit (`HINDSIGHT_API_CONSOLIDATION_MAX_MEMORIES_PER_ROUND`, 100 memories by default) queues another under an id Olo is not told, before the first reports completed (`consolidator.py`).

Read in Hindsight 1.2.1's source:

| Finding | Where |
| --- | --- |
| The bank-wide clear deletes every observation and requeues every source memory; the per-memory clear deletes the observations derived from one memory and requeues it, and starts a consolidation only if the bank's automatic consolidation is on (Olo prepares its banks with it off) | `clear_observations`, `clear_observations_for_memory` |
| A consolidation's wall-clock limit (`HINDSIGHT_API_CONSOLIDATION_WALL_TIMEOUT`, 7,200 s by default) counts time without progress: each committed batch restarts it. A refresh's (`HINDSIGHT_API_REFLECT_WALL_TIMEOUT`, 300 s) excludes time queued for a model permit. When either fires, the worker cancels the task and records it failed; a limit of 0 disables it | `worker/poller.py`: `_WALL_CEILINGS`, `_run_executor` |
| Reflect also bounds itself by the same limit and raises before any content is written | `memory_engine.py`, reflect |
| Hindsight loads the nearest `.env` from its working directory upward, over its process environment | `load_dotenv_for_entrypoint` |

Verified by running, through Olo's paths, against a disposable Hindsight 1.2.1 with a loopback stub model that holds its answers (no model spend; `docs/olo/x2/HINDSIGHT_DERIVED_REAL.md`):

| Property | Observed |
| --- | --- |
| The server's own time limits (item 9; ruling A2 rests on it) | With 40-second limits, a stalled consolidation and a stalled refresh were each ended failed by the server, about 40 s after they stalled. Olo reported them overdue and cancelled nothing. Released afterwards, neither wrote anything. Olo then settled both without a restart |
| F1 without concurrency | An observation worded from one document came to cite another document's fact when a later consolidation recalled it, in the counterparty and the business bank alike |
| Replacement and retirement (item 1) | Learned memory of the scope was withheld from the moment olo.db changed. The scope was cleared (per memory for a counterparty, bank-wide in the business bank), confirmed empty and consolidated again, and no observation with the old wording remained. Another counterparty's observations were untouched |
| A deletion while a consolidation runs, and a successor (items 2, 4) | The deletion was sent at once. The clear waited for the consolidation, and for a successor the server queued after Olo's own consolidation completed; the scope's learned memory was never admitted meanwhile |
| Interruption, attempts, refresh order, budget stop (items 5 to 8) | Debts survived a crash before the deletion, a refused clear and Olo restarts. A clear reset the consolidation attempts. A refresh over earlier content finished before Olo's post-clear refresh. A budget stop cancelled and submitted nothing, and both running operations settled without a restart |
| Supervisor and upgrade (item 10); scoped consolidation (item 11) | Each invalid setting refused a start and a restart, and nothing was spawned. The upgrade owed one bank-wide clear per bank, withheld learned memory before the migration ran, and cleared both banks. Unlinked prose was never consolidated, and every consolidation Olo requested was scoped |

Unresolved: in one asynchronous-probe run, the refresh owed after a retirement did not settle within 180 seconds. With the same sequence run again, it settled within two stage runs, and the cause was not captured. The same check failed twice more on `e6e7858122`, each time matched to a step back of the server host's clock between the request and the refresh. That defect is corrected (A36), and the probe now makes the clock step back at that point in every run. The first run's cause is not proved to be the same.

Olo's supervisor refuses to start or restart Hindsight unless its effective configuration has `HINDSIGHT_API_WORKERS` unset or 1, `HINDSIGHT_API_OPERATION_RETENTION_DAYS` unset or 0, and `HINDSIGHT_API_CONSOLIDATION_WALL_TIMEOUT` and `HINDSIGHT_API_REFLECT_WALL_TIMEOUT` each unset or above 0 (ruling A5). That another Hindsight server does not share the database remains a stated deployment assumption: nothing Olo reads can detect it.

### X2 Stage 1 acceptance

X2 Stage 1 accepted at b333846c40 (code aef4b0cc34). Check 4b (an observation citing several documents, one of them replaced) is accepted on deterministic tests and on real Hindsight with a stub model. Its real-model precondition was not exercised in two authorized runs: before the replacement, no observation cited several documents including one to be replaced. Both runs remain recorded as INCOMPLETE. The property rests on scope invalidation, which does not depend on an observation's citations.

Acceptance is a recorded decision, not a PASS: 4b stays NOT_EXERCISED and both real-model isolation runs stay INCOMPLETE (`docs/olo/x2/REAL_MODEL_FINAL_b333846c40.md`, `docs/olo/x2/REAL_MODEL_4B_REFERRAL_b333846c40.md`). Fable's final disposition, accepted by the product owner: `docs/olo/x2/ACCEPTANCE_X2_STAGE1.md`.

Carried forward, not blocking (Fable):

- Automatic Hindsight restart is still your open decision. Until then, a changed document whose retain failed or was cancelled waits for a manual restart, and that can hold the whole bank's consolidation.
- Recall's commitment setting must be passed by the first production code that calls recall_counterparty. Nothing in production calls it yet.
- Metadata and content copies that are both still wanted are left for Stage 2 canonicalization.
- Production Hindsight stopped when WSL went idle and came back only when something started WSL. This is a hosting issue, not a Stage 1 defect, but it should be fixed before anything relies on Hindsight being continuously available.
- The known limitations already recorded in section 11 stand.

### Verified by running: X2 Stage 2 canonicalization

Fable's canonicalization rulings R1–R16 (section 6, One event, one signal, Participants and Processed once; section 5, One representation), built in `olo/canonical.py`. Each case of Fable's required verification inventory that does not depend on discovery was run through Olo's own paths, with synthetic data and in-process doubles (`tests/olo/test_x2_canonical.py`):

| Case | Observed |
| --- | --- |
| Every arrival order (together, metadata first, content first, either alone), with repeats | One canonical signal, one timeline entry and one projected representation; a repeat of either record changes nothing |
| Metadata decided, then content | Reconsideration owed once, as a representation upgrade; decisions are appended, never overwritten. Content arriving during a judgement discards its result |
| Two mailboxes, the same message ID in both | Two canonical signals; the metadata-only mailbox decides on metadata and never waits; another mailbox's content supersedes nothing |
| Each row of R9, and an address transferred between arrivals | A settled entry stands; a later contested address stays unsettled; an operator's decision applies to the whole message, with one question per address; conflicts settled before canonicalization both stand and are counted; a later holder gains no older message |
| A Bcc recipient only in content | They gain their own entry and copy; no other participant's timeline, exact read of either handle, projected text or recall names them |
| A contested address in the first record, the second, and both | Ambiguous with one question when neither record was settled (no contact created); never ambiguous once either was |
| Unreadable content; later readability | The metadata stays projected and health names it; readability retires the metadata through the superseded path, whatever its identity, once; the switch is one-way; existing duplicates retire in one pass, each scope cleared once |
| Records disagreeing on direction | Counterparty-authored, counted in health |
| A crash at each step; a failed switch | One canonical signal and the combined participants after recovery; the switch is made on the next run |

Carried to discovery (no placeholder discovery was built): at most one work item per arrival order, the work-item effects of reconsideration, and the business-side promise check on an upgrade (Carry-forwards, X2).

### X2 Stage 2, increment 1 acceptance

X2 Stage 2, increment 1 (canonicalization) accepted with implementation a760bb40fc, recorded at a2feb72147, which adds only a verification record. Technical Neon and Architectural Neon both passed a760bb40fc. Fable found it aligned with rulings R1–R16 and ready to accept with no code change. Fable also accepted two implementation choices beyond the rulings' text:
- nothing acts on a switch to content until the switch is recorded; if recording fails, projection waits and the run is degraded;
- no decision is made while either record's identity is pending, or while switched content is unreadable.

Verdicts, Fable's disposition and evidence: `docs/olo/x2/ACCEPTANCE_X2_STAGE2_INC1.md`.

Discovery starts from this acceptance and inherits eight obligations. None is a defect in this increment, because nothing yet depends on them (Fable):

1. Every arrival order gives at most one work item.
2. On a representation upgrade, a dismissed message is judged again. An opened one keeps its work item at a new version.
3. An upgraded business-side message gets one promise check, with no duplicate promise.
4. Discovery judges on `basis()` and writes through `record_decision()` in the same transaction as the work effect. A refused write means judge again.
5. Every wait must be able to end.
   - Metadata stored before a mailbox provided content waits indefinitely if no backfill reaches it. Health shows the wait.
   - Discovery cannot meet "100% of canonical signals receive a recorded decision" until such a message has its content or recorded evidence that it is unavailable.
   - This is settled together with the backfill decision (Outstanding decisions).
6. A signal whose identity settlement failed is never reported as owing a decision. Discovery must recover it or count it as undecided, never as complete.
7. `outside_parties` counts one record's addresses, which is enough for its present Calendar-only use. Before discovery or X3 restricts email context with it, it must count the combined message, or an unknown Bcc address found only in content could be missed.
8. Work items, reasons and handoffs scoped to one participant must not reveal a Bcc recipient, or say that one caused a restriction.

Whether backfilled mail may open work remains an open product-owner decision.

### Verified by running: X2 work items and candidate gathering

Fable's work-item identity and multi-participant isolation rulings (W1–W8, M1–M8) and their follow-ups (S1–S3, E1–E7, K1–K5), section 6, built in `olo/discovery/`: audience kinds and reach (`audience`), the work-item store (`items`), candidate gathering (`candidates`), atomic effects (`effects`) and the typed passes (`passes`). Jev, triage, the commitment writer, the clock and preparation are not built; the judge and the statement writer are typed protocols. Each case was run through Olo's own paths, with messages settled by the worker on synthetic data and deterministic typed judge doubles that record every request (`tests/olo/test_x2_discovery.py`):

| Case | Observed |
| --- | --- |
| Every arrival order, with retries | One item; a later record keeps it at a new version |
| A second opening of one signal, before and after a merge | Refused by the database |
| A crash at each write of an effect | The whole effect or none; the retry writes it |
| A candidate changing or appearing while judged; two signals on one matter judged together | Discarded and judged again; one item |
| One message concerning two items | Both versions increase, both waiting proposals are superseded, one answers |
| An upgrade against open, awaiting-approval, done, dismissed and merged items | No second item; finished items reopened, only they; a merged item's signal goes to the survivor |
| Merge chains, merging a merged item, unequal audiences, a proposal on a merged item | The chain resolves; the rest refused or unusable |
| One email in two mailboxes | Two canonical signals, one item |
| Private markers in Alice's and Bob's facts, threads and items; the shared pass echoing everything it sees | No request holds both; neither reaches the shared request or the stored statement and reason |
| Each row of the reach table; the Alice-and-Bob examples both ways; a business message | As M3 and S3; sharing only a thread makes no candidate |
| A private cancellation | The shared item is handed off with the neutral reason; nothing in it says why; the operator sees the link |
| A known and a content-only Bcc recipient; several Bcc recipients and no visible one | Neither is named in the shared request or the statement; each one's own item is informed in their own pass; a hidden item can only be handed off |
| A private match | Jev may not dismiss, and the shared pass is told only that |
| Calendar attendees | The shared request names neither to the other |
| Selection: one request in the author's view; "equally applicable" over any order; a failed or invalid answer; a business message matching separate items; a merge first | Nothing private to another party; the same choice every time; nothing written; both informed, no request holds both; the survivor answers |
| Expansion: an upgrade finds Bob; a failure before restatement; settling an unknown address | Blocked with no statement or reason, older versions unreadable to Bob, the rewrite sees only signals shared by both; stays blocked and a signal needing it waits; earlier versions stay readable |
| Audience kinds: notices from one automated sender; every pairing of none, undetermined and hidden; two ambiguous messages in one thread; a Bcc to Bob and Carol | Candidates only through a thread, still judged; all refused but linked nones; separate until settled, then they may merge; each informed without the other named |

Carried forward, not demonstrable before their milestone: W8 due signals (the clock); M6 recipients, E5 sessions and transcripts, and markers in rejection comments and proposals (X3); E6 work items in timelines and memory (when items are projected); M5's handoff of an item whose withheld signal still needs a response (preparation decides what needs one, X3); and the operator's single view of an undetermined item with its identity question (K3). Same-matter quality belongs to the labelled evaluation.

### Verified by running: X2 work items remediation

Both independent reviews of `c45d7d9c12` failed it. Their established defects were reproduced on `c45d7d9c12` and corrected, and Fable's two further rulings were built: linked provider records with no counterparty (P1–P5, replacing the implementation's choice to show none) and K3 matching in the identifying decision (T1–T6). Linked records are read through two neutral provider-record functions (`olo.ledger.held_state`, `olo.ledger.newest_revision`, with Calendar's reader behind the latter). Each case was run through Olo's own paths on synthetic data: messages settled by the worker, calendar events and invitations through the real adapters against the fake Google server, deterministic typed judge doubles recording every request (`tests/olo/test_x2_discovery_remediation.py`):

| Case | Observed |
| --- | --- |
| A survivor restated after its absorbed item's signal names Bob | The restatement request holds that signal; on `c45d7d9c12` it held none |
| A notice in an absorbed item's thread; an address identified on the absorbed item only | Linked to the survivor and its candidate; the survivor's early versions readable by that contact |
| An upgrade naming Bob in Bcc and concerning a joint item | Bob's own item informed in his own pass, the joint item stopped with the neutral reason, the answering item kept; on `c45d7d9c12` no pass ran |
| An upgrade whose body shows an earlier equal-audience matter | Selection merges the two; the earlier survives and answers |
| Jev dismissing a finished item's signal; a malformed answer of every field shape; a chain, repeat or reversal of merges | No answer, nothing written, retried; the merges written once. On `c45d7d9c12` these were accepted or crashed |
| A message whose other record's identity failed | No audience and no decision |
| A handoff-only item asked to prepare; relative days across midnight | Refused; business calendar days |
| A held record whose highest version is another counterparty's late revision | Its holder's current state only; on `c45d7d9c12` the other counterparty's slot |
| An event with Alice and Bob; an attendee-only revision replacing Bob with Carol | Stated to Alice and Bob with status and time only; then absent from contexts serving Bob, stated to Alice and Carol |
| An email to Alice and Bob linking Alice's own event, or Alice and Carol's | Neither stated, nothing about them; Alice's own email states her event in her context |
| Notices, and ambiguous or hidden messages, linking records | A notice sees only a record with no outside party; the others see none |
| Several parties, then Alice, then two others; a change of counterparty with no state since | Only the state recorded since the last change; otherwise omitted |
| A late, unprocessed, ambiguous, failed, unreadable or deleted newest revision | The late one ignored; each of the others withholds the record |
| Two notices linked only through a withheld record | Candidates of each other; no request holds the record |
| An ambiguous message settling beside Alice's item, with either opened first | Merged in that decision; the earlier survives, blocked only if it is the identified item, then restated from both items' signals |
| A different-audience match; no match; several equal matches; a shared item | Informed; alone and restated; selection names the one merged; stopped safely |
| A finished item merging with an unfinished one; a safe stop or a private-reason handoff on the absorbed item; an identity handoff | Unfinished; the handoff stands with only the neutral reason; ends on identification |
| Hidden to parties by the message's other record; Bcc recipients reduced to one by an own address; undetermined to none with and without a link | Merged or informed as T3; the kind change alone makes the decision owed (T6); none merges only through a link |
| A judge failure, a crash at each write, a blocked candidate, a concurrent change to the identified item | Nothing written and the decision still owed; the retry succeeds |
| A signal arriving before restatement; the old statement | Waits, then joins without a duplicate; in no request |

`tests/olo/test_x2_discovery.py` changed in one test: two settled ambiguous messages now merge in the second message's own decision (T1), where a third message was needed before.

Carried forward, not demonstrable before their milestone: as for X2 work items above; the integrated discovery run schedules signals by `decision_owed`, restates blocked items and retries waiting signals; P2's newest revision is read for Calendar only, the one record type built.

### Verified by running: X2 work items hardening

The independent verification of `e6b08f56ad` passed it with one note: a newest revision the ledger refused still showed the record. That note and three further defects were each reproduced on `e6b08f56ad` and corrected, through Olo's own paths on synthetic data (`tests/olo/test_x2_discovery_hardening.py`):

| Case | Observed |
| --- | --- |
| An event with Alice and Bob whose newest revision the ledger refused (`ledger_invalid`) | The record withheld; on `e6b08f56ad` its earlier state was stated |
| An own address learned while a hidden message is judged: its audience becomes Bob alone, nothing else changed | Stale, nothing written; judged again, Bob's item answers it. On `e6b08f56ad` the judgement for the earlier audience was written |
| A revision replacing Bob with Carol while an email linking the event to Alice and Bob is judged | Stale, nothing written; judged again, the record is not shown. On `e6b08f56ad` the judgement that showed it was written |
| An undetermined item's message settled while it waits for its content switch | No decision owed until the wait ends; on `e6b08f56ad` T6 reported one |
| A finished item reopened while selection merges two other items with each other | The decision is "reopened"; on `e6b08f56ad` "kept" |

### X2 Stage 2, increment 2 acceptance

X2 Stage 2, increment 2 (work items and candidate gathering) accepted with implementation 8e82474d46, recorded by a documentation-only commit on it. Both Neon reviews, the technical and the architectural, passed 8e82474d46. An earlier technical review passed e6b08f56ad with one note, N1, which 8e82474d46 corrects. Fable found it aligned with the approved rulings (W1–W8, M1–M8, S1–S3, E1–E7, K1–K5, P1–P5, T1–T6) and ready to accept with no code change. The full Linux suite on 8e82474d46, run from a checkout verified at that exact commit, passed 2,888 tests with 0 failed and 2 skipped.

Fable also accepted six implementation choices beyond the rulings' text:
- P3 applies to every record;
- a Calendar deletion stub and a revision the ledger refused withhold the record;
- an attendee-only revision is linked through the provider stage's own outcome;
- on reconsideration, selection decides only merges;
- only a safe stop's neutral reason crosses to a merge survivor;
- the stale check covers the audience and what each request was shown.

E3's wording is corrected (section 6): expansion is written by the signal's reconsideration decision, not by settlement's own transaction.

Verdicts, Fable's disposition and evidence: `docs/olo/x2/ACCEPTANCE_X2_STAGE2_INC2.md`.

Three new obligations. None is a defect in this increment, because nothing yet depends on them (Fable):

1. **No preparation while a decision is owed.** The dispatcher does not start a turn for an item, or accept a turn's result, while any signal the item answers has a decision owed.
2. **Merged handoff reasons for the operator.** A survivor may be handed off with an empty reason after a merge. The operator's view shows the absorbed item's reason, so that every handoff reaching a person is reasoned (I13).
3. **One judgement time.** Any caller of `apply()` passes the same time used for gathering, as `discover()` does; otherwise the stale check could reject valid decisions.

Preserved:
- **Clock:** W8.
- **X3:** M6, E5, E2 and E7, M5's handoff of a withheld signal still needing a response, Bcc isolation in handoffs, and proposals keyed by item and version and checked with `usable`.
- **Timelines and memory:** E6.
- **Integrated discovery run:**
  - scheduling by `decision_owed`;
  - retrying waiting and undecided signals;
  - restating blocked items;
  - the promise check on an upgrade;
  - ending every wait for content;
  - counting failed identity settlements as undecided.
- **Operator:** K3's single view.
- **Models:** Jev and triage replacing the typed doubles, with same-matter quality measured on labelled material.
- **Provider neutrality:** only Calendar has a newest-revision reader, and candidate gathering still reads Calendar payload fields when rendering a signal. Both go with the provider-record shape decision (I10, X3).

How a commitment made to several participants is recorded (architect) and whether backfilled mail may open work (product owner) remain open (Outstanding decisions).

### Verified by running: X2 Stage 2 increment 3, model access

Decision B's model-access seam and the Jev client replace discovery's typed doubles behind the accepted `Judge` and `Writer` interfaces. Built in `olo/models/` (the seam `generative`, the `jev` client, the shared `transport`, `usage` ledger and answer `shapes`) and in `olo/discovery/` (`thresholds`, `evidence`, `questions`, `triage` and `deciders`). Every case ran with the real clients over HTTP against loopback endpoints that record each request, on synthetic data settled by the worker (`tests/olo/test_x2_models.py`, `tests/olo/test_x2_model_discovery.py`, `tests/olo/test_x2_dismissal_gate.py`). No paid call was made.

| Property | Observed |
| --- | --- |
| Endpoints and keys | An endpoint off the allowlist, not HTTPS (loopback excepted), with a query or with credentials is refused. A redirect is a refusal; its target receives nothing. The key file must be owner-only and regular; the key travels only in the `Authorization` header and no error message contains it |
| Structured answers | Fields the shape does not name are dropped. A value outside the shape, a missing field, blank or non-JSON content, a non-object, or an answer cut off at the output limit is refused, and its usage is still recorded |
| Failures | A temporary status (429, 500, 502, 503, 529) or a timeout is retried within the call, each attempt accounted; what remains is unavailable. A refusal is final and not retried |
| Budgets | A call whose worst case would pass the day's generative budget, or one more Jev call or its bytes over the day's Jev call or token budget, is refused before anything is sent. Usage is append-only, priced, and estimated when the service reports none |
| Jev pinning | Aliases and unversioned names are refused in configuration; an answer from another model, without a probability, out of range or of the wrong type is refused whole |
| Fable's 12 cases (U1–U7) | Each demonstrated: Jev's "no work" at 0.0, 0.01 and 0.3 with no dismissal threshold writes nothing; triage's "no work" dismisses and the record shows triage, its reason, model and prompt versions, Jev's probability and set "none"; "cannot tell" opens work; failed or malformed triage answers leave the signal undecided, then a retry decides it; with a calibrated set Jev dismisses below its threshold without a triage call, and a probability exactly at it goes to triage; open work or a private match bars Jev, and triage may dismiss; a Jev answer without a probability is refused (from the service: triage decides, the record says "refused"); a volunteered confidence figure is not stored; Jev down, slow or over budget: triage decides and the record says "unavailable"; after a Jev version change the old set permits nothing; a triage-dismissed signal is judged afresh when its content arrives; the promise question follows cases 1 and 2 |
| Request isolation | A participant's Jev and triage requests carry their private candidate; the shared requests do not. No probability any pass received appears in any later request |
| Opening thresholds | Under a provisional set Jev opens work beyond its opening threshold, triage still writing the statement, and never dismisses |
| On `08e97ebb3d` | Jev alone dismissed a signal with no threshold set in force, and no decision recorded its decider (`test_x2_dismissal_gate.py`: both tests fail there, pass here). With the conclusion check removed from `passes`, nine of the new tests fail |

Preflight, 2026-12-17 (documentation read; nothing live, no key read):

- **Jev** (docs.typesafe.ai): `POST /v1/systemone` with a bearer key; answers keyed by question name; `usage.input_tokens` and `output_tokens`. `jev-1.14.0` remains current and is not deprecated. `jev-1.16.0` launched on 2026-12-16 as a long-term model (to at least 2028-12-16), at an introductory $0.021 per million input tokens to 2026-12-31 and $0.042 after; `jev-latest` still names 1.14.0 and `jev-preview` 1.16.0. Limits of 64k per request and 32k per question, unchanged. Rate limits are set per organisation in the console, with no figures published. Whether refused requests are billed is not stated.
- **The generative provider configured for Hindsight**: its chat-completions API offers a JSON-object mode only, with no schema mode, so Olo checks the answer's shape itself; its current model's reasoning is on by default and is set through configuration (`request_options`), never in code. Concurrency, not request rate, is limited. Off-peak prices are half of peak.
- **Credentials**: the generative key file exists (its size only was checked). By the owner's standing rule it is used only in the Hindsight server's environment; using it for the worker's client needs the owner's authorisation. No Jev key location is known, and none was searched for.

Needs live verification or owner access before discovery relies on it: the Jev pin (1.14.0 as specified, or 1.16.0), its rate limits and billing terms (the outstanding console or invoice decision); the generative provider's billing of reasoning tokens; triage's quality on labelled material; and the calibration material that would let any dismissal threshold be approved.

### Verified by running: X2 Stage 2 increment 3 remediation

Both independent reviews of `72ab98fd02` established defects; one passed it with notes, the other failed it on three. Each was reproduced on `72ab98fd02` and corrected, with the real clients over HTTP against loopback endpoints and through discovery on synthetic data (`tests/olo/test_x2_inc3_remediation.py`: 41 tests, 38 of which fail on `72ab98fd02`). These rows correct the increment 3 record above where it differs.

| Defect on `72ab98fd02` | Now |
| --- | --- |
| Configured `request_options` could set the output limit under another name, tools or functions, server-side search, storage or a dearer service tier; only six field names were refused, and the options stayed a mutable mapping after validation | Configuration may set only a checked list of options (`olo.models.generative.OPTIONS`: sampling, a stop sequence, and whether and how hard the model reasons), each with its permitted values. Validated options are frozen. They are checked again as each request is built, and the seam writes its own fields — model, messages, output limit, response format — last |
| A sent attempt that timed out was recorded at no cost; retried attempts made one call in the call count; the budget was checked once per call; Jev's attempts were unbounded; an interrupted call left no record | Every attempt is admitted before it is sent: its worst case is charged in the same statement that checks the day's budget, so retries are checked one by one against what is left. It is then settled by how it ended: the reported usage; the worst case when the service reported none or the outcome is uncertain (no reply, a temporary status); or nothing when the connection failed before any byte was sent. An attempt never settled keeps its worst case. Both clients allow at most five attempts |
| Triage could dismiss with a blank reason (I3) | The reason is required in triage's answer, and a triage dismissal without one is no answer, whichever judge built it |
| Replies were read whole | At most 1 MiB is read; a longer reply is not an answer and its worst case stands |
| A refused, malformed or cut-off reply was recorded as answered | Each attempt is recorded as answered, refused, malformed, truncated, temporary, no reply or not sent (`model_attempts`) |
| A judge could leave a business-side message's promise unanswered | It is no answer: the promise is answered on exactly the messages the business wrote (U7) |
| Same-matter conclusions were not recorded per candidate, and the record did not tell a dismissal from a signal that only informed items | Each candidate's conclusion is recorded with its decider and, for Jev, the threshold it passed, and is checked as the work question is; the record names the decision |
| The owner-only key-file test failed on Windows, where there are no mode bits to check | The mode and link checks are tested on POSIX hosts, where they apply; the protection itself is unchanged |

Needs live verification, beyond the list above: whether the generative provider bills reasoning beyond the output limit. Each attempt's worst case assumes the output limit bounds what is billed. If it does not, the settled usage records what was billed, and the day's budget then stops later attempts.

### Verified by running: the model clients against their providers

Owner-authorised on 2026-12-18: the clients at `72f004ccd1`, unmodified, against the real generative provider and Jev, on synthetic data only, within $2 and 30 HTTP attempts per provider (`docs/olo/x2/LIVE_MODELS_72f004ccd1.md`). Spend: $0.13 billed by the generative provider (account balance $10.70 to $10.57) and about $0.0005 of Jev at list prices; 28 and 24 attempts.

| Property | Observed |
| --- | --- |
| Generative requests | All six triage request kinds were answered first time in the shape asked for, with reasoning disabled. Every option in `OPTIONS` was accepted. An unknown model was refused (HTTP 400) and recorded as `refused` |
| Generative usage | Prompt, completion, cache-hit and cache-miss tokens are reported, and reasoning tokens when the model reasons. The ledger settled each attempt at exactly the reported counts. Charging cache hits at the full input price, and off-peak calls at the peak price, over-estimates, never under-estimates |
| Reasoning | The provider reasons by default. The output limit caps reasoning and answer together: at limits of 64, 300 and 32,768 tokens the reply stopped at the limit with no answer, recorded as `truncated`. Reasoning tokens are counted in the completion tokens and billed as output: 213,950 reasoning tokens moved the balance by the $0.13 they cost at the output price. So an attempt's admitted worst case bounds what it is billed, and the question above is closed. The worker's configuration must disable reasoning or give a limit that covers it |
| Jev versions | `jev-1.14.0` and `jev-1.16.0` accept the same requests, echo their version, and report identical token counts for identical requests. `jev-latest` answers as 1.14.0 and `jev-preview` as 1.16.0; an unknown version is refused. Latency is about 0.1 s |
| Jev answers | On seven synthetic cases 1.16.0 was more decisive: no-work answers of 0.00–0.02 against 0.03–0.21, and a no-promise message 0.03 against 0.50. One same-matter answer moved toward the middle (0.27 to 0.56). This is not calibration material. The pin stays `jev-1.14.0`; whether to move it is an outstanding decision |
| Balances | Generative: $10.57, read from the provider's balance endpoint, which updates within minutes at a resolution of $0.01. Jev: no balance or usage endpoint exists; the console only |

The verification records in this section keep the Jev version they ran on and the pin in force at their date. The governing pin is `jev-1.16.0` (section 6, Jev), adopted by the product owner after this run (Outstanding decisions).

### Verified by running: X2 commitment writing

Fable's rulings C1–C20.7 (section 5, Commitments; section 6, The commitment writer), built in `olo/promises/` over the store in `olo/memory/business_commitments.py`. Synthetic messages were ingested and settled by the worker and decided through discovery. The writer was a typed double that records every request (`tests/olo/test_x2_promises.py`, `tests/olo/test_x2_promise_support.py`, `tests/olo/test_x2_promise_authority.py`), or the real one over a loopback endpoint (`tests/olo/test_x2_promise_models.py`). No model was paid for.

| Property | Observed |
| --- | --- |
| Fable's 46 cases | Each demonstrated; the test that shows each is named in the verification record. The clock's own firing came with increment 6: here, cases 17 and 41 verify which commitments it may fire for, and under which identity |
| C19.6's nine cases | Each demonstrated. After every writer test, the state of every commitment worked out again from the outcomes and their assertions alone equals its current version, or an assertion on it is unsupported and it is withheld |
| C20's twelve cases (56–67) | Each demonstrated, with recall asked of a server that still holds the documents: from the moment a disagreeing record is stored until the last replay settles, recall gives neither the commitment nor anything learned about the counterparty. Also on a real Hindsight with the stub model (probe 10) |
| Neon's finding on `9980fd3485` | F1 reproduced on that commit in its three windows and corrected: after the record is stored, after discovery decides, and when an earlier message is judged again |
| Neon's findings on `5155abecda` | B1 (four scenarios), B2, B3, N1 and N2 each reproduced on that commit and corrected: a change to what a message supports replays the later messages though the current state is unchanged; a party who left holds the later messages back until that is settled; a visible party's blind-copied address is in no shared request; a promisee of a message no longer the business's is not counted; every ISO form of a day is due by its end |
| Isolation | A person's matching request holds only their own commitments, on the wire as well; an extraction request names the visible parties by reference and no one else; no text leaves a matching pass; once a person is no longer on a message, the scoped reader does not open it from a retracted commitment |
| Arrival order | A five-message conversation with two people ends in the same commitments in all 120 arrival orders, whether each message is settled as it arrives or all at the end |
| Atomicity | The process stopped at every write of a late message's outcome, of the replay it causes, and of an invalidation with its replays, leaves nothing; the retry leaves what an uninterrupted run leaves |
| Memory | An unsettled commitment's document is neither deleted nor rewritten, and is not recalled; it is projected again in its settled form. A retracted one's document is retired |
| Upgrade | An X1 database's commitment versions are kept unchanged when their table is rebuilt to admit `retracted` |

Read from the rulings where they left a choice:

- **A writer that nothing called for is recorded as an outcome.** C19 replays later signals that already have one. A message judged to make no promise, while nothing was open, has had no run; without a record, a promise it kept that arrived late would stay open (case 33).
- **A record made in place of a promise not yet received** ends retracted on the replay (C7), though later messages may still assert something of it, since nothing that stands made it (C19.6c).
- **A repeat asserts nothing** (confirmed by Fable with C20). It makes, changes, keeps and takes back nothing, and C19.6a names no effect for it. A restatement that changes the text or due time is a change, and does assert. If the promise a message repeated is retracted, its replay finds the promise unclaimed and records it as a new commitment, with a new identifier: nothing that referred to the retracted one follows it.
- **A retraction names the message that no longer makes the promise** as its source: no standing assertion supports it (C19.6d). C20.6's refusal of a version whose source is unsupported therefore exempts a retraction.
- **An invalidation also settles the replays its signal owes the same counterparties,** in the same outcome.
- **What was learned about a counterparty is withheld as a whole while their commitments are unsettled,** since what Hindsight cites is not proof of what it drew on (section 5, Rules).
- **A commitment recorded directly, without the writer,** has no assertions. The writer neither shows nor changes it, C20's withholding does not reach it, and a direct record never changes one of the writer's. No production path records one directly.
- **A settled association is permanent** (section 6, Participants), so no present path removes a party from a message. C9's rule for a party who leaves is built and was verified by editing the recorded participants. One path reaches it today: a message whose content names only one blind-copied recipient, when its metadata then names a visible one.

### X2 Stage 2, increment 4 acceptance

X2 Stage 2, increment 4 (commitment writing) accepted with implementation `89ef80efcb` and evidence `eddcb422c0`. Both Neon reviews, the architectural and the technical, passed `62ad1981aa`; the technical review also passed `89ef80efcb`, whose only further code corrects L1. Fable found it aligned with C1–C20 and accepted it with no code change, and accepted nine implementation choices. The full Linux suite on `89ef80efcb` passed 3,156 tests with 0 failed and 2 skipped.

Both requests were run against the real generative provider on synthetic messages, with the owner's authorisation (`docs/olo/x2/LIVE_COMMITMENTS_62ad1981aa.md`, `docs/olo/x2/VERIFICATION_L1_89ef80efcb.md`). That run found L1: the model answered `["cannot_tell"]`, a list, for a promise whose recipient the message does not show, and Olo accepted only the word. A list holding only that word is now read as the word (C2); a mixed list is still refused.

**Live integration is verified; the quality of extraction and matching is not measured.** The live counts are not an accuracy rate. Quality is established only by the labelled evaluation.

Three new obligations. None is a defect in this increment (Fable):

1. **Model build.** Each commitment outcome, and each triage decision (extended by the product owner on 2026-12-20), records the build the provider reports for the model that answered (section 6, The commitment writer).
2. **Current commitments only.** A retracted promise found again has a new commitment ID. The clock takes due signals from current commitments only, so nothing follows a retracted one.
3. **No commitment without the writer.** No production path records one directly: it would have no assertions, so C20 could not protect it.

Verdicts, Fable's disposition, evidence, every outstanding obligation and the open decisions: `docs/olo/x2/ACCEPTANCE_X2_STAGE2_INC4.md`.

### Verified by running: the activation boundary and missing information

Fable's rulings A1–A19, under the product policy of 2026-12-20, built in `olo/boundary.py`, `olo/waits/` and `olo/models/answers.py` and through discovery, commitment writing, the timeline, recall and health. Synthetic messages went through the worker, discovery and the writer. Judges and the writer were typed doubles that record every request, or the real clients over loopback endpoints. No model was paid for.

| Property | Observed |
| --- | --- |
| Boundary and clock, cases 68–79, 84, 85 | Each demonstrated (`tests/olo/test_x2_boundary.py`). The same history, all of it before the boundary or none of it, leaves equal commitments, timelines and projected documents |
| Waits, gaps and retries, cases 80–83, 86, 87, 89–92, 94–97, 105–109 | Each demonstrated (`tests/olo/test_x2_waits.py`) |
| Isolation of gaps and reuse of answers, cases 88, 93, 98–104 | Each demonstrated on the requests as sent (`tests/olo/test_x2_gap_isolation.py`). In case 101 the shared request and Bob's are equal, whole, with Alice's gap and without it |
| Model build | Recorded with each triage decision and each extraction and matching, as the provider names it, or empty |
| The clock's firing | Not built in increment 5. Cases 74–79 verify here which commitments it may fire for, under which identity and whether late. That it fires once is shown by increment 6 (the clock and the scheduled pass, below) |
| A22, cases 116–121 | By `tests/olo/test_x2_a22.py`, through the real generative client against a loopback endpoint. "Cannot tell" with an empty or whitespace-only statement is decided in one call and opens work under the neutral statement with triage's reason, the record marking the statement as supplied by rule (116, 117); "work" with an empty statement is refused, nothing is written and the question is asked again, and a judge claiming the rule for any answer but triage's "cannot tell" is refused (118); a statement given is kept (119); a statement field absent or not text is refused (120); a decision stopped before it was written is retried on the identical basis with no further call (121). The live L2 answer, replayed offline through the same path, is refused on `dd9ca4a8d4` and accepted under A22 |
| A23 and A24, cases 122–130 | By `tests/olo/test_x2_a23_a24.py`: synchronisation, backfill and the replay of invitations through the real Gmail adapter over a mailbox double, retries through `tend`, and each test with a clock moving forward and one stepping back at every use (129). A purged message seen again by a sync stores no content, while its metadata record, a party only that names and its mailbox state are recorded (122). Neither do a backfill, a calendar part first read since, a retry, the replay of invitations or an event's stored revision (123). A message first seen since, or known by metadata alone, has its content stored, also when the purge is recorded during its first fetch, and is recovered after a loss (124, 125). With a purge recorded while the source is asked, a second connection looking before every statement of the storing one never finds the copy, nor its words in what a memory document or a model request would be made of; the same reader sees a copy put back with no purge (126). No request made afterwards, document, kept answer or row holds them (127). Whatever the source answered, the wait ends as purged, with no absence or outage counted, and the gap stands (128). A record that disagrees on direction, arriving with the content again, withholds and is invalidated (130) |
| A25, cases 131–139 | By `tests/olo/test_x2_a25.py`, on databases left as an earlier build leaves them. The first start removes the restored copy before anything is fetched (131); no reader is given it afterwards, nor before by a read-only connection (132); one audit entry names the purge and the gap's own reference, and health counts one (133); a second run changes no row (134); content first stored since the purge stays, also where it shares bytes with a purged message or comes to while copies are removed (135). A legacy calendar copy with a new marker stays, and one with the purged marker, with none, or with the purged content under a new marker goes (136); by sync a repeat is withheld, a new revision stored and the earlier one stays purged (137); the record kept has the meeting and the addresses and none of the words (138); the wait is recorded as purged with its absence count unchanged, and the gap stands (139). Case 138 is as A26 has it: the words are withheld from readers, not from the record. Interrupted inside any removal, it leaves that one undone and the earlier ones whole, shows no reader the rest, and is finished by the next start; a second connection looking before every statement sees none of it; two starts at once remove each copy once; and it needs no activation, policy, model or budget. A database written by the published build `a349503707` was upgraded, killed on the way and restarted with a separate process reading throughout (`docs/olo/x2/`, the candidate's record) |
| A26 and A27, cases 140–149 | By `tests/olo/test_x2_a26.py`, each withheld field holding words found nowhere else. The stored records are the same, byte for byte, after a purge and a further sync (140). After it the words are in no model request, no statement made by a judge that repeats all it is shown, no memory document or recall, no timeline, no record opened by handle and none of the operator's status, review or activity output (141–143); with nothing purged the same readers are given every one. A purged event's meeting ID, times and guests with their addresses are read (144); a later message keeps its own subject, and a new revision its own title (145). Each question answered on the earlier view is asked once more and then answered from what was kept, and a purge while a model answers voids the judgement (146). An ordinary calendar part is recorded with its file name (147). The same revision in a second calendar of the source is withheld, as are its words under a new marker, and a new one is stored; the same details under another identifier are another event (148); the same identifier in another source is untouched (149) |
| A29–A35, cases 150–170, and case 141 against statements written before the purge | By `tests/olo/test_x2_a29.py`, with judges that write every word they are shown into their statement and reason, and a second mailbox for what stays readable. A statement, reason, commitment wording and proposal written before the purge reach no request, timeline, record, memory document or operator output, while the stored rows are the same (150, 141); the item stays open under the neutral wording with a restatement owed (151). A commitment keeps its identity, state, due time and versions, stays eligible for the clock, and reads in the fixed form until a later message sets its wording again (153–157, 169, 170). A decision reads as before without its reason (158). A pending proposal is superseded at a new version and can be neither approved nor executed; one prepared after the purge can (159, 160). Each provenance rule is shown with the list and with the list removed (161–168). A purge while discovery, selection, the commitment writer or a restatement is answering leaves nothing written, and no answer kept. A database an earlier build purged withholds every derived text until its upgrade, and afterwards what the conservative rule reaches |
| A36, cases 171–174, and Fable's rulings on `6d9bea7aa8`, cases 175–180 | By `tests/olo/test_x2_a36.py`, with a server double that lists and folds refreshes as Hindsight 1.2.1 does. A completion settles although the clock stepped back by 0.05 s, 0.7 s or an hour since the request (171). A refresh requested before a second deletion settles nothing when it completes, also where the clock makes it look later (172). A request folded into a refresh already running, ended, put back in the queue or unreadable settles nothing, and that model alone is asked for again; one folded into a refresh still waiting to start settles (173). With no operation found it is asked again after the timeout, and one still running is not joined by another; the requirement stays owed throughout (174). A lost reply is never matched to an older operation, another model's, another request's or one of two. The shared pass of a message to one party is withheld through that party's commitment, and of two parties it is not (175, 176). A purge closes an owed replay with a record that covers no one, the assertions and versions unchanged, the counterparty settled and the gap in place (177), and their due commitments are eligible for the clock; that it fires is Increment 6's to show (178). Text with no order against a purge is withheld, and readable where its message was first stored afterwards (179). An outcome shows the owner's typed reason and not the proposal (180). In the asynchronous probe the clock steps back 30 s between the request and the refresh (check 6d), which failed on `e6e7858122` |
| A37–A43, cases 195–216 | By `tests/olo/test_x2_a37.py`. The three failures were first reproduced on `fa7d6ce72b`: the clock stepping back 0.5 s and 30 s after a restart, and a restart during a run with no step. In each a changed rendering was sent while the retain cancelled on the new process could still write; it now waits (195, 196). A confirmed restart after the cancellation releases it, whatever the clock reads (197, 201). A start recorded late, one not confirmed, and an answer from another process settle nothing (198–200). A repeated cancellation, a worker's failure and a restart of Olo follow the same order (202–204). An adoption, a start never identified, a stop in force and a legacy operation with an adoption on record are settled by no supervisor restart, and by a record under a new boot identity (205–208, 211, 213), but not where the host gives none (214). A database left as the earlier build leaves it waits again after the upgrade and is released by one confirmed restart (209, 210, 212). Health names the route (215), and every protection holds while Olo restarts nothing (216). The boot identities in these tests are set by the test; no host was restarted. Who answers is shown with real processes and ports on Linux, and in the asynchronous probe with the real server on ::1 and 127.0.0.1 (check 8) |
| Purge order (correction of `6ee0e57430`) | By `tests/olo/test_x2_purge_order.py`, every instant fixed and the wall clock never read. A purge recorded after copies it deleted, with an instant 1 µs or a day earlier than theirs, purges them, whether `purge_content` or the owner's command recorded it. The intermittent failure's own pattern (own0 and m1 asked, m2 not) is reproduced on `6ee0e57430` by a clock step back between m1 and m2, and is not asked on the correction. A copy put back by a retry and then purged is not fetched back again. A purge recorded while the source is asked ends the wait as the owner's doing (how its answer is kept out is A24's, above). A copy stored after a purge, whether by an earlier instant or by a purge committing between a run's reading of its clock and its transaction, is asked for again when lost and recovered, as is a copy lost with no purge at all |
| A20 and A21, cases 110–115 | Case 110 by `tests/olo/test_x2_neon_remediation.py` (`m1_…`, with a replay and with none); 111–115 by `tests/olo/test_x2_a20_a21.py`. Eligibility and identity are the same with the flag forced either way (111, eligibility only); no commitment, discovery or other derived record and no context states when a withholding began (112); Alice's Jev request and the shared decision record are byte-identical with her gap and without it, item IDs aside (113, 114); with Jev beyond the dismissal threshold nothing is dismissed until her triage pass answers (115) |
| Remediation of both Neon reviews of `57da28c2b0` | Each reported defect reproduced on `bfeecedddd` and corrected (`tests/olo/test_x2_neon_remediation.py`): an earlier thread message read in full, and an owner's or a counterparty's fact stated, void a kept answer, and void a judgement when they change while a model answers; a commitment withheld across its due time under C20 is late, with or without a replay; approvals and declarations without a valid instant are refused; a lost copy is asked for again and a recorded purge never; a purged copy beside an unresolved wait is not escalated; a sole Bcc recipient's unresolved promisee is their gap; a pass told of a gap whose candidates Jev settled leaves no triage record in the shared evidence |

Read from the rulings where they left a choice:

- **No approved boundary means not activated** (A1). Nothing is decided for such a source, so a missing approval can never open work from history. Case 69's "run with no boundary" is shown as a boundary before every message.
- **A historical message's promise question is asked by the writer** (A3, A4). A3's decision uses no model, and C11 owes the writer whenever the question was not conclusively "no".
- **Evidence that content is gone lets the message be judged on its metadata at once** (R3, unchanged), while the content itself is still asked for on the schedule, and still holds back later writers until it arrives or is unresolved (A7, A8).
- **A party with a gap always has a pass of their own,** even on a message to them alone, where one pass would otherwise do (M2). The shared request is then the same in every case. It costs one more triage call for each such message.
- **The matching pass runs for a counterparty with a gap though there is no commitment to show** (C4, A12): that is when a reference to an unknown promise matters most.
- **What a purge covers, as built (A23–A25).** "Message" is read as canonical signal. The purge covers every record that holds the message's content, its calendar parts included. Two messages may share the bytes of one calendar part, and each answers for itself: a removal leaves bytes that a message no purge covers also holds. A copy is placed in the audit log by the entry of the batch that stored its record, written in the same transaction and found by its run and its instant, compared for equality alone. Of two batches the log cannot tell apart the earlier is taken, and a copy whose batch it does not name is covered by any purge (A24, ties).
- **Calendar revisions, as built.** The marker is Google's `updated`, and one that is no instant is none. The digest Olo keeps is of the whole event, its marker, change counter and calendar included, so "the same content" is tested by giving the arriving event the purged revision's and comparing digests. Once a repeat is withheld its document is not held, so a later reader compares the two records instead: one that says nothing the purged one does not is read as the repeat (A24, ties).
- **The reading boundary, as built (A26).** The timeline, the exact read by handle, the prepared text of a message, discovery's and the writer's views, projection and the check on a reply's subject read a record's descriptive fields through one function, which withholds them by the field's name and never by its wording. A refused reply says that the subject differs and does not say what it was. A record is verified as stored before it is restricted.
- **The provenance of a derived text, as built (A29, A34).** Discovery, selection, the commitment writer and a restatement record, in the transaction that writes a text, the messages and the derived texts its request was shown. A purge works out in its own transaction everything it reaches and records it, so what is withheld never depends on a later order, and a reader looks it up. Until a purge's effects are recorded, which for one an earlier build made is the first start of this one, every derived text is withheld.
- **Texts an earlier build wrote.** They have no list, and no order against each other or against a purge that build recorded. The purge wins (A24, ties), except for a text whose own message was first stored after it. Text withheld this way is treated like any other: an item is owed a restatement (A31), and a commitment reads in the fixed form (A35). What this build writes is ordered by the audit log. So some text written after such a purge may be withheld, and a closed commitment's wording counts as one its counterparty's passes could have been shown.
- **A pass that served one party is that party's own.** On a message to one counterparty the shared pass is shown their open commitments (M2), so the test reaches it through them as it does a participant's pass (Fable, correcting A34). Selection, asked in the author's view, is likewise judged by whom it served. With no list, a candidate counts for a pass only if everyone that pass served could read it (E2).
- **Who set a wording (A35).** A version's wording is judged by the last standing assertion that set it while that version was current. Setting the same words and due time again writes no version (C19.6d), and still counts: a readable message that does so restores the wording, and a purged one withholds it.
- **A saved selection names the statements it was shown (A16, A31).** Its basis named only the items and their versions, which a purge does not change, so an affected answer could have been used again. The first start of this build therefore asks a pending selection once more.
- **What the rules supplied is not a derived text.** The neutral statement and the fixed reasons are shown as before, and are owed no restatement.
- **A pending proposal, as built (A32).** The purge gives the item a new version, open again if it was waiting for approval, and an approval or execution names the version it was made for. What a preparation was shown is not recorded, so the conservative rule decides, over the item's members and texts and its counterparty's commitments.
- **A replay a purged message owes is released at the purge (A30).** It could never run, since the message can no longer be judged, and while it was owed all of that counterparty's commitments would have stayed unsettled and out of the clock's reach. A record written by code closes it. It names the purge as its cause, covers no one, asserts nothing and uses no model or budget, as C20.6 does. What the message asserts stands, no commitment changes state, and the message stays purged and unresolved for its participants (A11–A13). No later change makes it owe another while it is purged. The owner's restoration would make it a late signal under A9, and a replay is then owed in the ordinary way (Fable, on `6d9bea7aa8`).
- **The memory document of a purged message is retired (A29).** The purge command removed content and nothing on the memory server. The document stayed there, not recalled, and withheld its counterparty's learned memory for as long as it did. The next projection now deletes it by the existing rule for obsolete documents (section 5), which also clears what was learned with it. Nothing further is rebuilt (Outstanding decisions).
- **How an owed refresh is ordered (A36).** Recording a requirement forgets, in the same transaction, the operations named against the earlier one, so those named were requested after it. Hindsight 1.2.1 does not say in its reply that it folded a request into an operation it had. Olo therefore lists what the server has before the first request of a run, and nothing is requested while it cannot. An operation not on that list is new; for one that is, Olo asks its status after the request, and only one still waiting to start counts. Only a model with no completed operation that counts is asked for again.
- **A refresh request whose reply was lost (A36).** It is matched to the one operation for its model that the server lists now and did not list before the request, never by when it was created. With none, or with more than one, it is given up after the timeout and asked for again.
- **A refresh still running past the timeout is not joined by another.** It could overwrite the newer one (Unsettled operations), and it may yet confirm. It is reported overdue, and Olo asks again once it has ended without completing. A36's timeout is therefore the one for a request with no operation found for it.
- **Who answers, as built (A38).** The operating system's record of open sockets decides. The identified process must be listening on the port, and must hold the server's end of the connection that was answered. Listening alone is not enough: two processes can listen on one port. On the supported host (WSL 3.0.5, Consomme networking) an ordinary connection to 127.0.0.1 is carried out to Windows and back, so the server's end names the relay and not Olo's caller. Olo asks over a connection held to the loopback device, which stays in the Linux kernel and names both ends. The plain health check is unchanged. Windows and WSL could not both hold the port on that host: whichever came second was refused.
- **Three outcomes of asking (A38, A40).** The process answered healthy: confirmed. It is gone, does not listen, or an answered connection still open ends elsewhere: an adoption. Anything else, such as a connection already closed or a table that may not be read, is neither, is recorded as nothing, and settles nothing. Any HTTP answer from a server Olo did not identify is an adoption, healthy or not.
- **A start that fails to create a process stays an adoption (A40).** Olo cannot tell it from a process it lost. What can be found out first (the configuration, the program and the key file) is checked before the start is begun.
- **What supervision cannot see.** A server that came and went between two passes, on a port Olo's own process had left, is in no record.
- **An adopted server is recorded once for each boot**, so a host restart is on record under it too (A42).
- **A bank is reconciled after a restart by the same order.** The reconciliation keeps the position read before it read the bank, and a start recorded after that makes the next run reconcile. The first run after the upgrade reconciles each bank once.
- **A refresh requested by an earlier build is asked for once more.** That build did not record whether the operation it named had already started, so its order cannot be established.
- **An outcome record's proposal text is withheld, and the owner's own reason in it is not.** The owner is not a pass. Only text the owner typed is kept: a reason a model drafted and the owner accepted is model text, and follows A29 and A34 (Fable). Olo records only typed ones today.
- **Where the reconciliation runs.** In the database's migration, which every process that writes the database calls first and every worker run begins with.
- **An undetermined message is never Jev's alone to dismiss.** Its own audience is what is missing, and no participant's pass can answer for it.
- **Restating an item's statement (E4) is asked again on failure as before:** A16's basis is a signal, and a restatement concerns an item.

### X2 Stage 2, increment 5 acceptance

X2 Stage 2, increment 5 (the activation boundary, missing information, purges, and settlement by record order: A1–A43) accepted with implementation `ef14aad96e` and evidence `e96a08c959`. Both final Neon reviews, the architectural and the technical, passed `ef14aad96e`. Fable found it aligned with A1–A43, accepted it with no code change, and confirmed the seven choices declared there. The full Linux suite on that commit ran twice: 3,659 passed, 1 failed and 2 skipped, then 3,660 passed, 0 failed and 2 skipped. The one failure is a Gmail paging test that finds the latest run by its start time, which this increment's last change does not touch.

**It is not ready for unattended production use.** The scheduled runs and the owner's commands are not built (Carry-forwards). These restrict any deployment (Fable):

- The upgrade is one-way (A28), and every operation cancelled before it waits again (A41). Olo restarts nothing to release them (A43).
- The supported host is Linux. Attribution (A38) is shown on one host, WSL 3.0.5 with Consomme networking. On any other, check 8 of the asynchronous probe is run before settlement is relied on.
- Settlement rests on Hindsight 1.2.1's behaviour as read above, and on one server for each database, on Olo's own host. A Hindsight upgrade requires that reading again.
- Jev's dismissal stays off until calibration (U3).

**The model's judgement is not measured.** The one live run, on `dd9ca4a8d4` with synthetic messages, checked guaranteed properties. Nothing ran live after it, A23–A43 have no real-mailbox evidence, and no host was restarted.

With it the product owner clarified six decisions (Outstanding decisions): the boundary's scope and approval, moving one earlier, the reach and budgeting of historical reconstruction, unreadable information since activation, the reach of A13, and the direction for learned memory after a purge. None changes the accepted code.

G1–G10 are not part of this acceptance: design requirements scoped separately, for before X3, unimplemented, with no mandate to implement.

Review history, verdicts, Fable's disposition, evidence, limitations, every outstanding obligation and the open decisions: `docs/olo/x2/ACCEPTANCE_X2_STAGE2_INC5.md`.

### Verified by running: the clock and the scheduled pass

X2 Stage 2, increment 6, accepted at `dca3b346c2` (below). Fable accepted it at `057b9a2ecf`, subject to one closing commit, which is `dca3b346c2`: it adds A56.1 with cases 307 and 308 and corrects the wording of A57.7.3, case 304 and one choice below. Fable did not accept the increment's first form, `51e71ea7fb`; nor its second, `d41b7d120b`, which carried A44–A59; nor its third, `e0cba85e96`, which added A44.2, A47.1 and A57.5–A57.7. `057b9a2ecf` added A44.3, A57.6.6, A57.7.1–A57.7.4 and A57.8 (section 6, The clock and The scheduled pass; section 7, The dispatcher). Built in `olo/clock/`, `olo/work/`, `olo/attempts.py`, `olo/dispatch/`, `olo/health.py`, `olo/hermes_plugin/cli_operator.py` and `olo/hermes_plugin/cli_source.py`. The pass is exercised through the worker's own entry point, `olo.runner.main`, over a synthetic mailbox, its models read from a `config.yaml` and served by loopback endpoints that record each request. No model was paid for.

| Property | Observed |
| --- | --- |
| W8, A6, A20, C19.3, C20: cases 17, 41, 74–79, 90, 111 and 178 by firing | By `tests/olo/test_x2_clock.py`. One due signal for each commitment and due time, stored with its firing record in one transaction that reads eligibility again. None for a due time before the boundary; one, late, for a commitment settled after its due time; a second for a new due time; none again after a retraction, a replay, a crash at any write, two scans at once or a clock that steps back. A commitment that fired on time is never late afterwards |
| One run | By `tests/olo/test_x2_work.py`: rules, waits, everything owed, and the clock in one pass, with what the clock fires decided in the same pass. A second run asks no model, decides nothing and fires nothing. A failed collection does not stop it |
| Models absent, down, over budget or refused | Rules, retries and the clock run without one. What a model did not settle stays owed, is asked once in a pass, and is decided exactly once by a later run. A section with another Jev version, no word on reasoning, an unknown setting or no key file is refused by name. Jev down is reported, told to the operator once, and triage decides (A56); a certain "no work" from Jev dismisses nothing |
| Crash, takeover, two passes, concurrent change | A run killed before or after a decision, in the writer or in the clock is finished by a later one with nothing twice. A second pass at the same time does nothing. A pass whose lease was taken stops and reports no success. What changes while a model answers is judged again at once |
| Order | A promise that arrives after the message that kept it is written as kept (C19), and does not fire |
| Statements owed (E3, A31) | Written from what may be read, once. Where nothing can be read the neutral wording stands, no model is asked and it stays owed; an expanded item takes that wording by rule and its block lifts (A59, case 253) |
| Unread messages, cases 217–223, 254–258 (A44, A44.1) | By `tests/olo/test_x2_unread.py`. With the model down a due time passes and nothing fires, and health counts what is held. The kept promise then never fires; an unrelated message lets it fire once, late. An outage and an in-order run leave the same firings and decisions |
| A source not activated, cases 269–271 (A44.2) | By `tests/olo/test_x2_unread.py` and `tests/olo/test_x2_threads.py`, through the worker's entry point: a commitment and a silent thread fire on time over an unread message in an unactivated mailbox; the pass that decides each is told of one gap, with no content and no name of the source; no Jev request and no other request holds it. Once the source is activated what it leaves owed holds, and nothing fires twice |
| The order of commitments, cases 293–295 (A44.3) | By `tests/olo/test_x2_unread.py`, through the worker's entry point: what the business wrote from an unactivated mailbox holds back no later commitment, whose writer is told of the gap and which fires on time; once the mailbox is activated that message is read as a late arrival, the later one is replayed for that counterparty alone, and nothing fires twice; a message to someone else is told of no gap. Neither T5 nor the queue (A50) waits for such a message |
| Unanswered threads, cases 224–237 and 272 (A45–A49, A47.1) | By `tests/olo/test_x2_threads.py`: one due signal and one decision for each last message, across repeated scans, a crash at any write, two scans at once and a clock that steps back; none for each condition of A47 that fails. An earlier message that arrives late holds the firing until it is decided, whether or not it joins the same item, and then the thread fires once |
| The dispatcher, cases 238–244 and 264–268 (A50–A54) | By `tests/olo/test_x2_dispatch.py`, with a stand-in launcher that starts no turn. Several processes that claim at once at the last unit of budget make one claim; a dispatcher whose process dies between its claim and either record leaves it unknown, and no further attempt starts. In operation `hermes olo dispatch` lists the queue, writes no claim and changes nothing in olo.db |
| What a job's result says, and shares, cases 245–252, 259–263, 273–276 and 307 (A56–A58, A56.1, A57.5) | By `tests/olo/test_x2_schedule.py`, through the worker's entry point: exit codes and what is said for each cause; hanging retrieval stops at its share and the earliest fresh message is decided in the same pass; every failed signal retried before any is retried twice, with new mail arriving in every pass; an outage moves nothing into the retry share; a retracted commitment returned by no reader before it is projected. Retries end at their ceiling when fresh work ends early, and time retrieval leaves is used by fresh work alone. A pass that left retries at their share of its time is partial, exits 0 and says so; where every retry was asked within the share it is not |
| Whose failure a failure is, and the day's budget for failing work, cases 277–292 (A57.6, A57.7; case 291 as replaced by 301) | By `tests/olo/test_x2_attribution.py`, and case 285 by `tests/olo/test_x2_schedule.py`, through the worker's entry point: answers never usable and requests always refused fail the job and make no retry; a witness before or after the failure, fresh or retry, attributes it, and one in another pass does not; three pieces that can never be answered stop nothing behind them; an outage during a pass, and across many; retry-only passes stop at their part of the day's budget, a message arriving later that day is decided, and the next day they are asked again |
| Kinds of work, what a spent ceiling slows, and turns, cases 296–305 and 308 (A57.6.6, A57.7.1–A57.7.4, A57.8) | By `tests/olo/test_x2_turns.py`, through the worker's entry point: a fault of commitments alone stops only them and fails the job; a message's own decision attributes nothing of its commitments; a service that is down is asked three times for each kind; after an outage past the ceiling everything is decided in the first pass; past the ceiling a retry waits for the next day, and work no one can answer is asked for once of a kind in each pass; a piece begun under the ceiling is finished, and no request passes the day's budget; with room for one attempt a pass, new mail is decided in three passes of four; past the ceiling, with a turn due, one failed piece is asked, then what was never asked, and no other failed piece of the kind |
| Failed identity settlement (obligation 6) | Tried again by every run, counted undecided and never complete until it settles |
| Isolation | No request about one counterparty holds another's address, words or commitments, in the whole of a run with both |
| Operator and health | By `tests/olo/test_x2_operator.py`: an undetermined item shown with its identity question and counted once (K3); a survivor handed off with no reason shown with its absorbed item's (I13); messages owed a decision and those that cannot be decided yet, with the oldest of each; an item for handoff only shown as a handoff from the start (K3); a pass that never ran or stopped running |
| Owner's commands | `hermes olo boundary`, `retry-policy` and `source`: refused with no owner bound; each approval a new version naming the owner and how it was given; a source Olo never read refused by name |
| Known defects | The Gmail paging test failed every time with the clock stepped back between two runs, and orders by record now, as `hermes olo status` does. `conditions()` reads a partly initialised database. A refresh folded into an operation older than the hundred listed settles nothing. The installed supervisor's test stopped the unit when the server answered, which on a busy machine is before any pass has recorded it; it now waits for the record. Two more tests were corrected: one searched Olo's own digest for the letters "bcc", and one took the scheduler's job as finished when its collection was, before the pass had run. One failure of the draft writer's recovery test, seen once on `51e71ea7fb`, has no known cause (`docs/olo/x2/VERIFICATION_INC6_51e71ea7fb.md`) |

Confirmed by Fable, or read from the rulings where they left a choice:

- **A due signal belongs to the source whose message states the due time,** at that time, so that source's boundary governs it. Its audience is the commitment's counterparty, it has no author, and it is no interaction, timeline entry or memory document.
- **Its words are code's, made when it is read:** whose commitment, when, and what has been recorded of it since. So a commitment kept between its firing and its decision is decided as kept, by the ordinary questions.
- **It waits while its counterparty is unsettled** (C19.3), like the commitment itself.
- **The pass is the business's, with a lease of its own,** and runs after each source's collection. Memory projection comes before it, so what a pass wrote is projected by the next run (A58).
- **The job is the source's own,** so the source is not collected again until its pass has ended: a delay accepted for X2 (Known limitations).
- **A source not activated is left alone:** nothing of it is asked, decided or fired.
- **No threshold set can be put in force by any command,** and none is. That is what keeps Jev from dismissing.
- **Categories that wait on a person (I13)** in status: identity questions, missing information, handoffs, approvals and configuration. An uncertain execution is in the executor's own ledger, which the worker cannot read.

As built under A44–A59. Fable confirmed these at `d41b7d120b`, or corrected them by A44.2, A47.1 and A57.5–A57.8:

- **What holds the clock (A44).** A message still waiting for its content or identity is unread. A44 also holds a thread's firing, and the decision of its due signal, for the parties of M.
- **Recorded since M's decision (A47).** An item's own rewording does not count. A decision made before this build recorded its order fires no thread.
- **A thread's words name the author** by the address on the message, to whoever may see it.
- **Ceilings (A57.1, A57.5).** Retrieval and retries may each take a quarter of a pass. A share may run over by the one piece already begun.
- **Turns (A57.3, A57.8).** One turn of work that failed before follows every three attempts at fresh work, counted across passes, so neither waits for the other to run out even where a pass has time for one attempt.
- **A process that ended (A57.4).** An attempt cut short by the end of its process is a retry.
- **The basis of an attempt (A57.1)** is what is owed and the message's own basis, not everything a request would show.
- **A request larger than a whole day's budget** is a failed attempt like any other (A57.6), since no later day covers it. A budget too small for any request therefore fails the job, naming the budget.
- **An exception in Olo's code on one piece** is a step that raised: the job fails, and the other pieces go on.
- **No generative section** fails the job once a source is activated, and not before.
- **Jev over its budget** counts as Jev not answering.
- **The queue (A50).** An item's urgency is the highest among the latest decisions of its signals. A hidden audience is excluded as an undetermined one is, since both may only be handed off (K3). Such an item is listed as a handoff from the moment it opens.
- **No ceiling of attempts configured** means that no turn may start (`olo.dispatch.attempts`).
- **A launch that fails without saying that no process exists** leaves its claim unknown.

As built under A44.2, A47.1, A57.6 and A57.7. Fable confirmed these at `e0cba85e96`, but for what is said of a piece, corrected by A57.6.6, and of a pass after the ceiling, replaced in part by A57.7.2:

- **The gap an unactivated source leaves (A44.2)** is one for each such source in a counterparty's record, at the latest of their unread messages there, with how many more there are. One gap for each message would fill a request with a mailbox's history. For the matching pass it is taken as of the message judged (C19.1). It names neither the source nor why it is unread. There is none until the owner has activated some source: before that nothing is decided, so no one could rest on what is unread.
- **What a late earlier message does to M's item (A47.1).** That it joins the item answering M is not a decision on that item for this purpose. If its decision merges the item with another, that counts.
- **A piece (A57.6)** is one signal's decision, one signal's commitments or one item's statement. A message's own decision was the witness for its commitments; it no longer is, since they are different kinds (A57.6.6).
- **What is no usable answer from the service (A57.6):** a decision made wholly from answers kept earlier, and one that was discarded because its basis had changed. Neither is a witness or a failure.
- **Did not reply (A57.6)** covers a status that says the service is unavailable, and one that refuses Olo whatever is asked, such as a bad key (HTTP 401). Either counts toward the three, and fails the job, on a retry too. The report names what came back.
- **What a retry that got no reply says of the job** follows the same rule as a first attempt, within its kind: with a usable answer of the kind in the pass it fails nothing, and the next pass fails.
- **The ceiling of the day's budget (A57.7)** is a quarter of the generative budget in dollars. It is checked before each piece, so it may be passed by one piece (A57.7.4). Jev's own budget is not divided. On a day when nothing but retries is left, passes after the ceiling do not fail the job: they attempt nothing, and health says so. Unattributed work goes on being tested, and the job goes on failing (A57.7.2).
- **An attempt whose answer was discarded because its basis changed** is not counted as an attempt that failed, nor against the ceiling.

As built under A44.3, A57.6.6, A57.7.1–A57.7.4 and A57.8. Fable confirmed these at `057b9a2ecf`, the third with its wording corrected:

- **The count of turns (A57.8) is one for the whole pass,** not one for each kind. A turn that is due when a pass begins is taken first, before anything of that pass has been answered. Failed work of every kind shares one queue, least recently attempted first, so no kind starves another.
- **An unattributed piece asked after its kind's usable answer** is fresh work in every respect: its attempt counts toward the three before the next turn. Its cost is still recorded as spent on repeats.
- **What tests the service past the ceiling (A57.7.2)** is any attempt of the kind, whatever came of it. Where a turn of failed work is due when the pass begins, the least recently attempted failed piece is asked first and is the test, and never-failed work of the kind is asked after it. Where no turn is due, never-failed work is the test. Either way the kind's other unattributed pieces wait for a usable answer (case 308).
- **Attempts an earlier build recorded** are read by the present rules. A piece that counted as a retry only through another kind's answer is unattributed again, until its own kind witnesses it.

### X2 Stage 2, increment 6 acceptance

X2 Stage 2, increment 6 (the clock, the scheduled pass, unanswered threads and the dispatcher's queue and claims: A44–A59 with their amendments, and A56.1) accepted by the product owner with implementation `dca3b346c2` and evidence `73a3142b28`. Both original Neon reviews, the architectural and the technical, passed `057b9a2ecf`, whose evidence is `be406b51cc`. Fable accepted that candidate subject to one closing commit, and the closing technical review passed the change alone. The full Linux suite on `dca3b346c2` ran twice: 3,924 passed, 0 failed and 2 skipped each time.

**The Hindsight stub probes ran on `057b9a2ecf`, not on `dca3b346c2`.** Their recorded verdicts hold no FAIL. They are inherited on a reading of the code: the closing commit changes three files of `olo/work/` and nothing that talks to Hindsight.

**The model's judgement is not measured,** the pass has not run on real mail, and unattended production use is not cleared. Before it: the clock comparison in `olo/projection.py` with case 306 (Carry-forwards), and the product owner's decisions on waiting, budget and interval (Outstanding decisions). Increment 5's deployment restrictions stay in force, but that the scheduled runs and the owner's commands are now built.

**This accepts increment 6, not X2.** X2 still needs the labelled evaluation, Jev's calibration with an approved threshold set, the thread periods, the auditor's exit checkpoint and the product owner's acceptance.

Review history, verdicts, Fable's disposition, evidence, limitations, known debt and every outstanding obligation: `docs/olo/x2/ACCEPTANCE_X2_STAGE2_INC6.md`.

### Assumptions requiring functional verification

| # | Assumption | Verified in | If false |
| --- | --- | --- | --- |
| A1 | `ctx.llm` is reachable from the worker's scheduled command path, under the worker's identity, with structured output, budgets and a provider allowlist | X0.5: partially verified; closed by decision B, which takes the "if false" path | A small provider-neutral client is written in X2, behind the same seam |
| A2 | Jev's live behaviour matches its documentation for limits, billing, batching and question isolation, at acceptable latency | X0.5 | Question design or batching is adjusted before X2 |
| A3 | A Hermes skill can be loaded read-only in the preparation profile without exposing skill-management tools | X0.5 | Playbooks stay as files owned by each capability |
| A4 | The deployed Hindsight version supports a second bank and mental models as documented | X1: supported, with a configured model; verified with a real model in the X1 remediation (above) | Business memory uses consolidation and recall only until it does |
| A5 | Jev thresholds exist at which dismissal is safe on Olo's own material | X2 | Dismissal stays disabled and triage decides |
| A6 | Exact retrieval alone gives Jev enough context to recognise work | X2 and X5 evaluation | Retrieval for Jev is extended |
| A7 | The preparation agent, with full context and no reviewer, meets the acceptance targets | X3 and X5 evaluation | A reviewer is designed from the evidence |
| A8 | Hermes supplies its session identity to Olo's tool handlers on the unattended turn path, and the dispatcher can bind a run to that session before the first tool call | X3 | The work-item-keyed shared scope described in section 7 is built instead |

Not required by any milestone, and so not scheduled: whether the official Hindsight client library can replace Olo's HTTP wrapper, and whether Kanban's tools can be denied selectively.

### Outstanding decisions

| Decision | Needed by | Owner |
| --- | --- | --- |
| Numeric acceptance targets marked "to set" in section 9 | After the first measured baselines in X2 and X3 | Product owner, from the architect's proposal |
| Whether a rolodex contact carries a role, and who sets it | X1 | Architect. Decided in the X1 mandate: no role, type or category field; an owner-stated relationship is an owner fact scoped to the counterparty; learned relationships stay advisory in counterparty memory |
| Who counts as the owner for provenance: one verified identity or the enrolled approvers | X1 | Product owner. Decided in the X1 mandate: one verified owner identity for now, not a permanent restriction; approval authority over actions confers no authority over facts |
| Whether sending counterparty content to two outside model providers is acceptable, and on what terms | Before any non-test data is used | Product owner |
| Whether Olo is English-only by intent | Before X5 evaluation material is written | Product owner |
| Whether A1's partial result (no supported `ctx` in a scheduled shim, a self-asserted plugin identity, no budgets, an allowlist on overrides only) takes A1's "if false" path | X2 | Architect. Decided by decision B (product owner, 2026-12-13): it does; a provider-neutral client inside Olo |
| How a capability's skill is referenced, since only a per-launch or per-job reference loads it in the restricted profile | X3 | Architect |
| Whether Jev's unobservable billing terms (charged price, output tokens, refused requests) need confirming from the console or invoice | Before X2 relies on cost | Product owner |
| Whether Jev's pin moves from `jev-1.14.0` to `jev-1.16.0`. Both serve Olo's requests unchanged (live verification, 2026-12-18). 1.16.0 is supported to at least 2028-12-16; 1.14.0 has no published retirement date. A threshold set is calibrated on one version (U4) | Before calibration material is run | Architect, with the product owner. Decided by the product owner on 2026-12-18, at increment 3's acceptance, on the architect's leaning: adopt `jev-1.16.0` before calibration material is run (`docs/olo/x2/ACCEPTANCE_X2_STAGE2_INC3.md`) |
| Who supplies the labelled calibration material and the held-out evaluation material, which the implementer must not see. A process requirement, not a design decision; X2's acceptance depends on it | Before X2 acceptance | Unassigned |
| Whether owner facts carry an internal-only marker. Today every unscoped fact is recalled in every run and may be stated to any counterparty; a person approving catches a disclosure, a policy approver does not (Fable) | Before X3 | Architect |
| How the provider-record store stops taking its shape from calendar events (a breach of section 1, not only a limitation) | X3, with I10 | Architect |
| Whether the extensibility test also adds an adapter and a provider record type | Before X5 acceptance | Architect |
| Whether a purge erases what memory learned from the message. **A:** leave learned memory alone; it may still paraphrase purged content in recall and in X3's preparation. **B:** rebuild the counterparty's learned memory from permitted evidence, withholding recall for them until it settles (Fable recommends it). **C:** withhold for good everything learned about the counterparty since the purged message. **Direction selected** (product owner, 2026-12-22): authorised selective insight retention, followed by reconstruction. Its detailed product decisions are G1–G10's and stay open (below), and none of it is built. Until it is, A is what is built, except that retiring a purged message's own document clears what was learned in its scope (as built, A29). How near that comes to B has not been verified and is not to be relied on (Fable) | Before X3 | Product owner |
| **Decided** (product owner, 2026-12-20; Fable's A1–A19, section 6): history gives context and commitments and opens no work of its own; a wait for content ends on the approved policy; a promise due before activation never fires. Confirmed or added on 2026-12-22, at increment 5's acceptance: the boundary is per source, not business-wide, and the owner approves it; it moves earlier only by the owner's explicit approval of a new boundary record (A1), and no production change is authorised; information that cannot be read since activation is escalated to a person as an unresolved-information handoff, never as invented business work (as built, status and the operator's review list it, and no work item is made of it). The question was: whether old mail imported by backfill may open work. Canonicalization gives it one identity and one decision, but sets no age policy (Fable). Settled together with how a wait for content ends when no backfill reaches it (X2 Stage 2, increment 1 acceptance, obligation 5). It also settles whether a late or backfilled message's promise whose due time has already passed may open work: if no later message kept it, the clock would fire at once (Fable, C19) | Before discovery runs on a real mailbox | Product owner |
| How a commitment made to several participants is recorded: a commitment has one counterparty (Fable, X2) | Before the commitment writer is built | Architect. Decided by Fable's C1: one commitment for each person the promise was made to (section 5, Commitments) |
| How far A13 reaches: whether a gap from before activation also stops Jev dismissing that counterparty's later mail | Before Jev's dismissal is enabled | Product owner. Decided on 2026-12-22, at increment 5's acceptance: it does. Triage stays aware of a gap whatever its age, as built |
| The model budget in production for reconstructing historical commitments. Each historical message the business sent costs at least one extraction. Today only the daily generative budget bounds it. **Decided** (product owner, 2026-12-22): the scope is the configured backfill, and reconstruction pauses when its budget is spent and resumes later. What a refused budget leaves owed is retried, never skipped (C14); the scheduled run that resumes it is Increment 6's. **Open:** the figure | Before a source with history is activated | Product owner |
| Automatic Hindsight restart. A retain cancelled on timeout or reported failed holds its document until Olo's supervisor restarts Hindsight or the host restarts, and Olo starts no restart. After the upgrade to A37–A43 every operation cancelled earlier waits again, including those the earlier rule had released. One supervised restart releases them where no adoption is on record; when to do that in production is the owner's choice. Recommendation (Fable): one supervised restart, only when documents wait on restart evidence and the server lists no pending or running work | Before X3 relies on unattended projection | Product owner |
| The product choices of G1–G10: purge granularity; what "forget completely" reaches; who drafts insights; limits on insights; use in outgoing text; expiry; whether an owner-edited candidate keeps the "drafted by a model" label | Before X3 | Product owner |
| When an unanswered thread is due. **Decided** by Fable (A44.1, A45–A49): an owner-approved, versioned record for each source, with a period for each direction, one signal for each last message, none before the boundary (section 6, The clock). **Open, for each source:** which periods to set, their lengths and the effective-from instant; and whether to begin with only the one for when the business wrote last, which Fable recommends until the labelled evaluation gives a miss rate | Before a source's policy is approved | Product owner |
| When a provider record past its stated time is due (an invoice, an event): which records, and which times. Not in X2 (A55); decided with the record types themselves | With I10, before X3 builds them | Architect |
| What the dispatcher's claim and queue are in X2. **Decided** by Fable (A50–A54, A51.1–A51.3, A54.1; section 7, The dispatcher). **Open:** the ceiling on preparation attempts | With X3 | Product owner |
| Whether what the business wrote from a source the owner has not activated still holds back later messages' commitments (C18), and through them the clock. **Decided** by Fable's A44.3: it does not | Before a business has a source with sent mail that is not activated | Architect |
| Whether attempts the service never answered count against the day's ceiling for repeats (A57.7). **Decided** by Fable's A57.7.1–A57.7.4: they count, and past the ceiling work whose failure is no one's is slowed, never stopped | Before unattended production use | Architect |
| How long new mail may wait behind a running pass. The pass is part of its source's job, so that source is not collected again until it ends, up to 20 minutes and one request. With it, the daily budget and the interval between passes, with the figures of a long outage in view (Known limitations) | Before unattended production use | Product owner |
| Authorisation for the worker to use the generative key, and where the worker's Jev key lives | Before the worker's model clients run | Product owner |

### Explicitly deferred

- Encryption at rest. An unmet product requirement.
- Any reviewer model.
- Earned autonomy and automatic approval as a product feature.
- The owner-facing front end, including Kanban, gateways and the Hindsight plugin in an owner profile.
- Messages to several recipients or in new threads.
- Calendar actions other than rescheduling.
- Further integrations, including Stripe and QuickBooks.
- Hindsight recall in Jev's state, further Jev questions, and capability ordering.
- Production deployment, provider verification and credential administration.
- Following an explicit "guests may see each other" Calendar setting (Fable, X2): other attendees are always hidden for now.
- Work that spans counterparties. A run sees one counterparty and business memory holds nothing identifying, so a supplier's delay affecting a customer's order ends in a handoff. The data is in olo.db; a wider internal run scope can be added later without rework.
- Initiation: through X5 Olo replies in an existing thread to one recipient; proactive outreach is not built.
- Broader preparation scopes and new adapters beyond the two proofs of concept.
- Internal-only owner facts (decision before X3, above).
- Owner-authorised restoration of purged content (A23): the only thing that may lift a purge. Not built, and not part of X2 Stage 2, increment 5. When it is built, the message becomes a late signal (A9) and owes a replay again, though the purge had closed one.
- Selective insight retention and the reconstruction of learned memory after a purge (Outstanding decisions; G1–G10, before X3), and every preparation and executor obligation of A31–A33 (Carry-forwards). Only what they start from is recorded now.
- Generic provider-record restructuring (X3, with I10, above).
- Retrieval performance and resource management in recall (Astra, X1.1 review): not scheduled.
- Splitting `olo/projection.py` and broad test restructuring (housekeeping; the size waiver stands).
- Lifecycle lock file permissions (Neon, X1.1 review D3; deferred hardening, non-blocking). `olo/hindsight_service.py` creates `<olo.db>.hindsight-lifecycle.lock` with the default umask (`open(..., "a+b")`) rather than an explicit 0o600. The systemd deployment is protected by `UMask=0077`; enforcing owner-only permissions on the lock file is a defence-in-depth improvement for interactive runs in a group-readable directory.

### Known limitations

- **New mail waits behind a running pass.** A source is not collected again until its pass has ended: up to 20 minutes, and one request more. Accepted for X2 (A57); how long is acceptable is the product owner's, before unattended production (Outstanding decisions).
- **Memory lags one pass.** What a pass writes is projected by the next run (A58). What must be withheld is withheld at once, when it is read.
- **Where every pass has room for one attempt,** a piece that can never be answered is never attributed, because no pass holds a witness for it. It is attempted every fourth pass, the job fails in each of those, and health names it (A57.8).
- **A long outage can use up the day's budget.** An attempt the service did not answer is charged its worst case, since it may be billed. Past the ceiling an outage still costs one attempt of each kind in a pass, and up to three where new mail waits (A57.7.3), and only the day's budget ends that. Fable accepted this for X2, as the price of A57.7.2. While some is left, everything asked during the outage is decided in the first pass after the service returns; once none is, all work that needs a model waits for the next day (UTC), new mail included. With a budget of $1 a day at the guide's example prices, six short messages and a service answering HTTP 500, 24 passes reached the ceiling, and all six were decided when the service returned ten passes later. With $0.25 a day, 8 passes reached the ceiling and 51 the day's budget. An attempt whose connection failed outright costs nothing.
- **A failing piece alone in its kind** stays unattributed and fails the job until another of its kind is answered in the same pass (A57.6.6).
- **An outage that begins during a pass** makes up to three pieces of a kind retries, and the job fails one pass later (A57.6.3).
- **Activating a mailbox with history** holds its counterparties' clocks and later commitments until that history is read (A44, C18).
- **Every model in increment 6's evidence is a stand-in.** Nothing there measures what the models decide.
- **One message that no model can judge holds its counterparty's clock** (A44) and their later commitments (C18), until it is judged, unresolved or purged. Health names it, with its attempts and what it holds.
- **Memory may have learned from a purged message.** A29–A35 withhold what Olo's own passes wrote. What the memory server learned stays until the direction the product owner selected is designed and built (Outstanding decisions).
- **The executor keeps its own journal.** A proposal already in it holds text olo.db does not see, and is not checked against a purge until X4 (A32). In olo.db a waiting proposal exists only as the state of its work item.
- The provider-record store is shaped for calendar events (slot date, slot start, organiser; Calendar sources only), and shared code reads those fields. This is a deficiency against section 1, which says no part may take its shape from rescheduling, not only a limitation (Fable). A second provider record type needs a decision before it is built; due in X3 with I10.
- The business bank's privacy gate matches counterparties' full names only, after Unicode normalisation; a partial name, nickname or description passes. It remains the weakest control in the design (Fable). A counterparty whose name is a word of the profile document's fixed wording (for example "Business") holds that document: the failure is towards holding, not disclosure.
- Business-wide learning is thin by design: only closed-vocabulary facets reach the business bank, and an owner's reason generalises only if restated as an owner fact. Much of the business bank pays off only after X4, and modestly.
- No owner-facing surface: approval and fact entry are operator commands.
- The deployed Hindsight has been crash-looping since 2026-12-10 (X1 record); all X1 and X1.1 verification used disposable servers. X2 does not need it; X3 does.
- Quote stripping recognises mail-client markers and attribution lines in six languages; in others, quoted history is retained as authored text in learned memory. Originals are unaffected.
- Automated-sender detection matches substrings of the address; corrected in X2.
- A bank rebuild from olo.db is not demonstrated; required before any Hindsight upgrade.
- No Hermes upgrade procedure or rehearsal exists.
- Settled participant associations are permanent, so a past wrong attribution stays until someone explicitly corrects it; no correction path is defined (Fable, X2).
- An address any contact has ever held gets a holder only from a verified source (a CRM sync or an operator's identifier resolution), so an active correspondent at a recycled address stays unknown until then (Fable, X2).
- The owner operator commands trust that the command line's user is the owner (decision C); a verified owner-facing channel is deferred until an owner surface exists.
- Citations among current documents may be incomplete (F1): a derived item recalled while its scope is current may draw on a current document it does not cite. Its text is current; only its links are partial.
- A document that is merely not projected at present (its content unreadable for now, or its commitment not yet settled) is not retired. It keeps its scope's learned memory withheld until it is projected again, and health names it; a row from before the derived-memory rule has no recorded scope, so such a document withholds the whole bank's learned memory. The clear does not wait for it.
- While any scope of a bank owes an invalidation, the whole bank waits to be consolidated (section 5, Derived invalidation). A replacement that waits on an unsettled retain therefore holds the bank's consolidation until Olo's supervisor restarts Hindsight.
- Finding a counterparty's gaps reads and verifies the content of each of their messages, so discovery and matching cost more as their record grows, like recall below.
- One old gap sends all of that counterparty's later mail to triage, and costs a participant pass for each message (A13). The product owner keeps this whatever the gap's age (Outstanding decisions).
- The recall gate computes the current rendering of every consolidated document in the scope recalled, one signal at a time, so recall costs more as a counterparty's documents grow.

### Carry-forwards

- **X2:** participants first, isolated and independently verified (decision A); the counterparty facts replacing the one-line summary (section 6); the model client and seam (decision B); automated-sender detection by whole tokens; a neutral name for the model key setting; the processed-signal record does not inherit the legacy `commitment_*` column names. Canonicalization (X2 Stage 2, increment 1) leaves to discovery: that every arrival order gives at most one work item; that on a representation upgrade a dismissed decision is judged again and an opened one keeps its work item at a new version (superseding a waiting proposal, never creating or closing one); and that a business-side upgrade runs the promise check once without duplicating a promise already recorded from that canonical signal. Added at its acceptance (obligations 4–8, section 11):
  - discovery judges on `basis()` and writes through `record_decision()` with its work effect;
  - every wait for content can end;
  - a failed identity settlement is recovered or counted as undecided;
  - `outside_parties` counts the combined message before it restricts email context;
  - discovery's own outputs keep Bcc isolation.
  The work-item and candidate-gathering foundation meets obligations 1, 2, 4, 7 and 8 for items, reasons and model requests (section 11, X2 work items). Still owed by the integrated discovery run: the promise check on an upgrade (3, with the commitment writer); every wait for content ending (5, with the backfill decision); counting a signal whose identity settlement failed as undecided, never complete (6: it already receives no decision); and Bcc isolation in handoffs (8, X3). Its remediation (section 11, X2 work items remediation) withholds a decision while any record's identity is pending or failed. Added at increment 2's acceptance (section 11):
  - no preparation turn is started, and no result accepted, for an item while any signal it answers has a decision owed;
  - the operator's view shows an absorbed item's handoff reason when its survivor is handed off with none (I13);
  - every caller of `apply()` passes the time used for gathering.
  X2 Stage 2 increment 3 leaves: the model clients' configuration in the worker's settings and their use by scheduled discovery; a calibration set and an approved threshold set before Jev may dismiss (U3, A5); per-decider miss rates and audit sampling of dismissals (I3); and the live verification listed in section 11.
  Commitment writing leaves: the scheduled run that calls it (`olo.promises.settle_owed`) after discovery's decisions, and that calls `olo.promises.settle_by_rule` whether or not discovery, a model or a budget is available (C20.4); the clock firing due signals from `due_commitments` (C8, C19.3, C20.2, A6, W8); and extraction and matching quality on labelled material.
  Added at increment 4's acceptance (section 11): due signals from current commitments only; and no production path that records a commitment without the writer. Its third obligation, the model build in each commitment outcome and each triage decision, is built.
  The activation boundary and missing information left to **increment 6** (built, with A44–A59 and their corrections, and accepted: section 11, the clock and the scheduled pass):
  - the clock's firing under A6, with cases 74–79 verified by firing: once for each commitment and due time, never for one due before activation, once and marked late for one settled after its due time;
  - case 178 verified by firing: once a purge has closed the replay a message owed, an eligible commitment for that counterparty fires. Increment 5 shows only that it is eligible;
  - case 111 verified by firing: a commitment marked late under A20's conservative reading fires exactly once, as an unmarked one does; and the firing record's precedence over the flag (A20): one whose due signal already fired on time is never marked late;
  - the scheduled run calling `olo.waits.tend` before discovery, with each source's retriever, whether or not a model or a budget is available;
  - the scheduled run that performs the restatements a purge left owed (A31), through `olo.discovery.restate` and from permitted evidence. They are recorded in `work_restatements_owed` and counted by health;
  - the owner's commands to approve a boundary and the retry policy and to declare a source lost or back, before any source is activated. The functions exist and refuse anyone but the bound owner;
  - not built there, since it needs labelled material: the quality in the labelled evaluation of the two requests A12 and A13 changed (`olo-promise-match/2` and `olo-triage-participant-gap/1`). Their live verification is done (`docs/olo/x2/LIVE_GAP_MATCHING_dd9ca4a8d4.md`); its finding L2 is corrected by A22.
  Added at increment 5's acceptance (section 11), none a defect in it:
  - before production use, the owner's restoration of a purged message, which reopens the replays the purge closed (A23, A10);
  - small corrections, made in increment 6: the Gmail paging test orders by record, not by start time; `conditions()` raised on a partly initialised database; a refresh folded into an operation older than the hundred listed. Two clock comparisons settle nothing and may stay: the consolidation count and the reconciliation report.
- **Before X3:** G1–G10, scoped separately, with no mandate to implement and their product choices open (Outstanding decisions).
- **X2 exit, beyond increment 6:** the labelled evaluation (miss and false-work rates for each decider, extraction, matching and triage quality), audit sampling of dismissals, Jev's calibration on `jev-1.16.0` and an approved threshold set, and the auditor's checkpoint.
- **X3, the dispatcher (A51.3, A52–A54):** the turn's launch and binding; the proof that a turn has ended, without which an unknown claim stops every further attempt; the worker's collection of claims and outcomes, and the `preparing` status; an item past its ceiling of attempts shown to a person; retries and failures shown in operation; the ceiling itself.
- **X3:** insufficient context never justifies a speculative action, and every context tool states the gaps of the record it reads (section 7, A12, A13, A17); preparation contexts withhold unsettled commitments (C19.3, C20.2), including from the counterparty timeline, whose exact reads state every version recorded; the internal-only owner-fact decision; the provider-record shape (I10), with discovery's two Calendar dependencies (only Calendar has a newest-revision reader; candidate gathering reads Calendar payload fields when rendering a signal); outcome phrases, scheduling rendering and provider wording move from shared memory and projection code into the action registry (I10); the shared-context rule for several participants (decision A); session identity by the documented handler contract or the specified fallback (A8). After a purge (A29–A33): preparation never reads withheld text; a proposal the purge superseded is prepared again from permitted evidence or not at all; missing wording never justifies a speculative proposal; and no reply is proposed in a thread whose subject no readable message shows. A reason a model drafted and the owner accepted is withheld like any other model text, once that surface exists (A29).
- **X4:** the registry-driven executor, planned as the security-critical rework it is; and no action carried out on a basis that is missing, unsettled or unresolved (section 7). It checks a proposal against A32 at the moment of acting, not only at approval, its own journal included. Whether a reply may be threaded by the provider's identifiers, with the subject passing through no model and no proposal, is decided here (A33).
- **Before X5 acceptance:** the extensibility test's scope.
- **Before unattended production, and at the next change to `olo/projection.py`:** that file decides by a time whether an operation the memory server does not know is one the present run sent (`submitted_at >= now`). It is to be decided by the order of Olo's records, the run's own mark, as A36 and A37 decide. Until then a clock that steps back between two runs can leave an earlier run's lost operation to one run more. It can only delay, by no more than the step, and settles nothing early (A41). Fable accepted this as debt outside increment 6, whose code it is not. With it, **case 306:** with the clock set back between two runs, the second run settles as lost an operation of the first that the server does not know. Until it is corrected, acceptance evidence lists `test_hindsight_recovery.py::test_a_restarted_server_loses_in_flight_work_that_is_then_resubmitted` as a known intermittent failure with this cause.
- **Housekeeping, unscheduled:** split `olo/projection.py` and remove its size waiver.

### Amendments register

Approved changes to this document since it was first committed, and where each is written. The decision records in section 10 keep their original wording.

| Amendment | Approved | Written into |
| --- | --- | --- |
| X1 remediation: opaque outcome identifiers; per-fact isolation holds; the executor's configuration read in place (Fable) | Product owner, X1 | Section 10, X1 |
| X1 technical remediation: one projection lease and a business-total budget; reassignment, ordering and ownership; canonical signal identity; business organisation identity (Fable) | Product owner, X1 | Sections 5 and 10, X1 |
| Recurring provider records (Fable) | Product owner, X1 | Sections 5 and 10, X1 |
| Decision A: participants | Product owner, 2026-12-13 | Sections 2, 5, 6 and 7; built in X2 and X3 |
| Decision B: worker generative calls; closes A1 | Product owner, 2026-12-13 | Sections 4 and 11; built in X2 |
| Decision C: owner entry route | Product owner, 2026-12-13 | Section 10, X1; built in X1 |
| A3: operator-established ownership of a provider record (Fable) | X1.1 mandate | Sections 3 and 5; built in X1.1 |
| Counterparty facts replace the one-line summary (Fable) | X1.1 mandate | Section 6; built in X2 |
| Participants first, with its own isolation verification (Fable) | X1.1 mandate | Section 10, X2 |
| X2 participants rulings: creation evidence, address dispositions and re-settlement; per-address operator settlement; Calendar attendees always hidden; decision A over A3; settled associations permanent, with the prior-holder date rule (Fable) | Product owner, X2 Stage 1 remediation | Sections 5, 6 and 11 |
| X2 participants final rulings: whole-signal ambiguity at first settlement only; Calendar creation evidence; no observed contact for a previously held address; historical attribution in the migration; an operator's decision attributes only the address it decides; re-settlement re-decides Calendar provider records; the superseded several-counterparties sentence of section 5 removed (Fable) | Product owner, X2 Stage 1 final remediation | Sections 5, 6 and 11 |
| X2 re-verification: migration as well as re-settlement re-decides a Calendar signal whose participants or provider-counterparty determination change (Fable's clarification of ruling 5); "already resolved" corrected to "already settled" in section 6, Ambiguous identity | Product owner, X2 Stage 1 re-verification remediation | Sections 5 and 6 |
| X2 replacement: Olo never replaces a Hindsight document in place; a document whose rendering changes in any fingerprinted attribute is deleted and then retained anew, a retain over an existing document is permitted only as a retry of the identical rendering, and every document confirmed before this rule is replaced once (Fable's replacement decision); Hindsight 1.2.1's delta retain recorded as verified, and three paths as pending verification | Product owner, X2 Stage 1 replacement remediation | Sections 5 and 11 |
| X2 unsettled operations: an operation is settled only by evidence from the server (the worker's own terminal status on an operation Olo did not cancel, the server not knowing it on a later poll, or, for a cancelled operation, a Hindsight start after the cancellation); while an unsettled operation names a document only a retry of the identical rendering may be sent, a changed rendering is neither deleted nor retained and a retirement is not final; on a budget stop Olo stops submitting and lets retains in flight finish, and cancels a retain only on timeout — this amends the X1 wording that outstanding work is cancelled at a budget stop (Fable's asynchronous-operation decision); Hindsight 1.2.1's operation, cancellation and recovery behaviour recorded as read and as run, with Fable's three server assumptions and their status | Product owner, X2 Stage 1 asynchronous-operation safety | Sections 5 and 11 |
| X2 derived memory invalidation: learned memory is current only by scope and recalled only while every consolidated document of its scope is in its current rendering and no invalidation of it is owed; replacing or retiring a consolidated document owes the invalidation of its scope, recorded before the deletion, which does not wait for consolidations; the scope's observations are cleared and confirmed absent once no consolidation of the bank is unsettled or listed, and only then is the bank consolidated again and its models refreshed; Olo never requests an unscoped consolidation; derived links may be incomplete; a budget stop cancels nothing, only retains are cancelled and only on timeout, and an overdue consolidation or refresh is reported — this amends the X1 budget and mental-model wording; the supervisor's configuration requirements (Fable's combined ruling) | Product owner, X2 Stage 1 derived memory invalidation | Sections 5, 10 (X1) and 11 |
| X2 derived-memory recovery corrections: a signal document whose signal is recorded as superseded is retired, while one merely not projected at present is kept, withholds its scope's learned memory and is named by health; the clear and learned recall wait for every deletion the scope owes, including a queued retirement of a document Olo does not track (whose scope is the whole bank); observations citing nothing left in a counterparty's scope owe the whole bank's invalidation, recorded before the bank-wide clear (Fable's disposition) | X2 Stage 1 derived-memory recovery corrections | Sections 5 and 11 |
| X2 Stage 1 acceptance at b333846c40 (code aef4b0cc34): check 4b accepted on deterministic tests and on real Hindsight with a stub model, its real-model precondition not exercised in two authorized runs, both runs recorded as INCOMPLETE; the property rests on scope invalidation (Fable's final disposition) | Product owner, X2 Stage 1 acceptance | Section 11 |
| X2 Stage 2 canonicalization: a message is one canonical signal from its first record onward, keyed by its source and provider message ID; content is authoritative once readable, judged and matched per mailbox; a signal's dispositions are the union of its records'; the processed record is keyed by canonical signal, states the representation and participants judged, and is reconsidered only on a representation upgrade or a settlement that adds a participant or ends ambiguity; one representation of a canonical signal is projected; the Bcc-asymmetry and duplicate-copy carry-forwards closed (Fable's canonicalization rulings R1–R16) | Product owner, X2 Stage 2 increment 1 | Sections 5, 6 and 11 |
| X2 work-item identity and multi-participant isolation: permanent item IDs, one opening per canonical signal, one answering item, atomic decision effects validated against basis and candidate versions, reconsideration, merge of equal audiences and the `merged` status, due-signal identity (W1–W8); audiences excluding Bcc recipients, separate shared and participant passes, the reach table, safe stop, audience changes, recipients, dismissal and hidden parties (M1–M8); the answering item chosen in the author's view with a fixed tie-break (S1–S3); versions keep their audience, expansion fails closed and is restated only from shared signals (E1–E7); explicit audience kinds and positive links (K1–K5). Triage names one answering item; "one call per signal" becomes one shared pass plus participant passes; a thread alone makes no candidate (Fable's rulings and follow-up rulings) | Product owner, X2 work items and candidate gathering | Sections 6 and 11 |
| X2 Stage 2, increment 1 acceptance with implementation a760bb40fc (recorded at a2feb72147): both Neon verdicts PASS; Fable's sign-off, accepting two implementation choices (no action on an unrecorded switch, no decision while waiting); eight discovery obligations, four of them new; the backfill decision left open (Fable's disposition) | Product owner, X2 Stage 2 increment 1 acceptance | Section 11 |
| X2 work items remediation: a survivor reads its whole merge tree and takes the absorbed item's identified addresses; reconsideration keeps the answering item and still runs the passes, so other items are informed, stopped or merged; an undetermined or hidden item is matched in the decision that identifies it, and a change of audience kind makes its decision owed; merge chains are written once and malformed answers are no answer; no decision while any record's identity is pending or failed; the answering item's version is checked when written; handoff-only items take no preparation status; relative days are calendar days. Linked provider records with no counterparty are stated, through the provider-record layer, only to those on the newest revision, with current state only (Fable's P1–P5 and T1–T6) | Product owner, X2 work items remediation | Sections 6 and 11 |
| X2 work items hardening: a newest revision the ledger refused withholds its record (P2); the stale check covers the signal's audience and what each request's view was shown (W5); T6 owes nothing while the signal waits; a reconsidered item's decision is "reopened" by the items merged with it only | Product owner, X2 work items hardening | Sections 6 and 11 |
| X2 Stage 2, increment 2 acceptance with implementation 8e82474d46: both Neon verdicts PASS; Fable's sign-off, accepting six implementation choices; the full Linux suite on that commit; E3 corrected so that expansion is written by the signal's reconsideration decision; three new obligations (no preparation while a decision is owed, merged handoff reasons for the operator, one judgement time); the commitment-to-several-participants and backfill decisions left open (Fable's disposition) | Product owner, X2 Stage 2 increment 2 acceptance | Sections 6 and 11 |
| X2 Stage 2 increment 3, model access: the provider-neutral generative client (decision B) and the pinned Jev client with allowlist, key file and budgets; Jev and triage behind discovery's judging and writing interfaces; Fable's I3 ruling U1–U7 with versioned threshold sets and a decision-evidence record; I3's check, the Jev section and the triage section reworded as Fable directs | Fable's I3 ruling; X2 Stage 2 increment 3 mandate | Sections 4, 6, 9 and 11 |
| X2 Stage 2 increment 3 remediation: request options limited to a checked, frozen list; every model attempt admitted against the day's budget and settled by how it ended; bounded replies; a triage dismissal carries its reason; the promise answered on exactly the business's messages; per-candidate conclusions and the decision recorded | Both Neon reviews of `72ab98fd02`; X2 Stage 2 increment 3 remediation mandate | Sections 6 and 11 |
| X2 Stage 2, increment 3 acceptance with implementation `72f004ccd1` and live evidence `8a097c0f50`: both Neon verdicts PASS; Fable's sign-off, accepting five implementation choices; the full Linux suite on that commit; Jev's pin moved to `jev-1.16.0` before calibration; four hardening notes; four new obligations (the worker's reasoning setting or output limit, a refused attempt leaves the signal undecided, the shared generative account, reporting Jev's unavailability); the disposition corrected: without a threshold set Jev cannot dismiss, but triage can | Product owner, X2 Stage 2 increment 3 acceptance | Sections 6 and 11 |
| X2 commitment writing: a commitment has one counterparty and a promise to several people is one for each; the `retracted` status; a commitment's source is the signal of each version; a shared extraction and a matching pass per counterparty; when the writer is owed, its order, its single outcome and stale check; re-derivation, support and retraction; a change of direction as a reconsideration trigger, recorded with the decision; unresolved promisees; late arrivals replayed for the affected counterparty, whose commitments are unsettled until then; the open decision on a commitment made to several participants closed (Fable's C1–C19) | Fable's rulings C1–C14, clarifications C15–C19 and C19.1–C19.5; X2 commitment writing mandate | Sections 4, 5, 6, 9 and 11 |
| X2 commitment writing, support: an outcome records what its message asserts of each commitment and whom it covered; a commitment's state, now or as of a message, is derived from the standing assertions, and a version is written only when it changes; a change to a message's support replays the later messages even when the current state is unchanged; a party who left a message holds the later ones back until that is settled; a visible party's blind-copied address is not shown to the writer. C19.1's third point, and the wording of C7, C10, C16 and C17, replaced | Fable's C19.6 and its clarification; Neon's audit of `5155abecda` | Sections 5, 6 and 11 |
| X2 commitment writing, current authority: what a message asserts counts only while its records say it is the business's and addressed to that counterparty; their commitments, and what was learned about them, are withheld from the moment they do not; an invalidation written by code alone, independent of discovery, models, budgets and order, takes the assertions back and owes the replays; nothing derived or stored rests on an unsupported assertion. C9, C10 and C14's wording on departures and direction replaced; a repeat asserting nothing confirmed | Fable's C20.1–C20.7; Neon's audit of `9980fd3485` | Sections 5, 6 and 11 |
| X2 Stage 2, increment 4 acceptance with implementation `89ef80efcb` and evidence `eddcb422c0`: three final Neon verdicts PASS; Fable's disposition, accepting nine implementation choices; the full Linux suite on that commit; live integration verified and kept apart from unmeasured quality; each outcome required to record the generative model's build when the provider reports it; two further obligations (due signals from current commitments only, no commitment without the writer); the disposition corrected: the Jev pin is already decided as `jev-1.16.0` | Product owner, X2 Stage 2 increment 4 acceptance | Sections 6 and 11 |
| Activation boundary, waits and gaps: history is ingested for context and commitments and opens no work of its own; one owner-approved boundary for each source; an approved retry schedule and quiet period, an unresolved state that stops blocking, and reopening on arrival; gaps told privately to each reader and concluded across by no one; validated answers used again for an identical basis; the clock limited to due times since activation; insufficient context never justifying speculative action, carried into X3 and X4. The backfill decision closed. I2, I3, I13 and R3's wording amended | Product owner's policy of 2026-12-20; Fable's rulings A1–A19 | Sections 3, 5, 6, 7, 9, 10 and 11 |
| Model-build recording extended from commitment outcomes to triage decisions, both before the labelled evaluation: each requires reproducible model provenance | Product owner, 2026-12-20, with the publication of increment 4's acceptance | Sections 6 and 11 |
| Remediation of `57da28c2b0`: A16's identical basis restored in full, covering everything a request showed, and W5's stale check with it; late marked for a commitment withheld across its due time under C20; instants validated on approvals and source declarations; an owner's purge known only by its recorded purge; escalation by each wait's own end; a sole Bcc recipient's unresolved promisee as their gap; no triage record in the shared evidence for a pass asked about no candidate | Both Neon reviews of `57da28c2b0` (B1, M1, N1, NB1–NB4); product owner's remediation mandate on `bfeecedddd` | Sections 6 and 11 |
| A20: the late flag may overstate and never understate; attribution only, with no asserted start, counts labelled upper bounds, superseded by a firing record from Increment 6. A21: Jev is never shown a gap fact; it goes to the participant's triage request and the matching pass. A12 and A17 amended | Fable's disposition on two choices at `66fac185a5` (A20, A21); product owner's mandate on `2b4492f662` | Sections 6 and 11 |
| A22: shared triage's "cannot tell" with an empty or whitespace-only statement opens work under the neutral statement, recorded as supplied by rule; "work" with no statement and a missing or malformed statement field still refused; the prompt unchanged. Jev's run-to-run variation made a calibration obligation | Fable's ruling A22 on live finding L2 at `dd9ca4a8d4`; product owner's mandate on `e13229b29f` | Sections 6, 9 and 11 |
| Purge order: whether the owner's purge followed a stored copy is read from the audit log's order (the batch that stored it against the purge), not from wall-clock instants. A purge recorded while the source is asked removes what it returns. The intermittent `test_content_the_owner_purged_is_never_fetched_back` traced to a wall-clock step back, reproduced deterministically and corrected | Product owner's mandate to investigate the intermittent purge failure on `6ee0e57430` | Section 11 |
| A23, A24: a purge is a standing fact about a message, which no ordinary operation undoes, while its metadata keeps updating and content never held is outside it; content returned across a purge is never committed, and its wait ends as purged; ties favour the purge. Removing a returned copy in a later transaction, as the row above records it, is withdrawn | Fable's rulings A23–A24; product owner's mandate on `cecbf7d19d` | Sections 6 and 11 |
| A25: no purged content survives an upgrade; a reconciliation by code at a build's first start and at every worker run removes what an earlier build stored again, each removal audited against its purge. With it, on A23: a copy already lost at the purge is covered; calendar revisions are told apart by the provider's marker and the kept digest, the purge winning where neither settles it; the records kept hold no text a person wrote | Fable's disposition on `776d086e53`; product owner's mandate on it | Sections 6 and 11 |
| A26–A28: a purged message's subject, title, place, notes and file names stay in its records and are withheld from every reader; the wording that a kept record holds no text a person wrote, in the row above, is withdrawn, and file names are recorded again for every message; an event is the provider's identifier across the calendars of one source; no build from before A23 may run on an upgraded database | Fable's disposition on `3fbac2a5d2`; product owner's mandate on it | Sections 6 and 11; `docs/olo/README.md` |
| A29–A35: what a pass wrote from a purged message before the purge is withheld by provenance, to the end of the chain; commitments, items and decisions keep their structured record; a commitment's wording is its last setter's or the fixed form; restatements are owed, and affected pending proposals superseded; a purged message's memory document is retired. The known limitation that A26 does not cover such text is withdrawn. Whether a purge erases what memory learned is left to the product owner | Fable's rulings A29–A33 and A34–A35 on `7fe8c1f8ac`; product owner's mandate on them | Sections 6 and 11; `docs/olo/README.md` |
| A36: an owed mental-model refresh is settled by the confirmed completion of an operation requested after it was recorded, in the order of Olo's own records, and never by comparing times, which replaces X1's rule. A34 corrected: without a list, a text is reached through a commitment if the rules would have shown it to that pass, whatever the pass is called. A10 clarified: a code record that covers no one is not coverage. The closing of a purged message's replay, the treatment of an earlier build's text and the owner's typed reason are confirmed | Fable's rulings on `6d9bea7aa8`; product owner's mandate on it | Sections 5, 6 and 11 |
| A37–A43: which restart settles a cancelled operation is decided by the order of Olo's records and by the process the operating system shows to be answering, never by a time; this replaces the evidence recorded with the asynchronous-operation decision. A host restart settles too, by the boot identity. Operations cancelled before this rule wait again. No build from before it may run on an upgraded database, which extends A28. Olo gains no authority to restart anything | Fable's ruling on Technical Neon's B1; product owner's mandate on `cb7b7f9282` | Sections 5, 6 and 11 |
| X2 Stage 2, increment 5 acceptance with implementation `ef14aad96e` and evidence `e96a08c959`: both final Neon verdicts PASS; Fable's disposition, confirming seven implementation choices; two full Linux suites on that commit, the first with one failure unrelated to the change; deployment restricted and unattended production use not yet supported; the decision register corrected by the product owner's six clarifications of 2026-12-22; G1–G10 kept outside it | Product owner, X2 Stage 2 increment 5 acceptance | Section 11 |
| A44–A59 with A44.1, A51.1–A51.3, A54.1 and A57.1–A57.4: nothing fires, and no due signal is decided, over an observed message Olo has not finished reading, which amends A6; due signals for unanswered threads under an owner-approved policy for each source; the dispatcher's queue, claim, budgets and refusals, with no launcher in X2; provider records' due times left to X3; a job's result says what happened; each pass divided among retrieval, retries and fresh work, with no starvation; projection's lag accepted while withholding stays immediate; an expanded item with nothing readable takes the neutral wording by rule. Of the ten choices declared with `51e71ea7fb`, the first and the second half of the seventh are withdrawn, the fourth is replaced in part, and the fifth keeps its order and its limit but not its starvation | Fable's rulings A44–A59 on `51e71ea7fb` and their clarifications; product owner's mandate on `f9aa8f518c` | Sections 3, 6, 7, 10 and 11; `docs/olo/README.md` |
| A44.2, A47.1 and A57.5–A57.7 with A57.6.1–A57.6.5: a source the owner has not activated holds no clock, and what it holds unread is a gap; a late earlier message holds a thread's firing only until it is decided; unused time passes only to fresh work, which replaces the last sentence of A57.1; a first failure is the work's own only by a usable answer to another piece in the same pass, in either order; work that failed before has a fixed ceiling of the day's budget. Ten of the fourteen choices declared with `d41b7d120b` are confirmed, and four (1, 2, 5 and 7) corrected | Fable's disposition on `d41b7d120b` and his clarification of A57.6; product owner's mandate on `af905482cd` | Sections 6 and 11; `docs/olo/README.md` |
| A44.3, A57.6.6, A57.7.1–A57.7.4 and A57.8: an unactivated source holds back no commitment, which amends C18's order; whose failure a failure is, and the run of three, are judged within one kind of work; the ceiling of the day's budget stops retries and only slows work whose failure is no one's, which replaces case 291; work that failed before takes one turn in four until the service is shown to answer, which amends A57.4 and replaces the order of A57.6.4. Of the twelve choices declared with `e0cba85e96`, ten are confirmed, the sixth corrected and the twelfth replaced in part. The clock comparison in `olo/projection.py` is carried forward with case 306 | Fable's disposition on `e0cba85e96`; product owner's mandate on `eb7b3d26fb` | Sections 5, 6 and 11; `docs/olo/README.md` |
| X2 Stage 2, increment 6: Fable's acceptance of `057b9a2ecf`, subject to one closing commit. A56.1: a pass that left work unasked at one of its own limits is partial, and health says which limit. The bound of A57.7.3 holds only for work that failed before. Case 304 states both its readings. The four choices declared with `057b9a2ecf` are confirmed, the third with its wording corrected. A day's budget used up by a long outage is accepted for X2. Carried forward: the clock comparison in `olo/projection.py` with case 306; five earlier single test failures, unexplained and not seen again; the 242 findings of `scripts/check`, none new; the obligations of X3 and X4. `olo/canonical.py` passing `source` needs no change | Fable's closing disposition on `057b9a2ecf`; product owner's mandate on `be406b51cc` | Sections 6 and 11; `docs/olo/README.md` |
| X2 Stage 2, increment 6 acceptance with implementation `dca3b346c2` and evidence `73a3142b28` (and `be406b51cc`, for `057b9a2ecf`): both original Neon verdicts PASS; Fable's disposition, whose one condition the closing Technical Neon PASS meets; two full Linux suites on the accepted commit; the Hindsight stub probes inherited from `057b9a2ecf`; limitations, known debt and X2's remaining obligations kept as they stood; no publication or production use authorised | Product owner, X2 Stage 2 increment 6 acceptance | Section 11 |
