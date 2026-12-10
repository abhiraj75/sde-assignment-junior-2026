# AI Usage Disclosure

## Tools used
Claude Code (Claude Opus 5.5) in VS Code.

## What I used them for
How I worked: **decide → scaffold → verify**.

| Stage | What happened |
|---|---|
| **Understand** | Claude read the spec and `generate_data.py` with me and listed the traps in the data (phone formats, events before their lead, phone-less overrides, cross-drop duplicates) before any code was written. |
| **Decide** | We planned by conversation. For each design question Claude laid out the options and trade-offs, and I made the call. Every decision went into a decisions file that both of us worked from. |
| **Scaffold** | Claude wrote the code and tests in `solution/` one step at a time, following those decisions. I reviewed each step before moving on. |
| **Verify** | I ran the test suite and the end-to-end checks at each step (details below). |
| **Write up** | Claude drafted `SUBMISSION.md`; I shaped it and checked the numbers. |

## What I wrote or decided myself
The design decisions are mine. Each one came out of comparing the options with Claude, and I can explain why I rejected the alternatives:

| Question | My decision |
|---|---|
| Database | SQLite: zero setup for the reviewer |
| When to link events to leads | At report time, so events that arrive before their lead still count and the ledger stays append-only |
| PII | Keyed HMAC for matching plus Fernet encryption, not a plain hash (brute-forceable) |
| Idempotency | Per file, by content hash, with one transaction per file |
| Lead storage | A generic table with `fields_json`, so a new workflow needs no migration |
| Rules | Pure Python functions, so they're testable and easy to change live |
| Spec ambiguities | `rejections_by_reason` keys, tie-breaks, orphaned overrides, malformed timestamps (all in `SUBMISSION.md`) |

**Scope and style were my calls too:**
- **Scope:** I cut the plan down for the deadline and asked explicitly what we were leaving out.
- **Style:** I pushed back on "no classes". We settled on plain functions, dataclasses for the data shapes and type hints, with no abstraction layers.

## Where the AI was wrong or unhelpful
- **Over-built first plan.** The first plan was too elaborate for a one-day deadline. I had it simplified.
- **Wrong statistic.** A draft of `SUBMISSION.md` said 22% of events were orphans. The real figure is 5.4% (462 of 8,500). We re-derived every claim from the data after that.
- **Type errors.** The type checker flagged `int | None` values passed where an `int` was needed, and a possibly-`None` payload. They were fixed.
- **A rule nothing used.** The plan said lead defaults would be "applied on read", but nothing reads those fields. They're applied at merge time instead, which gives the same result.

## How I verified AI-generated code
| Check | Result |
|---|---|
| `pytest`: unit tests for the parsers and rules | 51 tests passing |
| Hand-written fixture, with the expected output for all 5 files worked out by hand from the spec | Matches |
| Independent re-implementation of the spec, diffed against our reports | Identical on seeds 42, 7 and 123 and on the large dataset |
| Deliberately broken rules (sets beating overrides, never skipping known files) | Tests failed, as they should |
| Real CLI runs, including re-ingesting a drop | Reports unchanged |
| Database scan for plaintext phones and names | 0 hits for 2,001 phones |
| Clean-clone run of the README commands | Works |
