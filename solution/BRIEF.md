# Brief: Agentic Universe Junior SDE Take-Home, Assignment A

## 1. Ground rules (root README)
- Choose one assignment. We chose **A: Interaction Ledger & Reporting Pipeline**.
- **Time:** plan for 6–8 focused hours, with 72 hours to submit. If something isn't finished, a clearly explained partial solution is better than a rushed complete one.
- **Language and libraries:** Python 3.11+ with any libraries we want. Add them below the existing lines in `requirements.txt`; the file invites this.
- **Where code goes:** our code goes in `solution/`. Every original file stays unchanged, except the two templates we have to fill in, `SUBMISSION.md` and `AI_USAGE.md`.
- **What must not be committed:** generated data, `.env` files and database files. `.gitignore` already excludes `data/`, `data_large/`, `reports/`, `*.db` and `.env`.
- **Repo requirements:** setup and run commands that work from a clean clone, tests that run with one command (`pytest`), and an honest `AI_USAGE.md`.
- **Submitting:** give reviewers read access to the private repo and email them the link.
- **Interview (45 min):** a 15-minute walkthrough of our design, then 20 minutes where **they change a requirement and we extend the code live**, then 10 minutes for our questions. The code has to be easy to change, and we have to be able to explain every line.
- **How we're graded:** correctness on an **unseen seed**, robustness, design, code quality, communication and ownership. Ownership means making the call ourselves whenever the spec is ambiguous and writing that call down.

## 2. What we're given (A)
| File | What it is |
|---|---|
| `assignment-a-data/schemas/motor_renewal.json` | Fields: `customer_name`* (pii), `phone`* (pii), `policy_number`* (**reference**), `policy_expiry` (date), `premium_amount` (decimal), `preferred_language` (enum en/hi/ta/kn/te/mr, default `en`). * = required |
| `assignment-a-data/schemas/policy_feedback.json` | Fields: `customer_name`* (pii), `phone`* (pii), `order_id`* (**reference**), `product`, `order_date` (date), `preferred_language` (enum, default `en`) |
| `assignment-a-data/schemas/dispositions.csv` | For each workflow, the disposition codes and whether each is `is_terminal` and/or `is_success` (`renewed` and `feedback_captured` are the only successes) |
| `assignment-a-data/tools/generate_data.py` | Data generator using only the standard library. `--seed N --scale small\|large --out DIR`. The same seed gives byte-identical output. Small scale is about 1k leads per workflow; large is 70k per workflow, roughly 140k leads and 600k events |
| `docker-compose.yml` | Optional Postgres 16. SQLite is equally acceptable |
| `docs/GLOSSARY.md` | Definitions of terms: lead, batch, disposition, terminal/success, override, ledger |

The generator writes two **drops**, each standing for one day's delivery:
```
data/drop_1/leads/<wf>/batch_001.csv, batch_002.csv   events/events_0001.jsonl
data/drop_2/leads/<wf>/batch_003.csv                  events/events_1001.jsonl
```
Events are split into drops at 2026-10-07 IST. Calls happen 1–10 Oct 2026.

## 3. What we build
```
<cmd> ingest data/drop_1
<cmd> ingest data/drop_2
<cmd> report --out reports/
```
1. **Lead ingest:** map headers, validate and normalise values, reject bad rows with a reason, merge duplicates.
2. **Event ingest:** load events into an **append-only ledger**, dedupe them, link each one to its lead, and quarantine events that can't be linked.
3. **A real database**, SQLite or Postgres. We design the schema and explain it.
4. **PII at rest:** fields marked `pii` (name, phone) must not be stored in plaintext, but we still have to match events to leads by phone.
5. **Idempotent and incremental:** re-running an ingest changes nothing, and ingesting drop_1 then drop_2 gives the same result as ingesting everything at once.
6. **Five report files** matching the contract exactly. They diff our output against theirs.

## 4. Lead rules
- **Header normalisation:** lowercase, trim, and collapse every run of `_` or whitespace to a single space. Match against the field name or its aliases, normalised the same way. Ignore columns that match nothing, such as `agent_notes`.
- **Blank rows** (every cell empty or whitespace) are skipped and not counted. **Row numbers** start at 1 for the first non-blank data row of each file; the header isn't counted.
- **Values** are trimmed, and empty means missing.
- **phone:** strip non-digits. If 12 digits starting with `91`, drop the `91`. If 11 digits starting with `0`, drop the `0`. The result must be 10 digits starting with 6–9, and is stored as `+91XXXXXXXXXX`.
- **date:** formats `YYYY-MM-DD`, `DD/MM/YYYY`, `DD-MM-YYYY` and `DD-Mon-YYYY` (month name case-insensitive), always day-first. Impossible dates such as 31/02 are invalid.
- **decimal:** an optional `₹` / `Rs` / `Rs.` / `INR` prefix (any case, optional space), commas as thousands separators, must be ≥ 0, rounded to 2 places.
- **enum:** case-insensitive match, stored lowercase.
- **Rejection:** walk the fields in schema order. The first failure becomes the row's only reason: `missing_required:<field>`, or `invalid_phone` when a phone is present but invalid. Rejected rows go to `rejections.csv` and are not leads.
- **Invalid optional field:** store null and add one field warning. Rows that end up rejected don't count warnings.
- **Identity** is `(workflow_id, canonical phone)`. Process drops in ingest order, files in filename order and rows in file order. The first valid row for an identity creates the lead and permanently sets its `batch_id` to the file stem. Each later valid row for that identity counts as one **merged duplicate** and overwrites only its non-null fields (last write wins).
- **Defaults** (`preferred_language → en`) are applied after merging, to fields that are still null.

## 5. Event rules
Event types are `call.initiated`, `call.telephony_failed`, `call.connected`, `call.ended`, `disposition.set` and `disposition.override`. An override has **no phone, only a `call_id`**.

Checks run in this order for each line:
1. **Malformed** (invalid JSON or no `event_id`): count and skip.
2. **Duplicate** (`event_id` already seen in any drop): count and skip.
3. **Orphan** (can't be linked to a valid lead through `(workflow_id, normalised phone)`; an override links through its `call_id`): count it and leave it out of every report.
4. **Unknown disposition** (a code not in the catalogue for that workflow): count and ignore.

- **Timestamps:** `Z`, `+05:30`, or naive. **Naive means IST.** Every report date is an IST date.
- **Events can arrive before their lead.** An event that was an orphan after drop_1 must count once drop_2 brings its lead, and the orphan count shows the final state.

## 6. Derived facts
- A **call** exists only if its `call.initiated` event is present and linked. The call's date is the IST date of that event.
- A call is **connected** if it has a `call.connected` event.
- **Effective disposition** is the latest override by `occurred_at`, otherwise the latest `disposition.set`, otherwise none. The original events are never edited.
- **Bucket**, the first that matches:
  1. `yet_to_reach_out`: the lead has no calls.
  2. `completed`: any call's effective disposition is terminal.
  3. `in_progress_telephony_failed`: every call has a `telephony_failed` event.
  4. `in_progress_dialed`: everything else.

## 7. Output contract (`report --out DIR`)
| File | Columns | Sort |
|---|---|---|
| `batch_summary.csv` | workflow_id, batch_id, total_leads, yet_to_reach_out, in_progress_telephony_failed, in_progress_dialed, completed | workflow_id, batch_id |
| `daily_overview.csv` | workflow_id, date, total_calls, connected_calls, connectivity_rate (exactly 4 decimals), success_leads (distinct leads with a success call **on that date**) | workflow_id, date |
| `lead_report.csv` | workflow_id, external_ref, batch_id, phone_masked (`+91******1234`), bucket, total_calls, connected_calls, last_call_at (IST ISO, `+05:30`, empty if no calls), current_disposition (effective disposition of the latest call that has one), ever_success | workflow_id, external_ref |
| `rejections.csv` | workflow_id, batch_id, row_number, reason. **No PII** | workflow_id, batch_id, row_number |
| `data_quality.json` | lead_rows_total, lead_rows_rejected, rejections_by_reason{}, duplicate_lead_rows_merged, field_warnings, events_total (**every non-empty line**, including malformed and duplicate lines), malformed_events, duplicate_events_dropped, orphan_events, unknown_disposition_events | — |

Booleans are written `true`/`false`, with no index column.

## 8. Scope
- **Core:** everything in sections 3–7, plus tests for phone normalisation, dates, effective disposition and bucket logic, plus `SUBMISSION.md` and `AI_USAGE.md`.
- **Stretch** (pick a few, not all): truly incremental processing; the large scale in under 2 minutes; aggregation done in SQL; a short production note for 100k leads/day.

## 9. Traps in the generated data (from reading `generate_data.py`)
- **Phone formats:** `9876543210`, `+91 98765 43210`, `09876543210`, `91-98765-43210`, `(+91) 9876543210`, `+919876543210`. **Bad ones:** 9 digits, a leading 5, a landline like `022-2xxx-xxxx` (still invalid after dropping the 0), `N/A` (present, so `invalid_phone` rather than missing), and `+1 415 555 0134`.
- **About 5% of leads have defects:** bad phone, blank or whitespace-only name, missing ref, or empty phone. Their calls still produce events, which become **orphans**.
- **batch_003 (drop_2) has renamed and reordered headers** (`Insured Name`, `Mobile No`, `Policy No`, `Order ID`, `Contact`...) plus an extra `agent_notes` column.
- **Blank rows** look like `,,,,,`.
- **Duplicates (~3%)** land in the same batch or a later one. The duplicate's premium can change by −5% to +10%, and 30% of the time its language changes too, so merging must apply last write wins to non-null fields.
- **Dates:** about 2% are junk (`31/02/2026`, `soon`, `2026-13-01`, `TBD`), which is a warning, not a rejection. `DD-Mon-YYYY` uses English month names.
- **Language:** may be uppercase, padded with spaces, empty (missing, so no warning, default `en`), or `Hindi`/`english`/`tamil` (a warning, then default `en`).
- **Premium:** `₹12,345`, `Rs. 12345`, `INR 12345.6`, or junk (`N/A`, `-`, `twelve thousand`), which is a warning.
- **Events:** each event's phone uses a random format. About 1% of `disposition.set` codes are bogus (`RENEWD`, `call_back`, `unknown`). About 5% of connected calls get an override 1–72 hours later, which can push it into drop_2. Pure orphans (numbers never uploaded) make up about 1% of leads.
- **Events within a file are shuffled**, so an override can appear before its call's other events. **Linking has to wait until the whole file has been read.**
- **Duplicate deliveries (~3%):** 30% of them land in drop_2.
- **Malformed lines:** a truncated copy of a real line is inserted, and the original is still present.

## 10. Design consequences
1. **Link at report time, not ingest time.** Store every accepted event in the ledger and work out the event→lead link with SQL joins when the report runs. That covers "events before leads", overrides that come before their call's other events, and the orphan count showing the final state.
2. **Idempotency at the file level.** Record each ingested file's sha256 and skip a file already seen. Otherwise a re-run would count drop_1's events as duplicates and double `events_total`. Store the event counters as rows (one per ingested line or per file) so the reports can recompute them.
3. **"Ingest everything at once"** means `ingest` accepts several drop paths, or a parent folder whose drops it takes in sorted order. Lead merging follows drop order, then file order, then row order.
4. **PII:** store the phone as an HMAC-SHA256 with a secret key from an env var. That lets us match events to leads deterministically without keeping the number. Keep `last4` separately for masking. Encrypt the name (Fernet) or don't store it at all. **Event phones are PII too, so we can't keep raw JSON lines in the ledger.** Store the parsed event with the phone hashed.
5. **Unknown-disposition check comes after the orphan check,** so an orphan with a bogus code counts only as an orphan.

## 11. Ambiguities to decide and record in `SUBMISSION.md`
- `rejections_by_reason`: list only the reasons that occurred, or every possible reason with zeros?
- Two overrides with the same `occurred_at`: break the tie by `event_id`?
- A byte-identical file delivered again under a new name: skip it by hash, or count its lines as duplicates?
- An override whose `call_id` points at a call whose other events are themselves orphans: the override is an orphan too.
- An override with an unknown code: ignore it and fall back to the latest valid one?
- Rounding decimals with ROUND_HALF_UP. Dates and premiums never appear in the reports; they only affect warnings.

## 12. Assignment B, for context only (not doing it)
A durable campaign dispatcher. It calls a mock FastAPI telephony provider on a simulated clock and must obey calling windows, per-tenant concurrency, one active call per phone, 3 attempts, retry delays, callbacks, terminal dispositions and global DND. It has to handle 503s and ambiguous 504s, duplicate and lost webhooks, HMAC signatures, and `kill -9` restarts. Output is `final_state.csv` checked against `/admin/leads`, with 0 violations as the target.

