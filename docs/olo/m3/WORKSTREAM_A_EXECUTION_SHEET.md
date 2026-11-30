# Workstream A: genuine second-identity run (execution sheet)

**Prepared, not run.** Nothing below has been sent, and no account has been connected or invited. Running it needs the approval in §5.

**Superseded for run `acc20261129t0703079d60` by the API-driven variant in §6** (operator's decision, 2026-11-29: no manual Gmail or Calendar actions).

**What it covers:** G1, G2, G4, C4, L1 and L3. It uses the existing `real-plan` harness (`scripts/olo/m3/google_acceptance/real_identity.py`) in Mode A: no model, $0, and Google reads only through Olo's existing read-only grant.

## 1. Identities: existing accounts, no new ones

| Role | Account | Connected to Olo? |
|---|---|---|
| **BUSINESS** | the dedicated `livetest` Google account (unchanged; the guard checks it is the one connected) | yes: its existing read-only grant, nothing new |
| **CUSTOMER** | any Google account you already control, other than `livetest`: consumer Gmail, or Google Workspace (whose web mail is also Gmail) | **no**: used only in Gmail and Calendar web |
| **OUTLOOK** | any existing `outlook.com`, `hotmail.com`, `live.com` or `msn.com` account | **no**: used only in Outlook web |

- **What the guard refuses:**
  - a customer or Outlook address equal to the business's;
  - an address on a reserved test domain;
  - for OUTLOOK, any other domain. A Microsoft 365 address on a custom domain fails G2's provenance.
- **Privacy:** both addresses are recorded in the run's local evidence, as provenance needs. Pick accounts whose addresses you are comfortable having there. They are never committed.
- **No Google Cloud project, OAuth client or consent is involved.**

## 2. Before starting (no messages sent)

1. **The grant's deadline.** Olo's Testing-mode grant dates from 2026-11-27 and lapses about **2026-12-04 10:00 UTC**. After that, the run needs a re-consent approval first.
2. **Calendar setting** (BUSINESS, Calendar web → Settings → *Event settings* → *Add invitations to my calendar*):
   - Note its value; don't change it unless you decide to.
   - With *From everyone*, an invitation from CUSTOMER appears unanswered. C4's first state needs that.
   - With *Only if the sender is known*, it may not appear until BUSINESS answers. Round 1's G1 exchange should make CUSTOMER known; if not, C4 fails on its first state.
3. **On CUSTOMER's computer:** a text file `olo-attachment.txt` containing the single line `OLO-ATTACHMENT-TEXT`.
4. **Local setup** (done by Claude on approval; no Google contact except the preflight's one profile read):
   - a new run ID (`acceptance_fixtures new-run`, local);
   - a fresh disposable home `/home/olo_hs/acceptA`, with Olo's existing credential copied, as for B1 and E2;
   - `OLO_ACCEPTANCE_CUSTOMER` and `OLO_ACCEPTANCE_OUTLOOK` set to the two addresses;
   - `run.py preflight`;
   - `run.py --run-id R real-plan`, which prints this plan with the exact run tag.

Every subject and title below ends in **`acc R`**, where R is the run ID. Checks see only data with that tag.

## 3. The actions: three rounds, one sync after each

Calendar sync sees an event only as it is when fetched. So C4's three states, and L1's acceptance, must each be synced before that event changes again. Mail could share any round; it all goes in round 1.

**Round 1** (9 actions and one look), then Claude runs `run.py sync`:

| # | Who, where | Action |
|---|---|---|
| 1 | BUSINESS, Gmail web | New email to CUSTOMER. Subject `[OLO-G1] order question - acc R`. Body: `Your order 4471 ships on Friday.` |
| 2 | CUSTOMER, Gmail web | Reply: `Could you confirm it ships on Friday?` Leave Gmail's quoted text in place. |
| 3 | BUSINESS, Gmail web | Reply to that: `Yes, it ships on Friday.` Leave the quote in place. |
| 4 | CUSTOMER, Gmail web | Open BUSINESS's first G1 message → ⋮ → **Forward as attachment** to BUSINESS. **Replace the subject** with `[OLO-G4] attachment - acc R`, attach `olo-attachment.txt` as well, and send. If the subject kept `Fwd: [OLO-G1] …`, the message would count under G1. |
| 5 | BUSINESS, Gmail web | New email to OUTLOOK. Subject `[OLO-G2] quote - acc R`, any body. |
| 6 | OUTLOOK, Outlook web | Reply in the default HTML format. Keep Outlook's `From: … Sent: …` header block. |
| 7 | CUSTOMER, Calendar web | Create `[OLO-C4] site visit - acc R` next week, with BUSINESS as guest. Save and send the invitation. |
| 8 | BUSINESS | Do **not** respond to C4 yet. |
| 9 | CUSTOMER, Calendar web | Create `[OLO-L1] consultation - acc R` in two weeks, with BUSINESS as guest. Save and send. |
| — | BUSINESS, Gmail web | Look: Google's invitation email for `[OLO-L1]` has arrived. Don't respond from it. |

**Round 2** (2 actions), then `run.py sync`:

| # | Who, where | Action |
|---|---|---|
| 10 | BUSINESS, Calendar web | Accept `[OLO-C4]` (RSVP **Yes**). |
| 11 | BUSINESS, Calendar web | Accept `[OLO-L1]` (RSVP **Yes**). An invitation never accepted is no commitment, so L3 would have nothing to cancel. |

**Round 3** (2 actions), then `run.py sync`:

| # | Who, where | Action |
|---|---|---|
| 12 | BUSINESS, Calendar web | Change `[OLO-C4]` to **No** (decline). |
| 13 | CUSTOMER, Calendar web | Delete `[OLO-L1]` and choose **Send** for the cancellation email. |

**Then Claude:**
1. `run.py action <ID> --by real-identity` for G1, G2, G4, C4, L1 and L3;
2. `run.py check G1 G2 G4 C4 L1 L3`;
3. preserve the evidence (copied into `%USERPROFILE%\OloEvidence\…`, with the manifest);
4. teardown of the disposable home.

**Afterwards, you:** delete the run's messages and events by hand in each account. The seeder never touches data it didn't create.

**Totals:**
- **Your work:** 13 actions in three accounts, about 30–45 minutes including the waits for syncs.
- **Google reads:** 3 Olo syncs plus the preflight, each bounded by the existing `--max-requests 400` budget. Earlier syncs used 10–20 requests each.
- **Cost:** $0 model, $0 Hindsight.

## 4. Expected evidence (each must hold, or the scenario fails)

| Scenario | Check (`scenarios.py`) | Provenance (`real_identity.py`) |
|---|---|---|
| G1 | Received and sent mail tagged G1; CUSTOMER identified; no `>` or `wrote:` line in the authored text of either reply | Every received G1 message is from CUSTOMER with a Gmail-web Message-ID (`@mail.gmail.com>`), not the seeder's |
| G4 | An attachment reference recorded; `OLO-ATTACHMENT-TEXT` absent from the authored text | As G1, for every received G4 message |
| G2 | No line starting `From:` or `Sent:` in the reply's authored text | From OUTLOOK, Message-ID ending `outlook.com>`, an Outlook domain |
| C4 | Ledger outcomes start `no_commitment, applied, applied` (unanswered, accepted, declined) | Event organized by CUSTOMER (`organizer.self` false); its ID not the seeder's `oloacc…` |
| L1 | The invitation email's iCalendar UID equals the event's `iCalUID` | Every received L1 email is Google's (`@google.com>`); the event is as for C4 |
| L3 | The L1 commitment's current state is `cancelled` | As L1's event |

**Expected verdict:** `accepted` for the six. Any seeded message or event under the tag fails its scenario, even when recorded `--by real-identity`. So do a wrong sender and a missing client mark.

Offline coverage:
- `tests/olo/live_seed/test_real_identity.py`: a genuine G1 passes; seeded G1 recorded as real fails; Gmail as "Outlook" fails; a business-organized or seeded event fails C4's provenance; a synthetic customer fails; an unanswered L1 cannot satisfy L3, and an accepted one can.
- The plan test checks that L1 is accepted and synced before the cancellation.

## 5. Approval needed (separate)

1. Use of the two existing accounts named in §1.
2. You perform actions 1–13 by hand. Claude runs the local setup, the preflight, the three syncs, the checks, the evidence copy and the teardown.
3. You delete the run's messages and events afterwards.

Grants are kept, and nothing is revoked. If the grant has lapsed (§2.1), a re-consent is a separate approval.

**What this does not cover:** L2 (Mode B), E5 (reboot) and E6 (revocation); a real non-UTF-8 sending client (G3 stays simulated); and anything beyond one business.

## 6. API-driven variant (no manual actions)

The same six scenarios, with both accounts driven through Google's API by `tests/olo/live_seed/cross_account.py`. Nothing in Olo changes: Olo still reads only the business's mailbox and calendar through its existing read-only grant.

**Authorizations (both through the existing seeder OAuth client; no new project, client or account):**
- BUSINESS: the seeder's existing token for the dedicated test account.
- CUSTOMER: the seeder client's token for the second Google account, in its own root-only token file (authorized 2026-11-29).

**What is genuine, and what is built:**

| | Genuine (Google's own) | Built by the driver |
|---|---|---|
| G1 | cross-account delivery, Gmail-assigned Message-IDs, threading | Gmail web's attribution line and `>` quote |
| G4 | delivery of a real message with a .txt and a message/rfc822 part | Gmail web's forward-as-attachment shape |
| C4 | the customer-organized event, Google's invitation, the business's responses reaching the organizer | nothing |
| L1 | Google's invitation email and the iCalendar UID on both calendars | nothing |
| L3 | the organizer's deletion and Google's cancellation email | nothing |

Actions are recorded `--by api-identity`. Provenance is checked exactly as for `real-identity`. G1 and G4 can pass only as `passed_simulated`, because their formatting is constructed (`real_identity.CLIENT_COMPOSED`). C4, L1 and L3 can pass for real. Every message carries `X-Olo-Cross-Account: <run>` and no seeder Message-ID; every event has a Google-assigned id.

**Rounds:** one driver invocation each, never chained. Olo syncs and records `run.py linkage` between them.

| Step | Driver | Then |
|---|---|---|
| Round 1 | business emails G1; customer replies; business replies; customer sends G4; customer invites the business to C4 and L1. It waits (bounded, at most 2 minutes each) for each delivery, both invitations on the business calendar, and Google's L1 invitation email. | `run.py sync`, `run.py linkage --label round1`: C4 and L1 received, unanswered, no commitment |
| Round 2 | business accepts C4 and L1; waits for each response on the organizer's copy | sync, `linkage --label round2`: one commitment per meeting, distinct; L1's invitation UID links only to L1 |
| Round 3 | business declines C4; customer deletes L1 with notifications; waits for the cancelled copy and Google's cancellation email | sync, `linkage --label round3`: L1 cancelled; C4's decline applied |
| Checks | — | `run.py action <ID> --by api-identity` for G1 G4 C4 L1 L3; `run.py check G1 G4 C4 L1 L3` |
| Cleanup | trashes (recoverable) this run's messages in both accounts; deletes the customer's events without notifications | evidence archived with a manifest; the disposable home is removed |

**Bounds:** at most 12 writes and 150 reads per account per driver invocation; Olo's syncs keep `--max-requests 400`. G2 is not run (no Outlook identity). $0 model, $0 Hindsight.

**Stops:** a token for the wrong account, a synthetic or business customer, a delivery not seen within its wait (for example the invitation not added to the business calendar by its *Add invitations* setting, which is never changed), or any refused Google call.

**Spam:** Google may file a first message between the accounts in Spam (it did for this run's G1 at the customer, 2026-11-30). The driver finds delivered mail in every folder except Trash and records the labels each message arrived with (`observed.delivery_labels`); a Spam delivery is never reported as Inbox. Nothing is ever marked "not spam". Olo skips Spam by design, so an incoming customer message or Google invitation filed in the business's Spam (`observed.business_spam`) and not ingested is an acceptance failure, not something to work around.

**Resuming round 1:** every write goes through a journal in the state file (`steps`: `started` before the call, `done` with Google's id after). A rerun skips done steps after checking that the sender's recorded copy still has the subject, sender, recipient and run header, and that the copy that arrived carries the same Message-ID; it never resends them. A step left `started` is settled from the sender's own copy: present means adopted, absent ten minutes after the call means never sent. Otherwise the driver stops, and it always stops for an unsettled invitation. A 4xx refusal clears its step. State written before the journal existed is read as done up to its last recorded write.

**Cleanup:** `cleanup --dry-run` lists without writing. Cleanup finds this run's messages in every folder, Spam and Sent included, and trashes only those not already in Trash. It deletes, without notifications, only events that are still live. It can be repeated, and a second run writes nothing.
