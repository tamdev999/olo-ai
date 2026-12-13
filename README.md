```
  ██████╗ ██╗      ██████╗      █████╗ ██╗
 ██╔═══██╗██║     ██╔═══██╗    ██╔══██╗██║
 ██║   ██║██║     ██║   ██║    ███████║██║
 ██║   ██║██║     ██║   ██║    ██╔══██║██║
 ╚██████╔╝███████╗╚██████╔╝    ██║  ██║██║
  ╚═════╝ ╚══════╝ ╚═════╝     ╚═╝  ╚═╝╚═╝
```

# Olo AI

**Autonomous business AI, built on Hermes Agent**

**Developed by SMB Automation Research LLC — Miami, Florida, USA**  
**Website:** [meetolo.ai](https://meetolo.ai)

Olo AI is a promptless autonomous operating system for small businesses, built on Hermes Agent, the open-source AI agent created by Nous Research. It continuously observes business activity, understands the business and its relationships, discovers work on its own, prepares the appropriate action, obtains approval, executes, and verifies the outcome.

The architecture is governed by one document: [`docs/olo/SPECIFICATION.md`](docs/olo/SPECIFICATION.md). Where anything in this repository disagrees with it, the specification wins.

> **Development status:** Olo AI is in early development. The architecture below is the target; **most of it is not implemented yet**. See [Current milestone](#current-milestone).

---

## Foundations

| Foundation | Role |
| --- | --- |
| Hermes | Agent runtime and orchestration: scheduling, agent execution, model access, tools, skills, profiles, hooks, gateways |
| Hindsight | Persistent memory: retention, retrieval, entity relationships, temporal understanding, consolidation, reflection |
| TypeSafe's Jev | Inexpensive structured decisions: whether work exists, how signals relate, what is urgent |
| A generative model | Contextual reasoning, language understanding, writing and preparation |

Olo extends Hermes and Hindsight; it does not modify the Hermes core.

## Governing principles

- **Models determine meaning.** Relevance, intent, correlation and business judgement belong to Jev and the generative model.
- **Code maintains facts and guarantees.** Collection, storage, retrieval, validation, permissions, approval and execution are deterministic.
- **No semantic gates in code.** No code interprets natural language, routes by wording, or selects an action.
- **Authority is explicit, with one writer.** Every piece of information has one authoritative home; the worker is the only writer of Olo's authoritative database.
- **Approval is intentional.** Nothing acts on the outside world without an approval of the exact proposal.

---

## How Olo operates

Olo is one loop: observe, decide whether there is work, prepare it, get approval, act, and learn the outcome by observing again.

1. **Collect.** Adapters, run by Hermes cron, turn provider changes into signals and store the originals.
2. **Identify.** Each signal is resolved to a counterparty from verified identifiers.
3. **Canonicalize and gather.** Code reduces raw records to canonical signals and gathers candidate context. It interprets nothing.
4. **Decide attention.** Jev answers a small, fixed set of typed questions about whether there is work and how it relates to existing work.
5. **Resolve uncertainty.** Anything Jev is not confident about goes to one generative triage call.
6. **Prepare.** A preparation agent, bound to one work item, reasons over context and ends in exactly one outcome, such as a proposal.
7. **Approve.** Proposals wait for an approver.
8. **Execute and verify.** The executor performs exactly what was approved, once, and confirms the result against the provider.
9. **Return.** The outcome comes back as new signals and is remembered.

---

## Current milestone

Development follows the specification's roadmap (section 10): X0 → X0.5 → X1 (memory foundation) → X2 (work discovery) → X3 (generic preparation and the action registry) → X4 (approval, execution and verified outcomes) → X5 (Gmail and Calendar proofs of concept; acceptance). Each milestone ends in an independent audit.

X0.5 (the audited baseline) and X1 (the memory foundation) are accepted. The current work is **X1.1, foundation refinalization**: corrections from X1's final adversarial reviews and a consolidated specification, awaiting independent verification and the product owner's acceptance; X2 does not start before it. Collection, identity, storage, provider records, the counterparty and business memory banks with their authority rules, and the approval-gated executor exist today; work discovery, Jev, generic preparation and the action registry do not.

Developer documentation: [`docs/olo/README.md`](docs/olo/README.md).

---

## Hermes foundation

Olo is being developed **from Hermes itself**, not as a separate application that merely connects to Hermes. We intend to preserve useful Hermes capabilities and upstream compatibility, extending existing functionality wherever practical.

Hermes provides the underlying agent ecosystem, including its CLI and gateway, tools, scheduling, skills, memory interfaces, and delegation mechanisms. Olo-specific features will be added and verified incrementally. Existing `hermes` commands and upstream installation instructions should not be represented as an Olo-specific release or installer until that behavior is implemented and tested.

For upstream documentation and installation instructions, see [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent).

---

## Project and attribution

**Olo AI** is developed by **SMB Automation Research LLC**, a company based in Miami, Florida, USA.

Built upon **Hermes Agent by Nous Research**. Hermes's original copyright notices and applicable open-source license terms must be retained. See the repository's `LICENSE` and upstream project for details.