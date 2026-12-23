# Olo AI — Developer Guide

Olo AI is a business-focused extension of Hermes Agent and Hindsight. What Olo is,
how it is built and the order in which it is built are set by the governing
specification, [`SPECIFICATION.md`](SPECIFICATION.md); where an older document in
this folder differs, the specification wins.

This guide covers the foundation every later milestone builds on: signal
collection from configurable adapters on a cron schedule, storage, the run store
and the commands below.

---

## Quick start (25 signals in a fresh temp home)

```bash
# From the olo-ai repo root
source ./activate   # or .\activate.ps1 on Windows

export HERMES_HOME="$(mktemp -d)/hermes-home"

# Install the Olo plugin
mkdir -p "$HERMES_HOME/plugins"
ln -s "$PWD/olo/hermes_plugin" "$HERMES_HOME/plugins/olo"
hermes plugins enable olo

# Initialise the DB and install the cron shim
hermes olo setup --source synthetic

# Create the cron job
hermes cron create "15m" \
  --name olo-synthetic \
  --script olo_monitor_synthetic.py \
  --no-agent --deliver local

# Fire once
hermes cron run <job-id>

# Verify
hermes olo status
```

After `cron run` completes you will see 25 signals, checkpoint `"25"`, and
one `succeeded` run in `hermes olo status`.

---

## Running the tests

```bash
# Unit and integration tests only (no subprocess E2E):
export HERMES_HOME="$(mktemp -d)/hermes-home"
export HERMES_RUNTIME_DIR="$(mktemp -d)/hermes-runtime"
export HERMES_PYTHON="$PWD/.venv/Scripts/python.exe"   # Windows
# export HERMES_PYTHON="$PWD/.venv/bin/python"          # POSIX
scripts/run_tests.sh tests/olo/
```

All tests must pass with zero failures and zero flaky retries.

---

## Core-diff guard

`scripts/olo/check_core_diff.sh` verifies that no Hermes core file has been
modified since the pinned base commit `f65af53f`. Run it before every push:

```bash
bash scripts/olo/check_core_diff.sh
```

Exit codes: `0` OK, `1` core change found, `2` base not in this clone.

---

## CI

`.github/workflows/olo-guard.yml` runs the guard and `tests/olo/` on every PR
and push to `main` or `olo/**` branches. **This workflow will not trigger while
GitHub Actions is disabled on the repository.** That is expected; the same
checks run locally and in `tests/olo/`. Enabling Actions is BBC's decision.

The `actions/checkout` step is pinned to full commit SHA
`11bd71901bbe5b1630ceea73d27597364c9af683` (v4.2.2) per Hermes F17 policy.

---

## Limitations and known constraints

### Audit triggers are not tamper-proof

The `audit_no_update` and `audit_no_delete` SQLite triggers protect the
`audit_events` table against accidental modification from application code.
They are **application-level protection, not tamper-proof auditing**: anyone
with write access to `olo.db` can drop the triggers and modify the table.
Stronger integrity (hash chaining, external append-only log) is a future-
milestone decision. See `docs/olo/SECURITY_REQUIREMENTS.md` §6.

### Lease TTL

The default lease TTL is 900 seconds. This must exceed the slowest single
`fetch()` call an adapter may make. If you implement a slow adapter (e.g. one
that calls a rate-limited external API), set a longer `lease_ttl` explicitly
in `run_source()`. Document the expected worst-case fetch latency in the
adapter's docstring so operators can size the TTL correctly.

### GitHub Actions disabled

Actions is currently disabled on this repository. The `olo-guard.yml` workflow
exists but will not run on GitHub until Actions is re-enabled by BBC. All the
same checks run locally and in `tests/olo/`.

---

## Work: the scheduled pass

After each source's collection, whether or not it succeeded, the worker makes one pass over what
the business's records leave owed (`olo/work/`). It takes back commitments no message supports,
asks sources again for missing information, restates work items that need it, decides every
message that is owed a decision, writes commitments, and fires a due signal once for each open
commitment whose time has come and each conversation silent for as long as the owner said. Two
passes never run at once.

A pass starts nothing new after 20 minutes. Asking for missing information, and trying again what
failed before, may each take a quarter of that and never more; the rest is for new messages. What
failed before takes one turn in four, so newer mail is reached past a message no model can answer. It
also has a quarter of the day's generative budget. Past that, a message that fails for
a cause of its own waits for the next day, and any other is asked again one at a time in each pass
until the service answers. What is left waits for the next pass, and the rules and due signals run
in every one. The source is not collected again until its pass has ended.

**What the job's result means.** It fails (exit 1) when something is broken: a step raised an
error, a model section is refused or missing, or the model's service gave no usable answer to one
kind of work in the pass (decisions, commitments or statements): it did not reply, refused every
request, or answered nothing Olo could use. The message names the kind and what came back.
A `budget_usd_per_day` too small for a single request fails it too, and says so. If some messages
are answered and one is not, that one is tried again later and the job does not fail. Work left
because a limit was reached is no failure: the job exits 0 and its pass is recorded as partial.
`hermes olo status` says which limit it was (the pass's time, the part of it for missing information
or for what failed before, the part of the day's budget for what failed before, or the day's budget).
It also lists what is left, with the oldest, and names each message that keeps failing, how often, and
what came back.

**Nothing is due while a message is unread.** While a message with a counterparty has not been
judged, or its commitments not written, none of their commitments and conversations comes due:
the message may show the promise kept. `hermes olo status` counts what is held this way. A message in
a mailbox you have not activated holds nothing, neither what comes due nor the commitments of later
messages: whoever judges those is told only that there is a message with that person that has not
been read. Activate every mailbox the business writes from; until you do, what it promised from there
is not known.

### Before the first pass can decide anything

The owner does each of these once. All are refused unless an owner identity is bound
(`hermes olo owner bind`). Each approval is a new version; none is edited.

```bash
# Judge this source's messages from this instant on; earlier ones are context only
hermes olo boundary set --source gmail_acme --at 2026-01-05T00:00:00-06:00

# When missing information is asked for again, and when waiting ends (all in seconds)
hermes olo retry-policy approve --steps 60 360 21600 518400 \
  --minimum-elapsed 518400 --quiet-period 518400

# Optional: look at a conversation once it has been silent this long (seconds), by who wrote last.
# A period left out never fires. It counts messages from now, unless --effective-from says earlier
hermes olo thread-timing approve --source gmail_acme --business-last 432000

# Only if a source will never provide what it still owes, or answers again after all
hermes olo source lost --source gmail_acme
hermes olo source back --source gmail_acme
```

`boundary show`, `retry-policy show` and `thread-timing show` print what is in force. Set the first boundary of the
business on the source that begins earliest: no other source's may precede it.

### Models

The worker reads the models it may use from `olo.models` in its own `config.yaml`. With no
`generative` section no model is asked anything: rules, retries and due signals still run, and
messages stay owed. With no `jev` section triage decides alone.

```yaml
olo:
  models:
    generative:
      endpoint: https://api.example.com/v1
      allowed_hosts: [api.example.com]
      model: provider-model-name
      key_file: /path/to/generative.key     # a file only the worker can read
      input_usd_per_mtok: 0.30
      output_usd_per_mtok: 1.20
      budget_usd_per_day: 1.00
      request_options:
        thinking: {type: disabled}          # or state max_output_tokens instead
    jev:
      model: jev-1.16.0                     # this build accepts no other
      key_file: /path/to/jev.key
      calls_per_day: 1000
      input_tokens_per_day: 1000000
      input_usd_per_mtok: 0.042
```

A section that is not right is refused by name in every run, and the rest still works. Jev
dismisses nothing until a calibrated, approved threshold set is in force, and there is none.
When Jev cannot answer, triage decides everything: `hermes olo status` says so for as long as it lasts,
and the run tells you once, when it begins.

### What is ready to be prepared

`hermes olo dispatch` lists the work items a preparation turn could be started on, in order: by
urgency, one with no score first, then by when each was opened. It starts nothing and changes nothing. This
version has no way to start a turn. The bounds for later are read from `config.yaml`:

```yaml
olo:
  dispatch:
    runs_per_day: 12
    runs_per_tick: 1
    max_turns: 6
    turn_seconds: 300
    attempts: 3          # turns at one version of an item; left out, none may start
```

### What waits for a person

`hermes olo review` lists it: identity questions, each with the work item that exists because of
it; work items handed off, or that only a person can take on, with the reason; items waiting for an approval; configuration only the
owner settles; and information that never arrived. `hermes olo status` counts it, and shows what is
owed a decision, what cannot be decided yet and why, with the oldest of each.

---

## Upgrading

The first command or worker run of a new version upgrades `olo.db` before it does anything else.
It also removes any copy of content the owner had purged that an earlier version stored again;
`hermes olo status` then shows how many (`purged_copies_removed`).

It also works out what earlier versions had written from content you purged: statements, reasons,
the wording of commitments and proposals waiting for approval. That text is no longer shown.
Commitments keep their due times and states, work items stay open, and an affected proposal must be
prepared again. An earlier version did not record what each text was written from, so some text that
only might have come from purged content is withheld too. `hermes olo status` shows the counts
(`purged`).

If a refresh of the business bank's mental models was owed at the upgrade, it is requested once
more, because an earlier version did not record enough to show which request answered it.

1. Stop the scheduled Olo jobs, and let a run in progress finish.
2. Copy `olo.db` together with its `-wal` and `-shm` files.
3. Install the new version everywhere it runs, the executor's own copy included
   (`olo/executor/install.py`).
4. Run `hermes olo status` once, then start the jobs again.

**The upgrade is one-way (Fable's A28).** Never run a version from before the purge rule (A23) on a
database that a later version has upgraded. It does not know the rule, does not refuse the newer
database, and can store purged content again; that content is readable until the next worker run
of the newer version removes it. Going back to an older version, or to the copy from step 2, which
may still hold content purged since or restored before, is the owner's decision and never a routine
step.

The same holds for a version from before the restart rule (Fable's A37–A43): it decides by comparing
times which cancelled Hindsight operations are over, and could write beside one that is still running.

**After upgrading to the restart rule**, every Hindsight operation cancelled earlier waits again,
including those the older version had released. `hermes olo status` lists each with what releases it.
Usually that is one restart by Olo's supervisor, at a time of your choosing:

```bash
hermes olo hindsight stop
hermes olo hindsight start
```

Where a server Olo did not start is on record, only a restart of the host releases it, once the
supervisor has run again. Olo restarts neither by itself for this.

---

## Recovery

If a cron run was interrupted mid-flight (process killed, machine restarted):

1. The run row remains `running` with its lease intact.
2. Immediately re-firing returns `skipped_busy` until the lease expires (default 900 s).
3. After expiry, the next fire abandons the interrupted run and resumes from
   the last committed checkpoint.
4. No signals are duplicated (at-most-once commit, unique key on `(source, external_id)`).
