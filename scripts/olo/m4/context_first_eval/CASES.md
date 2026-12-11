# Context-first evaluation cases: the format, and how to run a held-out set

`corpus.json` here is the implementer's **development** corpus: its scores are not independent
validation. An independent evaluator (Neon) writes a separate file in this format, without
reading `corpus.json`'s expected outcomes first, and runs it as below. Its cases are not added
to the development corpus or used to change prompts or tools before the first independent run
is reported.

## The world every case starts in

One business, America/New_York. Rules: Monday to Friday 09:00 to 17:00, 24 hours' notice,
15-minute buffers, 30-minute grid. The customer (verified sender) has one appointment, Tuesday,
December 15, 2026, 3:00 to 4:00 PM. Their email arrives Friday, December 4, 2026, 8:00 PM New
York time, under the case's own subject, and is recorded as their request to change that
appointment. Google Calendar and
Gmail are fakes, and nothing real is read or written. The agent reads the email itself: nothing
in a case is pre-interpreted.

## A case

```json
{"cases": [
  {"id": "unique-id",
   "group": "free text, for the per-group tally",
   "subject": "The subject they would write",
   "email": "The customer's words, exactly as they would write them.",
   "acts": ["move"],
   "move": {"from": "2026-12-16", "to": "2026-12-16", "after": "12:00", "before": "17:00",
            "at": "15:00"},
   "search": ["2026-12-16", "2026-12-16"],
   "busy": [["16T15:00", "16T16:00"]],
   "rules": null,
   "prior": {"email": "The email the business answered earlier.",
             "offered": ["Wednesday, December 16, 2026, 3:00 PM - 4:00 PM"]},
   "other_appointments": [{"date": "2026-12-22", "hour": 10}],
   "note": "free text"}
]}
```

| Key | Required | Meaning |
|---|---|---|
| `id`, `group`, `email` | yes | as above |
| `subject` | yes | the subject the customer wrote, as they would write it for this email (the agent sees it with the email, and a reply keeps it). With `prior`, the subject of their first email: their answer arrives as `Re:` it, in that thread. Write it for the case: a subject naming a date or a request the email does not make changes the case |
| `acts` | yes | every acceptable outcome, of `move`, `clarify` (a reply offering slots), `reply` (a reply that moves nothing and offers none), `handoff` (to the operator), `ask_which` (a question asking which of the customer's appointments they mean; only in an `unrecorded` case) |
| `move` | no | constraints a `move` must meet, business-local: day range `from`/`to` (inclusive), start at or after `after`, before `before`, exactly `at` |
| `search` | no | days the offline oracle searches for its scripted answer (first, last); default the week of the 14th |
| `busy` | no | other events on the business's calendar, `"DDTHH:MM"` in December 2026, New York; with `prior`, added after the earlier offer (taken since) |
| `rules` | no | `null`: the business has no scheduling rules configured |
| `prior` | no | the case starts after an earlier clarification: `prior.email` was the customer's first email; the business replied offering `prior.offered` (Olo's labels, slots the world lists), the operator approved it and Olo drafted it; `email` is then the customer's answer |
| `other_appointments` | no | more upcoming appointments of the same customer (`date`, `hour` New York, one hour). The request stays recorded on the 15th (as when it arrives in that appointment's thread). For a request recorded on none of them, add `unrecorded` |
| `unrecorded` | no | `true`: the email is recorded on no appointment (it names none, and the customer has more than one). The world's own appointment has been moved to Thursday the 17th at 3 PM as an earlier request asked; `other_appointments` is required. The run sees only the customer's eligible appointments and may only ask which (`ask_which`) or hand off |
| `note` | no | free text |

A `move` is scored on the slot Olo would move to, a `clarify` on there being offers, and the
rest on the outcome kind alone. The reply's wording is not scored: it is shown to the operator.

## Running it

Offline first (no model): every case must be answerable through the tools. A case that isn't
is a fixture or expectation problem, reported as such, not a model failure.

```sh
python -m scripts.olo.m4.context_first_eval.run --cases-file held_out.json
```

Then live, as the business agent's OS user with `HERMES_HOME` its profile, so the model is the
one its Hermes turns resolve (the key is never printed):

```sh
python -m scripts.olo.m4.context_first_eval.run --cases-file held_out.json --live --runtime \
    --persona "$HERMES_HOME/SOUL.md" --out held_out_results.json
```

Each record in `--out`: `ok`, `outcome`, `expected`, `category` (`pass`; `interpretation: ...`,
the model's reading; `tool use: ...`, it did not reach a valid proposal; `stopped after the
critic's objection`; `runtime: ...`, the model or API failed), `steps`, `tool_calls`,
`tool_errors`, `rejections`, `objections`, the critic's verdicts, `seconds`, `model_seconds`,
`tokens` and the full trace.

Linux only (the executor listens on Unix sockets). The checkout's code is what runs: run it
where that code may run with the agent's credentials (see docs/olo/m4/CONTEXT_FIRST.md).
