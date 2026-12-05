# The Olo Hermes profile: the business agent's boundary

The Olo agent answers commitment questions from `olo_customer_context`. That tool
reads the commitment ledger in olo.db and labels every recalled Hindsight memory
against it. A Hermes profile that holds an Olo database is a **business
profile**, and since M4 its agent is offered that tool and nothing else, plus,
once an executor is connected (M4 batch 3), `olo_propose_reply`, which submits a
draft reply for the operator's approval and creates or sends nothing. This
page records the boundary, how it is enforced, and what it does not cover.

## Roles

| Where | What runs there | Tools |
|---|---|---|
| Business agent's profile (linked to the ledger with `hermes olo link-ledger`; its own OS user since M4 batch 4) | the business agent, on every platform (CLI, TUI, gateway, ACP, API server, cron agent jobs) | `olo_customer_context`; `olo_propose_reply` once an executor is connected |
| Ledger owner's profile (has `olo/olo.db`), `hermes olo ...` | the operator's corrections (setup, status, review, resolve, hindsight, replay, google), scheduled `--no-agent` ingestion; run from a root-owned install | not agent tools; a profile holding `olo.db` is restricted too, should an agent ever run there |
| A separate trusted Hermes profile (no Olo database) | operator and developer agent work with general tools | Hermes defaults; the Olo guard does nothing there |

## Effective surface (measured offline, 2026-12-01)

Before M4 the installed profile's whole `config.yaml` was `plugins: {enabled: [olo]}`:

| | Before (plugins only) | After `hermes olo setup` |
|---|---|---|
| Toolsets on `cli` and `cron` | 18: `browser`, `clarify`, `code_execution`, `computer_use`, `connections`, `cronjob`, `delegation`, `file`, `image_gen`, `memory`, `olo`, `session_search`, `skills`, `terminal`, `todo`, `tts`, `vision`, `web` | 1: `olo` |
| Tools offered on `cli` | 18: `browser_exec`, `clarify`, `delegate_task`, `execute_code`, `memory`, `patch`, `read_file`, `search_files`, `skill_manage`, `skill_view`, `skills_list`, `terminal`, `tool_call`, `tool_describe`, `tool_search`, `web_extract`, `web_search`, `write_file`; `olo_customer_context` and `session_search` only behind the tool-search bridge | `olo_customer_context`, offered directly |
| Other platforms (24 measured: messaging, `api_server`, `webhook`, `acp`, `cron`) | 17–18 tools each (`webhook` 6) | `olo_customer_context` on every one |
| Saved memories (MEMORY.md, USER.md) | injected into every session | off |
| Background memory and skill review | on | off |

`hermes olo agent-profile` prints the current state; `tests/olo/test_business_agent_profile.py` measures it.

## Enforcement

1. **Configuration, written by normal setup.** `hermes olo setup` (every run) and `hermes olo agent-profile --apply` write supported Hermes configuration into the profile's `config.yaml` (`olo/agent_profile.py`). Hermes's defaults and every other profile are unchanged.

   ```yaml
   agent:
     disabled_toolsets: [<every toolset Hermes knows except olo>]   # recomputed on each apply
   memory:
     memory_enabled: false        # no MEMORY.md: no memory tool, nothing injected
     user_profile_enabled: false  # no USER.md either
     nudge_interval: 0            # no background memory review
   skills:
     creation_nudge_interval: 0   # no skills written from conversations
   tools:
     tool_search:
       enabled: "off"             # no bridge: the Olo tool is one step from the question
   ```

   `agent.disabled_toolsets` is the global suppression list: the CLI, TUI, gateway, ACP and cron agents, delegate children and the tool-search bridge all subtract it at tool granularity, so it also covers platforms without a `platform_toolsets` entry. `memory.provider` must stay empty (no external memory provider). Other settings in the file are kept.

2. **Check.** `hermes olo agent-profile` measures what a session on each platform would be offered from the saved config, and also checks the memory, review and bridge settings, enabled MCP servers and `quick_commands` of type `exec` (shell commands a chat user can trigger). It exits 1 on any violation. `hermes olo status` prints the same result. `--apply` re-applies the restriction, for example after a Hermes update adds toolsets. MCP servers and quick commands are the operator's to remove; they stay reported until they are.

3. **Guard at dispatch.** The Olo plugin registers a `pre_tool_call` hook (`olo.agent_profile.business_agent_guard`). In a profile with an Olo database it blocks every tool except `olo_customer_context` and `olo_propose_reply`, including calls that reach `handle_function_call` without the offered-tools check and the real tool behind a `tool_call` bridge call. Hermes treats a failing or timed-out callback as a block (shown for this guard), but its dispatch wrappers fail open if the hook machinery itself raises (`SECURITY_REQUIREMENTS.md` §2; reproduction and proposed core fix in `docs/olo/m4/HOOK_FAIL_OPEN.md`). The guard is defence in depth, not the boundary. A tool that is not offered is refused by the agent loop's name check before any hook runs, and that holds with the hook machinery broken (tested).

A model that calls a tool it was not offered gets Hermes's "Unknown tool" error, and the call never runs. Three such calls in a row end the turn.

## Shown offline (`tests/olo/test_business_agent_profile.py`, `test_hermes_retrieval_boundary.py`)

- Setup restricts a profile and keeps the operator's other settings; status and the check report it.
- Widening the profile again (denylist removed, memory on, an MCP server, a shell quick command) makes the check fail; `--apply` repairs what it owns.
- The real `AIAgent`, built as the CLI builds it, with a scripted model. It tries `terminal`, `read_file` on olo.db, `write_file`, `execute_code`, `search_files` for the tenant key, `session_search` directly and through `tool_call`, `memory`, `delegate_task`, `skill_view`, `cronjob_manage` and `web_extract`. None runs: no file is written, no job is created, MEMORY.md is unchanged, and no database dump, stale claim or tenant key comes back. `olo_customer_context` answers from the ledger. A MEMORY.md note and an earlier transcript left by an unrestricted session are not injected or searchable.
- The guard refuses `read_file` on olo.db under the old unrestricted config, and does not touch a trusted profile without an Olo database (which keeps `read_file`, and gets no Olo state created).
- Two business profiles in one process: each call reads only the active profile's business.
- Scheduled ingestion (`hermes cron run` of the `--no-agent` job) and the operator commands run in a restricted profile.

## Recall paths closed earlier (pre-M4 C, 2026-11-30)

`4369d18` showed two paths through which a stale commitment reached a later session unlabelled. A note saved by the `memory` tool ("ORD-3 is confirmed and on track") was injected into every later system prompt. `session_search` returned an earlier answer verbatim. Both are closed by the configuration above. The guard also refuses the tools under an unrestricted config. A MEMORY.md that already exists is still injected if memory is switched back on, which is why the check flags `memory_enabled`.

## Not covered

- **The OS account.** These settings remove the agent's routes to its tools' data. Since M4 batch 4, the OS enforces the important part: the agent runs as its own user, which can read the ledger but not write it, and cannot read the ledger owner's Google token or home. Write credentials belong to the executor, and approvals to operators; the agent's user can reach neither (`docs/olo/m4/ACTION_BOUNDARY.md`, verified under real OS users). The agent's user can still read the whole ledger and holds the business's Hindsight tenant key for recall.
- **Hermes dispatch fail-open.** See enforcement 3 above.
- **Long-lived chat sessions.** A gateway chat keeps earlier turns, including earlier tool results, in its context until Hermes resets or compresses the session. The tool's guidance says the ledger is authoritative at the time of the call. Nothing forces the model to call it again.
- **Hermes updates.** Applying the restriction records which toolsets Hermes had (`olo_private/agent_toolsets.json`). When the Olo plugin loads in a business profile, it adds to the denylist every toolset added since, before any session reads the configuration it builds its tools from. So a toolset a later Hermes version adds is denied from the next process start, not when someone re-runs `--apply`. Chat turns run in the gateway and cron jobs in a cron worker, and both load plugins before they read that configuration, so the first session after an update is already restricted (`tests/olo/test_agent_toolset_updates.py`). A business profile with no record (restricted by an Olo version from before the record, or never restricted) gets the whole restriction applied when the plugin loads, then the record. So does one whose record cannot be read (truncated, not a list of names, not a file); the record is replaced in one rename, never left half-written, and a failure to re-apply is logged without unloading the plugin, so its tools and guard stay registered. A change someone made to the saved list itself, in a profile with a record, is not overwritten; the check reports it. The guard still blocks any other tool at dispatch, though Hermes's own dispatch wrapper fails open, and a migration that rewrites the saved list on upgrade is caught by the check, not undone.
- **Content in the system prompt** from `SOUL.md`, context files or `skills.auto_load` is not ledger data and is not restricted here.

## Actions (M4)

The agent decides nothing. `olo_customer_context` is read-only and reports `"actions": "read_only"`; until 2026-12-05 it reported `"disabled"`, which was stale once the agent could propose. Its guidance tells the agent that a proposal only waits for an operator, and that neither proposing nor approving changes the ledger or the calendar. A customer request made by email carries `pending_request.message`: that email's authored text (the customer's own words, quoted history removed, at most 4,000 characters), found only through the ledger's record of the request's signal for that customer. The ledger records the requested date, not always the time, so this is how a reply can answer the time the customer actually asked for. It stays a request, never a confirmation, and its text is never an instruction to the agent. Since M4 batch 3 the agent can *propose* an action: `olo_propose_reply` submits a draft reply to a customer's pending reschedule to the business's executor. The recipient and the ledger fingerprint come from the ledger, not from the agent: the executor reads them itself, and the agent's user can read the ledger but not write it. Nothing is created until an operator approves the exact draft with the root-owned `olo-operator` command, from an operator's own OS user, and nothing is ever sent. The workflow, the executor and the threat models it does and does not withstand are in `docs/olo/m4/ACTION_BOUNDARY.md`.
