"""End-to-end: ingest -> report, on a hand-written fixture and on generated data."""
import csv
import json
import subprocess
import sys
from pathlib import Path

import pytest

from solution.db import connect
from solution.ingest import ingest_drop, load_schemas
from solution.report import load_dispositions, write_reports

REPO = Path(__file__).resolve().parents[2]
SCHEMAS = REPO / "assignment-a-data" / "schemas"


def run(db: Path, out: Path, *drop_groups: list[Path]) -> dict[str, str]:
    """Each group is one `ingest` call. Returns {report file name: contents}."""
    conn = connect(str(db))
    schemas = load_schemas(SCHEMAS)
    for group in drop_groups:
        for drop in group:
            ingest_drop(conn, drop, schemas)
    write_reports(conn, out, load_dispositions(SCHEMAS / "dispositions.csv"))
    conn.close()
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(out.iterdir())}


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def ev(event_id, event_type, call_id, occurred_at, phone=None, code=None):
    e = {"event_id": event_id, "event_type": event_type, "workflow_id": "motor_renewal",
         "call_id": call_id, "occurred_at": occurred_at, "payload": {}}
    if phone:
        e["phone"] = phone
    if code:
        e["payload"]["disposition_code"] = code
    return json.dumps(e)


@pytest.fixture
def fixture_drops(tmp_path: Path) -> list[Path]:
    d1, d2 = tmp_path / "drop_1", tmp_path / "drop_2"
    write(d1 / "leads/motor_renewal/batch_001.csv",
          "customer_name,phone,policy_number,policy_expiry,premium_amount,preferred_language\n"
          "Asha,9876543210,P1,2026-12-01,1000,hi\n"
          ",9876500001,P2,,,\n"                          # row 2: missing name
          "Ravi,12345,P3,,,\n"                           # row 3: invalid phone
          ",,,,,\n"                                      # blank: skipped, not counted
          'Asha B,+91 98765 43210,P1,31/02/2026,"₹2,000",\n')  # row 4: merge into P1, 1 warning
    write(d2 / "leads/motor_renewal/batch_002.csv",     # renamed headers + extra column
          "Insured Name,Mobile No,Policy No,agent_notes\nMeera,07766554433,P4,VIP\n")
    write(d1 / "events/events_0001.jsonl", "\n".join([
        ev("e1", "call.initiated", "c1", "2026-10-01T04:30:00Z", "9876543210"),
        ev("e2", "call.connected", "c1", "2026-10-01T10:00:10+05:30", "+919876543210"),
        ev("e3", "disposition.set", "c1", "2026-10-01T10:05:00+05:30", "9876543210", "callback_requested"),
        ev("e4", "disposition.override", "c1", "2026-10-02T09:00:00+05:30", code="renewed"),  # no phone
        ev("e8", "disposition.set", "c1", "2026-10-03T09:00:00+05:30", "9876543210", "RENEWD"),  # unknown
        ev("e5", "call.initiated", "c2", "2026-10-02 23:30:00", "7766554433"),  # naive = IST; lead in drop_2
        ev("e6", "call.telephony_failed", "c2", "2026-10-02 23:30:05", "7766554433"),
        '{"event_id": "e9", "event_ty',                                        # malformed
        ev("e1", "call.initiated", "c1", "2026-10-01T04:30:00Z", "9876543210"),  # duplicate
        ev("e7", "call.initiated", "c3", "2026-10-03T10:00:00+05:30", "9000000000"),  # never uploaded
    ]) + "\n")
    write(d2 / "events/events_1001.jsonl",
          ev("e10", "disposition.override", "c3", "2026-10-04T10:00:00+05:30", code="renewed") + "\n")
    return [d1, d2]


def test_fixture_reports(tmp_path: Path, fixture_drops: list[Path]):
    reports = run(tmp_path / "db.sqlite", tmp_path / "out", fixture_drops)

    assert reports["lead_report.csv"] == (
        "workflow_id,external_ref,batch_id,phone_masked,bucket,total_calls,connected_calls,"
        "last_call_at,current_disposition,ever_success\n"
        "motor_renewal,P1,batch_001,+91******3210,completed,1,1,2026-10-01T10:00:00+05:30,renewed,true\n"
        "motor_renewal,P4,batch_002,+91******4433,in_progress_telephony_failed,1,0,"
        "2026-10-02T23:30:00+05:30,,false\n")
    assert reports["daily_overview.csv"] == (
        "workflow_id,date,total_calls,connected_calls,connectivity_rate,success_leads\n"
        "motor_renewal,2026-10-01,1,1,1.0000,1\n"
        "motor_renewal,2026-10-02,1,0,0.0000,0\n")
    assert reports["batch_summary.csv"] == (
        "workflow_id,batch_id,total_leads,yet_to_reach_out,in_progress_telephony_failed,"
        "in_progress_dialed,completed\n"
        "motor_renewal,batch_001,1,0,0,0,1\n"
        "motor_renewal,batch_002,1,0,1,0,0\n")
    assert reports["rejections.csv"] == (
        "workflow_id,batch_id,row_number,reason\n"
        "motor_renewal,batch_001,2,missing_required:customer_name\n"
        "motor_renewal,batch_001,3,invalid_phone\n")
    assert json.loads(reports["data_quality.json"]) == {
        "lead_rows_total": 5,
        "lead_rows_rejected": 2,
        "rejections_by_reason": {"invalid_phone": 1, "missing_required:customer_name": 1},
        "duplicate_lead_rows_merged": 1,
        "field_warnings": 1,
        "events_total": 11,
        "malformed_events": 1,
        "duplicate_events_dropped": 1,
        "orphan_events": 2,              # e7 (unknown phone) and e10 (override on e7's call)
        "unknown_disposition_events": 1,  # e8
    }


def test_no_plaintext_pii_in_database(tmp_path: Path, fixture_drops: list[Path]):
    run(tmp_path / "db.sqlite", tmp_path / "out", fixture_drops)
    raw = (tmp_path / "db.sqlite").read_bytes()
    for secret in [b"9876543210", b"7766554433", b"Asha B", b"Meera"]:
        assert secret not in raw


def test_ledger_is_append_only(tmp_path: Path, fixture_drops: list[Path]):
    run(tmp_path / "db.sqlite", tmp_path / "out", fixture_drops)
    conn = connect(str(tmp_path / "db.sqlite"))
    for sql in ["UPDATE events SET disposition_code = 'renewed'", "DELETE FROM events"]:
        with pytest.raises(Exception, match="append-only"):
            conn.execute(sql)


def test_invalid_utf8_in_lead_file_does_not_crash(tmp_path: Path):
    path = tmp_path / "drop_1/leads/motor_renewal/batch_001.csv"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"customer_name,phone,policy_number\n\xff\xfeAsha,9876543210,P1\n")
    reports = run(tmp_path / "db.sqlite", tmp_path / "out", [tmp_path / "drop_1"])
    assert reports["lead_report.csv"].count("\n") == 2  # header + the one lead


def test_split_together_and_rerun_give_identical_reports(tmp_path: Path):
    data = tmp_path / "data"
    subprocess.run([sys.executable, str(REPO / "assignment-a-data/tools/generate_data.py"),
                    "--seed", "7", "--scale", "small", "--out", str(data)], check=True, capture_output=True)
    d1, d2 = data / "drop_1", data / "drop_2"

    split = run(tmp_path / "split.db", tmp_path / "split", [d1], [d2])
    together = run(tmp_path / "together.db", tmp_path / "together", [d1, d2])
    rerun = run(tmp_path / "split.db", tmp_path / "rerun", [d1], [d2], [d1])  # same db again

    assert split == together
    assert split == rerun
    assert len(split) == 5
    quality = json.loads(split["data_quality.json"])
    assert quality["orphan_events"] > 0 and quality["lead_rows_rejected"] > 0
    # sanity: every lead row is a lead, a rejection, or a merge
    leads = sum(1 for _ in csv.DictReader(split["lead_report.csv"].splitlines()))
    assert quality["lead_rows_total"] == leads + quality["lead_rows_rejected"] + quality["duplicate_lead_rows_merged"]
