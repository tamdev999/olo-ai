# A2: recurring-series coverage (deferred) and a bounded Google probe

Status: superseded. The probe ran on 2026-11-30 (archive
`m3_calendar_live_a1_a2`) and A2 is implemented: see `docs/olo/GOOGLE.md`,
"Calendar Commitments: Recurring Series (A2)". The text below is the original
plan, kept unchanged.

## The gap

`olo.calendar_commitments` records a recurring series master as
`recurring_series` (no single date) and tracks only the occurrences Google
returns as their own events: moved or cancelled ones. A regular accepted weekly
meeting therefore has no commitment and does not appear in `olo_customer_context`.
The agent can only say "no meeting found" about it.

What is known from live Google (2026-11-27, Workstream C5): a series and all of
its occurrences share one `iCalUID`, so the UID names the series, never one
meeting, and an exception carries `recurringEventId` and `originalStartTime`.

What is not known, and would decide the design:

1. Whether the series master's attendee `responseStatus` is the business's
   answer for the whole series. An exception may carry its own answer.
2. What a customer's change to "this and following events" does: whether it
   splits the series into a new event and `iCalUID`, and what the business's
   response becomes on each part.
3. Whether a customer moving one occurrence resets the business's response on
   that occurrence only, as a single event's move did in the authority probe.
4. How a cancelled occurrence and a deleted series arrive through incremental
   sync: as full resources or as stubs.

## Proposed probe (for approval)

Same harness and safety as the 2026-11-30 authority probe (`probeP`):

- the existing dedicated business and customer test accounts and their existing
  seeder grants, plus Olo's read-only grant;
- no new accounts, OAuth clients or consent changes;
- unique run markers and a journaled step driver: a started write with no
  recorded result stops the run;
- `sendUpdates=all`;
- business Calendar settings untouched;
- no paid inference.

| Step | Writer | Action |
|---|---|---|
| create | customer | weekly series, 4 occurrences starting ≥ 10 days out, inviting the business |
| accept | business | accept the series (master) |
| move-one | customer | move occurrence 2 by one day |
| split | customer | change occurrences 3–4 ("this and following") to another time |
| cancel-one | customer | cancel occurrence 4 |
| re-accept | business | accept what Google then shows as needing action (only after the pre-response snapshot) |

Before and after each step, both copies are captured with
`events.get` and `events.instances`: ids, `iCalUID`, `recurringEventId`,
`originalStartTime`, `sequence`, `updated`, organizer and the business
attendee's `responseStatus`. Olo syncs once after each step (read-only). The
run ends with a cleanup dry run, then cleanup of its fixtures only, then a
verified, address-masked archive.

**Budget.** Probe driver: at most 12 writes and 120 reads. Olo sync: at most 400
read-only requests per sync, and 6 syncs.

## Design direction (after the probe)

A bounded, series-level view computed when the context is read: an accepted series
(the business's verified acceptance of the master) yields its occurrences in a
short horizon (e.g. 14 days), with exceptions applied:

- a moved exception's own slot, or a withdrawn acceptance on it;
- cancelled occurrences dropped;
- same-day warnings kept.

Nothing is materialised as a dated commitment until an occurrence is itself an
event. An unanswered recurring invitation never yields a confirmed occurrence.
