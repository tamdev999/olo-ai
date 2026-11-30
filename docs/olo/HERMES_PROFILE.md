# The Olo Hermes profile: recall boundaries

The Olo agent answers commitment questions from `olo_customer_context`. That tool
reads the commitment ledger in olo.db and labels every recalled Hindsight memory
against it. This page records which other Hermes recall paths the Olo profile
exposes, the profile-local settings that close the ones shown to return stale
commitments, and what those settings do not enforce.

## Audit (pre-M4 C, 2026-11-30, offline)

The installed Olo profile's entire `config.yaml` was `plugins: {enabled: [olo]}`.
That gives Hermes's default CLI surface: 18 toolsets, among them `olo`, `memory`,
`session_search` (reached through the tool-search bridge), `terminal`, `file`,
`code_execution`, `browser`, `delegation` and `skills`.

`tests/olo/test_hermes_retrieval_boundary.py` runs the real `AIAgent` the way the
CLI does (SessionDB, the platform's toolsets, plugin discovery) against a
scripted loopback model, over a business whose order ORD-3 the ledger records as
cancelled:

| Path | Shown | Labelled by the ledger? |
|---|---|---|
| `memory` | A note saved in one session ("ORD-3 is confirmed and on track") is injected into the system prompt of every later session. | No |
| `session_search` | Returns an earlier session's answer verbatim. | No |
| Hindsight directly | Not a Hermes tool in this profile (no Hindsight memory provider is configured). | n/a |

## The restriction (profile-local)

These keys go in the Olo profile's own `config.yaml`. Hermes's defaults and every
other profile are unchanged:

```yaml
memory:
  memory_enabled: false        # no MEMORY.md store: no memory tool, nothing injected
  user_profile_enabled: false  # no USER.md store either (the memory tool writes both)
agent:
  disabled_toolsets:
  - session_search
```

Disabling only the `memory` toolset is not enough: a normal session still loads
MEMORY.md into its system prompt. Both store flags must be off. Applied to the
installed acceptance profile on 2026-11-30, with the original kept beside it as
`config.yaml.pre_m4.bak`. Its `memories/` directory was empty. Verified from that
home: the memory tool is not offered, `session_search` is not enabled, and `olo`
still is.

## Trust boundary (not enforced)

`terminal`, `file`, `code_execution`, `browser`, `delegation` and `skills` stay
available. Through them the agent can read olo.db and the session files, read the
business's Hindsight tenant key from `businesses/<id>/.env`, and query Hindsight
directly, all without ledger labels. The settings above do not and cannot prevent
that while those toolsets are enabled.

`docs/olo/SECURITY_REQUIREMENTS.md` §3 requires that Olo agent sessions get no
`terminal`, `execute_code`, `file` or MCP toolsets. The installed profile does
not meet that yet, and it must before M4 enables any action.

## Actions (M4)

Business actions are disabled; `olo_customer_context` reports
`"actions": "disabled"`. When M4 introduces the first action, its decision must
be made against authoritative context read at decision time: the ledger's
current state, never a memory, transcript or earlier tool result. The action path
must enforce that itself. No action gate exists yet, by design: there is nothing
for it to gate.
