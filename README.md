# Basil & Brass — Automated RSVP & Headcount

Upload one Excel file per event. The system emails every guest, reads their free-text replies with
Claude, chases non-repliers, enforces venue capacity, and sends the host **one** `Final headcount`
email when the RSVP window closes. It never contacts the caterer.

```
Excel ──► validate ──► invite all ──► read replies (Claude) ──► reminders / clarification ──► close
            │                                                                                    │
            └─ invalid: email host the problems, send NOTHING to guests       allocate seats ◄───┘
                                                                              escalate silent VIPs
                                                                              Final headcount → host
                                                                              confirm / waitlist → guests
```

## Quick start

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python samples\make_samples.py          # builds demo + broken workbooks
.venv\Scripts\python -m pytest -q                     # 63 tests, one per rule in the brief
.venv\Scripts\python main.py simulate samples\demo_event.xlsx samples\demo_scenario.json
```

`simulate` runs the whole 45-minute flow offline in about a second (fake clock, scripted replies) and
prints every email. Add `-v` to see every body, `--parser claude` to read the replies with Claude.

### Hosted web app (Vercel)

**https://basil-brass-rsvp-ebon.vercel.app**: upload a workbook (or use the demo event), see the validation
result, script guest replies, and run the whole RSVP window. You get every email the system would send,
the Final headcount, escalations and guest outcomes. It runs the same engine with a simulated clock and
inbox, because serverless functions can't host a 45-minute email polling loop. To let the hosted page read
replies with Claude, set `ANTHROPIC_API_KEY` in the Vercel project's environment variables.

Run it locally with `flask --app app run`. Every push to `main` redeploys.

### Live run with Gmail

1. Google Cloud Console → new project → enable **Gmail API** → OAuth consent screen (External, add
   yourself as a test user) → Credentials → **OAuth client ID → Desktop app** → download as
   `credentials.json` into this folder.
2. Copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY`.
3. `python main.py validate path\to\event.xlsx`
4. `python main.py run path\to\event.xlsx --poll 30`

The first run opens a browser to sign in. Guests must reply from a different mailbox than the sending
account. Stopping with Ctrl+C is safe: state is saved after every email, and re-running resumes without
sending anything twice.

## How each rule is enforced

| Brief requirement | Where | Test |
|---|---|---|
| Bad file → host told what's wrong, nothing sent to guests | `bb/loader.py` reports **every** problem with row numbers | `test_loader.py` |
| Every guest emailed once at start (coming? bringing anyone? dietary?) | `engine._start`, `templates.initial_invite` | `test_every_guest_gets_one_initial_email` |
| Reminder after the gap, **max 2** | `engine._send_reminders` (`MAX_REMINDERS = 2`) | `test_non_repliers_get_exactly_two_reminders_at_the_gap` |
| Declined / "leave me alone" → never emailed again | `_send_guest` raises `PolicyViolation` for those guests | `test_declined_guest_never_emailed_again`, `test_engine_refuses_to_email_declined_guest` |
| "Maybe"/unclear → exactly one clarifying email, still unclear → not attending | `engine._handle_reply` | `test_maybe_gets_one_clarification_then_counts_as_not_attending` |
| Plus-ones take seats, capacity never exceeded | `bb/allocation.py` | `test_plus_ones_take_seats`, `test_capacity_never_exceeded_vip_first_then_reply_order` |
| VIPs first, then reply order, overflow told clearly they're waitlisted | `allocation.priority_key`, `templates.waitlist` | `test_waitlisted_guests_are_told_clearly` |
| Silent VIP → not counted + separate `ESCALATION [Gxxx]` email | `engine._close` | `test_silent_vip_escalated_and_not_counted` |
| One `Final headcount` email, `G001 \| ATTENDING \| 2` lines, total, dietary counts | `bb/report.py` | `test_exactly_one_final_headcount_email_with_brief_format` |
| Every subject starts with `[EV-01]` | checked inside `engine._send` for every email | `test_every_subject_starts_with_event_id` |
| Never contacts the caterer | `_send` only allows guest addresses and the host | `test_system_never_emails_anyone_but_guests_and_host` |

## Where the AI is used (and where it isn't)

Claude is used only to **understand a reply**. It returns structured JSON (Pydantic schema via
`client.beta.messages.parse`): `intent` (yes / no / maybe / opt_out), `party_size`, `dietary` (one entry
per person), and a tailored `clarification_question`.

Everything else (timers, reminder counts, capacity, VIP priority, who may be emailed) is plain code. So a
wrong or manipulated model answer can't break a hard rule:

- **Prompt injection:** the reply is wrapped as untrusted data, and the system prompt forbids following
  instructions in it. VIP status comes only from the spreadsheet. Party size is capped at 10 in code.
- **When unsure, ask:** the prompt tells the model to choose "maybe" over guessing "yes". That costs at
  most one clarifying email, while a wrong "yes" costs the agency money.
- **Resilience:** if the API errors or refuses, a keyword rule parser (`RuleParser`) takes over, so the
  run never stalls. Server-side model fallback is also enabled.
- **Quoted history stripped** (`On ... wrote:`, `> ...`) so the model reads only the new text.
- **Dietary labels normalised** ("veg", "vegetarian" → `Vegetarian`) so the counts in the report add up.

## Design decisions (where the brief is open)

1. **The caterer.** The owner wants the numbers sent "straight to the caterer", but the constraints say
   the system never contacts the caterer. The constraint wins: the host gets the report and forwards it.
   This is enforced in code, not just left out.
2. **Seats are allocated only at close.** A VIP replying late can take a seat from an earlier non-VIP, so
   confirming seats early could mean taking a seat back later. Early "yes" replies get an acknowledgement
   ("seating is confirmed when RSVPs close"). Confirmations and waitlist notices go out at close.
3. **Party-by-party fit.** Parties are checked in priority order and never split. If a party doesn't fit,
   it's waitlisted and the next party is tried, so one empty seat can still go to a later solo guest
   ("everyone who doesn't fit" is judged per party). `--strict-order` waitlists everyone after the first
   party that doesn't fit.
4. **Statuses.** Still unclear after clarification, asked to be left alone, or said no → `DECLINED`.
   `NO_REPLY` means silence only. That keeps the rule simple: every VIP shown as `NO_REPLY` has an
   escalation email.
5. **Change of mind.** The latest clear reply before close wins. Queue position is the time the guest
   said yes. A vague follow-up ("hmm") doesn't cancel an earlier clear yes.
6. **Late replies** (after the window closes) are logged and ignored, because the report has already gone.
7. **Extra validation** beyond the four cases listed: duplicate IDs or emails, invalid emails, VIP not
   Yes/No, non-numeric or zero capacity, reminder gap ≥ window (a reminder could never be sent), and a
   window over 120 minutes (the owner expects results within two hours). If the host email itself is
   missing, the problems are printed and saved to `validation_errors.txt`.
8. **Threading.** All guest emails share one subject (`[EV-01] RSVP: <event>`) plus Gmail `threadId` and
   `In-Reply-To`, so each guest sees a single thread.

## Files

```
main.py               CLI: validate | run | simulate
bb/loader.py          Excel loading + validation
bb/parser.py          Claude reply parser + rule-based fallback + guard-rails
bb/engine.py          state machine (invites, replies, reminders, close), persistence, audit log
bb/allocation.py      capacity / VIP / reply-order seating
bb/report.py          Final headcount body
bb/templates.py       every email's subject + text
bb/mailer.py          Gmail API, fake mailer for tests, console mailer
samples/              demo workbook + scenario, broken workbooks, the course template
tests/                63 tests
runs/<EVENT>/         live state.json, audit_log.jsonl, final_headcount.txt
```
