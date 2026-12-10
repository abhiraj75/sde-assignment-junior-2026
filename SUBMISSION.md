# Submission

## Candidate
| | |
|---|---|
| **Name** | Abhiraj Singh |
| **Assignment** | A (Data) |
| **Time spent** | ~6h |

## How to run
```bash
python -m venv .venv && source .venv/bin/activate      # Python 3.11+
pip install -r requirements.txt
python assignment-a-data/tools/generate_data.py --seed 42 --scale small --out data

export AU_SECRET='any-long-random-string'              # optional (dev secret + warning if unset)
python -m solution ingest data/drop_1
python -m solution ingest data/drop_2                  # or: ingest data/drop_1 data/drop_2
python -m solution report --out reports/

pytest                                                 # 52 tests, < 1 s
```
`--db PATH` sets the SQLite file (default `ledger.db`). Keep the same `AU_SECRET` for every run against one database.

## Design

```mermaid
flowchart LR
    L[lead CSVs] --> V[validate, normalise, merge] --> LD[(leads)]
    V --> RJ[(rejections)]
    E[event JSONL] --> P[parse, dedupe, hash phone] --> EV[(events<br/>append-only)]
    V & P --> F[(ingested_files<br/>sha256 + counts)]
    LD & EV --> J[SQL: link events to leads] --> R[Python rules:<br/>effective disposition, bucket] --> O[5 report files]
```

**Three ideas carry the design:**

| Idea | How | What it gives us |
|---|---|---|
| **Link at report time** | Ingest only appends. The report joins events to leads on `(workflow, phone_hash)`, and overrides through their `call_id` | Events that arrive before their lead count once it exists. Orphan counts reflect the final state. The ledger is never edited |
| **Idempotent per file** | Each file is keyed by the sha256 of its bytes. A known file is skipped. One transaction per file | Re-runs change nothing, counters included. A crash mid-file rolls back |
| **PII never in plaintext** | Phone → keyed HMAC-SHA256 (for matching) plus last 4 digits (for masking). Phone and name → Fernet-encrypted | Matching is a plain join. Hashes can't be brute-forced without the key. The data is still recoverable |

**Schema:**

| Table | Key | Purpose |
|---|---|---|
| `ingested_files` | `sha256` | One row per file, with its counts. `data_quality.json` sums these |
| `rejections` | `(file_sha, row_number)` | Rejected rows: workflow, batch, row, reason. No PII |
| `leads` | `UNIQUE(workflow_id, phone_hash)` | Current state per lead. Non-null values overwrite; `batch_id` never changes. Other fields go in `fields_json`, so a new workflow needs no migration |
| `events` | `event_id` | The ledger. **Triggers block UPDATE and DELETE** |

**Code** (`solution/`): `normalize.py` (value parsers) · `pii.py` · `db.py` · `ingest.py` · `report.py` · `__main__.py` (CLI)

## Decisions & assumptions
| Spec gap | My call | Why |
|---|---|---|
| Database | SQLite | Zero setup from a clean clone; single-writer batch job |
| `rejections_by_reason` keys | Only reasons that occurred, sorted | Comes from the data; the README zeros look like placeholders |
| Unknown disposition code | Counted (linked events only), then ignored entirely | "Count it and ignore it" |
| Tie on `occurred_at` | Higher `event_id` wins | Deterministic output |
| Override's call has no linked event | The override is an orphan | It has no lead to link to |
| Unparseable timestamp / non-object JSON | Malformed | The event can't be placed in time |
| Required field present but invalid (non-phone) | `missing_required:<f>` | Only two reasons exist. Can't happen with the given schemas |
| Lead defaults (`language → en`) | Written at merge time | Same result as applying them after merging |
| Dates / decimals | 1–2 digit day and month; round half-up | Unambiguous. Neither reaches a report |
| Same `external_ref` on two leads | Ordered by insertion | Deterministic |

## Failure modes
| Scenario | Handled? | How |
|---|---|---|
| Re-running a drop | ✅ | File hash → skipped (tested) |
| Crash mid-ingest | ✅ | Per-file transaction rolls back; the next run redoes it |
| Split vs together ingest | ✅ | Identical reports (tested) |
| Event before lead / override before call | ✅ | Linking at report time (tested) |
| Dirty input (bad JSON, phones, dates, blank rows, renamed columns, BOM) | ✅ | Counted, never crashes |
| Someone edits the ledger | ✅ | Database triggers refuse it (tested) |
| PII leak | ✅ | No phone or name in the database bytes (tested; 2,001 real phones scanned, 0 hits) |
| Corrected file re-sent with the same name | ❌ | Treated as a new file; its rows count again |
| Secret rotation | ❌ | Old hashes stop matching; needs a re-hash job |
| Event payloads (`duration_sec`, `overridden_by`…) | ❌ | Not stored; no report needs them |
| Lead folder with no schema | ❌ | Stops the run with an error |
| Concurrent ingests | ❌ | SQLite has a single writer |
| `AU_SECRET` unset | ❌ | Falls back to a known dev secret with a warning, so clean-clone runs work. Production should refuse to start without it |
| Spreadsheet formula injection | ❌ | An `external_ref` starting with `=`, `+`, `-` or `@` is written as is. Escaping it would change the contract output; the fix is to reject such refs at ingest |

## Testing
| Suite | Covers |
|---|---|
| `test_normalize.py` | 6 phone formats + 5 bad kinds, 4 date formats + impossible dates, currency and rounding, enum case, headers, the 3 timestamp forms |
| `test_rules.py` | Override beats set, latest wins, tie-break, unknown code ignored, bucket priority order |
| `test_pipeline.py` | Hand-computed expected output for all 5 files on a fixture full of edge cases · no plaintext PII · append-only · split = together = re-run on seed 7 |

**Extra checks:**
- **Independent implementation:** a separate in-memory version of the spec gives byte-identical reports on seeds 42, 7 and 123 and on the large dataset. It shares my reading of the ambiguous rules, so it rules out coding bugs, not interpretation differences.
- **Deliberate bugs:** I broke two rules on purpose, and the tests failed both times.

## Results
| Dataset | Lead rows | Event lines | Ingest | Report |
|---|---|---|---|---|
| small, seed 42 | 2,057 | 8,745 | < 1 s | < 1 s |
| large, seed 42 | 143,990 | ~633k | **32.0 s** | **3.5 s** |

Measured on an Apple M4 laptop. The large run is **~36 s in total, against a 2-minute target.**

**What stood out in the data (seed 42):**

| Finding | Number |
|---|---|
| Orphan events | 462 of 8,500 (5.4%) |
| ↳ phone's only lead rows were rejected (missing name or ref) | 251 |
| ↳ invalid phone | 152 |
| ↳ number never uploaded | 55 |
| ↳ overrides on those calls | 4 |
| `batch_003` leads (drop_2) with calls in drop_1 | 156, which linking at ingest would have lost |
| Calls whose IST date ≠ UTC date | 295 of 2,681 (11%) |

## Stretch goals
| Goal | Status |
|---|---|
| Incremental | **Ingest** never reprocesses an earlier drop. The **report** recomputes from the whole database: always correct, ~3.5 s at 600k events, O(all data). Next step: materialise per-call facts and refresh only the calls touched by new events |
| Performance | ✅ ~36 s on the large dataset |
| 100k leads/day | See below |

**Running it at 100k leads/day:**

| Concern | Approach |
|---|---|
| Scheduling | An orchestrator (Airflow, Dagster, or cron at first) runs `ingest` when a drop lands, then `report`. File hashes make retries safe |
| Database | Postgres. The schema ports as is; append-only becomes revoked UPDATE/DELETE grants plus the triggers |
| Failures | Just re-run. Alert on spikes in rejection, orphan or malformed rates, which usually mean an upstream format change |
| Backfills | A late lead file needs none; the next report links it. A rule change means re-running the report from the ledger |
| Secrets | `AU_SECRET` from a secrets manager. A hash-version column for rotation |

## If I had another day
1. Store the full scrubbed event payload in the ledger.
2. Refuse, or explicitly replace, a known path re-sent with different content.
3. Incremental reports via materialised per-call facts.
4. Key rotation for `AU_SECRET`.
5. Quarantine unknown workflows instead of stopping the run.
