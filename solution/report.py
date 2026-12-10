"""Link events to leads, apply the rules, write the five report files."""
from __future__ import annotations

import csv
import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .normalize import to_ist

YET_TO_REACH_OUT = "yet_to_reach_out"
COMPLETED = "completed"
TELEPHONY_FAILED = "in_progress_telephony_failed"
DIALED = "in_progress_dialed"
BUCKETS = [YET_TO_REACH_OUT, TELEPHONY_FAILED, DIALED, COMPLETED]  # report column order

# (workflow_id, code) -> (is_terminal, is_success)
Catalogue = dict[tuple[str, str], tuple[bool, bool]]

# Linked events only; whatever doesn't match here is an orphan
LINKED_EVENTS_SQL = """
WITH phone_linked AS (   -- events matched by phone
    SELECT l.id AS lead_id, e.*
    FROM events e
    JOIN leads l ON l.workflow_id = e.workflow_id AND l.phone_hash = e.phone_hash
    WHERE e.event_type IS NOT 'disposition.override'
),
call_lead AS (      -- each call's lead
    SELECT workflow_id, call_id, MIN(lead_id) AS lead_id
    FROM phone_linked WHERE call_id IS NOT NULL
    GROUP BY workflow_id, call_id
)
SELECT lead_id, workflow_id, call_id, event_id, event_type, occurred_at, disposition_code
FROM phone_linked
UNION ALL           -- plus overrides, via their call
SELECT cl.lead_id, e.workflow_id, e.call_id, e.event_id, e.event_type, e.occurred_at, e.disposition_code
FROM events e
JOIN call_lead cl ON cl.workflow_id = e.workflow_id AND cl.call_id = e.call_id
WHERE e.event_type = 'disposition.override'
"""


@dataclass
class Call:
    call_id: str
    initiated_at: int | None = None   # None = not a counted call
    connected: bool = False
    telephony_failed: bool = False
    sets: list[tuple[int, str, str]] = field(default_factory=list)       # (occurred_at, event_id, code)
    overrides: list[tuple[int, str, str]] = field(default_factory=list)


def load_dispositions(path: Path) -> Catalogue:
    """Read dispositions.csv into a lookup."""
    with path.open(encoding="utf-8", newline="") as f:
        return {(r["workflow_id"], r["code"]): (r["is_terminal"] == "true", r["is_success"] == "true")
                for r in csv.DictReader(f)}


def build_calls(rows: list[tuple], catalogue: Catalogue) -> tuple[dict[int, dict[str, Call]], int]:
    """Group events into calls per lead; count and drop unknown codes."""
    calls: dict[int, dict[str, Call]] = defaultdict(dict)
    unknown = 0
    for lead_id, workflow_id, call_id, event_id, event_type, occurred_at, code in rows:
        call = calls[lead_id].setdefault(call_id, Call(call_id))
        if event_type == "call.initiated":
            call.initiated_at = occurred_at if call.initiated_at is None else min(call.initiated_at, occurred_at)
        elif event_type == "call.connected":
            call.connected = True
        elif event_type == "call.telephony_failed":
            call.telephony_failed = True
        elif event_type in ("disposition.set", "disposition.override"):
            if (workflow_id, code) not in catalogue:
                unknown += 1
                continue
            target = call.overrides if event_type == "disposition.override" else call.sets
            target.append((occurred_at, event_id, code))
    return calls, unknown


def effective_disposition(call: Call) -> str | None:
    """Latest override, else latest set, else None."""
    if call.overrides:
        return max(call.overrides)[2]
    if call.sets:
        return max(call.sets)[2]
    return None


def bucket(calls: list[Call], workflow_id: str, catalogue: Catalogue) -> str:
    """First match wins, in spec order."""
    if not calls:
        return YET_TO_REACH_OUT
    if any(_flags(c, workflow_id, catalogue)[0] for c in calls):
        return COMPLETED
    if all(c.telephony_failed for c in calls):
        return TELEPHONY_FAILED
    return DIALED


def is_success(call: Call, workflow_id: str, catalogue: Catalogue) -> bool:
    return _flags(call, workflow_id, catalogue)[1]


def _flags(call: Call, workflow_id: str, catalogue: Catalogue) -> tuple[bool, bool]:
    """(is_terminal, is_success) of the call's outcome."""
    code = effective_disposition(call)
    return catalogue[(workflow_id, code)] if code else (False, False)


def _started(call: Call) -> int:
    assert call.initiated_at is not None  # counted calls only
    return call.initiated_at


def write_reports(conn: sqlite3.Connection, out_dir: Path, catalogue: Catalogue) -> None:
    """Compute and write all five report files."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = conn.execute(LINKED_EVENTS_SQL).fetchall()
    calls_by_lead, unknown = build_calls(rows, catalogue)
    total_events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    lead_rows = []
    batch_counts: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: dict.fromkeys(BUCKETS, 0))
    daily: dict[tuple[str, str], list] = defaultdict(lambda: [0, 0, set()])  # calls, connected, success leads

    # one pass over leads fills all three reports
    leads = conn.execute("SELECT id, workflow_id, external_ref, batch_id, phone_last4 FROM leads").fetchall()
    for lead_id, wf, ref, batch_id, last4 in leads:
        calls = [c for c in calls_by_lead.get(lead_id, {}).values() if c.initiated_at is not None]
        calls.sort(key=lambda c: (_started(c), c.call_id))
        lead_bucket = bucket(calls, wf, catalogue)
        batch_counts[(wf, batch_id)][lead_bucket] += 1

        for c in calls:  # per-day totals
            day = daily[(wf, to_ist(_started(c)).date().isoformat())]
            day[0] += 1
            day[1] += c.connected
            if is_success(c, wf, catalogue):
                day[2].add(lead_id)

        latest_with_disposition = next((d for c in reversed(calls) if (d := effective_disposition(c))), "")
        lead_rows.append((
            wf, ref, batch_id, f"+91******{last4}", lead_bucket, len(calls), sum(c.connected for c in calls),
            to_ist(_started(calls[-1])).isoformat() if calls else "",
            latest_with_disposition,
            _bool(any(is_success(c, wf, catalogue) for c in calls)),
            lead_id,  # tie-break only, not written
        ))

    lead_rows.sort(key=lambda r: (r[0], r[1], r[-1]))
    _write_csv(out_dir / "lead_report.csv",
               ["workflow_id", "external_ref", "batch_id", "phone_masked", "bucket", "total_calls",
                "connected_calls", "last_call_at", "current_disposition", "ever_success"],
               [r[:-1] for r in lead_rows])

    _write_csv(out_dir / "batch_summary.csv", ["workflow_id", "batch_id", "total_leads", *BUCKETS],
               [(wf, b, sum(c.values()), *(c[k] for k in BUCKETS)) for (wf, b), c in sorted(batch_counts.items())])

    _write_csv(out_dir / "daily_overview.csv",
               ["workflow_id", "date", "total_calls", "connected_calls", "connectivity_rate", "success_leads"],
               [(wf, d, t, c, f"{c / t:.4f}", len(s)) for (wf, d), (t, c, s) in sorted(daily.items())])

    _write_csv(out_dir / "rejections.csv", ["workflow_id", "batch_id", "row_number", "reason"],
               conn.execute("SELECT workflow_id, batch_id, row_number, reason FROM rejections"
                            " ORDER BY workflow_id, batch_id, row_number").fetchall())

    # ingest counts + orphans + unknown codes
    sums = conn.execute(
        "SELECT TOTAL(rows_total), TOTAL(rows_rejected), TOTAL(rows_merged), TOTAL(field_warnings),"
        " TOTAL(lines_total), TOTAL(malformed), TOTAL(duplicates) FROM ingested_files").fetchone()
    rows_total, rejected, merged, warnings, lines, malformed, duplicates = (int(x) for x in sums)
    quality = {
        "lead_rows_total": rows_total,
        "lead_rows_rejected": rejected,
        "rejections_by_reason": dict(conn.execute(
            "SELECT reason, COUNT(*) FROM rejections GROUP BY reason ORDER BY reason").fetchall()),
        "duplicate_lead_rows_merged": merged,
        "field_warnings": warnings,
        "events_total": lines,
        "malformed_events": malformed,
        "duplicate_events_dropped": duplicates,
        "orphan_events": total_events - len(rows),
        "unknown_disposition_events": unknown,
    }
    (out_dir / "data_quality.json").write_text(json.dumps(quality, indent=2) + "\n", encoding="utf-8")


def _bool(value: bool) -> str:
    return "true" if value else "false"


def _write_csv(path: Path, header: list[str], rows) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
