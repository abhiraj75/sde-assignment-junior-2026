"""Ingest a drop: validate and merge leads, append events to the ledger."""
from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .normalize import norm_header, parse_date, parse_decimal, parse_enum, parse_phone, parse_ts
from .pii import encrypt, phone_hash


# ---------- schemas ----------

@dataclass(frozen=True)
class Field:
    name: str
    type: str                      # string | phone | date | decimal | enum
    required: bool = False
    pii: bool = False
    reference: bool = False        # -> external_ref
    aliases: tuple[str, ...] = ()
    values: tuple[str, ...] = ()   # enum only
    default: str | None = None


@dataclass(frozen=True)
class Schema:
    workflow_id: str
    fields: tuple[Field, ...]

    @property
    def reference(self) -> Field:
        return next(f for f in self.fields if f.reference)

    def header_map(self) -> dict[str, str]:
        """Normalised header or alias -> field name."""
        return {norm_header(text): f.name for f in self.fields for text in (f.name, *f.aliases)}


def load_schemas(schema_dir: Path) -> dict[str, Schema]:
    """Read every <workflow>.json schema."""
    schemas = {}
    for path in sorted(schema_dir.glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        fields = tuple(
            Field(name=f["name"], type=f["type"], required=f.get("required", False),
                  pii=f.get("pii", False), reference=f.get("reference", False),
                  aliases=tuple(f.get("aliases", [])), values=tuple(f.get("values", [])),
                  default=f.get("default"))
            for f in raw["fields"])
        schemas[raw["workflow_id"]] = Schema(raw["workflow_id"], fields)
    return schemas


# ---------- lead rows ----------

def parse_value(field: Field, raw: str) -> str | None:
    """Parse by field type; None if invalid."""
    if field.type == "string":
        return raw
    if field.type == "phone":
        return parse_phone(raw)
    if field.type == "date":
        d = parse_date(raw)
        return d.isoformat() if d else None
    if field.type == "decimal":
        amount = parse_decimal(raw)
        return str(amount) if amount is not None else None
    if field.type == "enum":
        return parse_enum(raw, list(field.values))
    raise ValueError(f"unknown field type {field.type!r} for field {field.name!r}")


def validate_row(schema: Schema, row: dict[str, str]) -> tuple[str | None, dict[str, str | None], int]:
    """Check fields in schema order -> (reject reason, values, warnings)."""
    values: dict[str, str | None] = {}
    warnings = 0
    for field in schema.fields:
        raw = row.get(field.name, "")
        if raw == "":
            if field.required:
                return f"missing_required:{field.name}", {}, 0
            values[field.name] = None
            continue
        value = parse_value(field, raw)
        if value is None:
            if field.type == "phone":
                return "invalid_phone", {}, 0
            if field.required:  # unreachable with the given schemas
                return f"missing_required:{field.name}", {}, 0
            warnings += 1  # bad optional value -> None
        values[field.name] = value
    return None, values, warnings


def upsert_lead(conn: sqlite3.Connection, schema: Schema, values: dict[str, str | None],
                batch_id: str) -> bool:
    """Insert a new lead, or merge into the existing one. True if merged."""
    phone = values["phone"]
    assert phone is not None  # valid rows always have a phone
    key = phone_hash(phone)
    extra = {f.name: values[f.name] for f in schema.fields if not f.pii and not f.reference}

    existing = conn.execute("SELECT id, fields_json FROM leads WHERE workflow_id = ? AND phone_hash = ?",
                            (schema.workflow_id, key)).fetchone()
    # merge: non-null new values win
    if existing:
        merged = json.loads(existing[1])
        merged.update({k: v for k, v in extra.items() if v is not None})
    else:
        merged = extra
    # fill defaults into fields still empty
    for f in schema.fields:
        if f.default is not None and merged.get(f.name) is None and f.name in merged:
            merged[f.name] = f.default

    # name and ref are required, so always overwrite
    name_enc = encrypt(values["customer_name"] or "")
    external_ref = values[schema.reference.name]
    if existing:  # batch_id stays from the first row
        conn.execute("UPDATE leads SET name_enc = ?, external_ref = ?, fields_json = ? WHERE id = ?",
                     (name_enc, external_ref, json.dumps(merged, sort_keys=True), existing[0]))
        return True
    conn.execute(
        "INSERT INTO leads (workflow_id, phone_hash, phone_last4, phone_enc, name_enc, external_ref,"
        " batch_id, fields_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (schema.workflow_id, key, phone[-4:], encrypt(phone), name_enc, external_ref, batch_id,
         json.dumps(merged, sort_keys=True)))
    return False


def ingest_leads_file(conn: sqlite3.Connection, path: Path, schema: Schema, sha: str) -> dict[str, int]:
    """Validate each row: reject it, or create/merge its lead."""
    batch_id = path.stem
    counts = {"rows_total": 0, "rows_rejected": 0, "rows_merged": 0, "field_warnings": 0}
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as f:  # bad bytes -> U+FFFD
        reader = csv.reader(f)
        header = next(reader, [])
        header_map = schema.header_map()
        columns = [header_map.get(norm_header(h)) for h in header]  # None = unknown column
        for cells in reader:
            if all(c.strip() == "" for c in cells):
                continue  # blank row: skip, don't count
            counts["rows_total"] += 1
            row_number = counts["rows_total"]
            row: dict[str, str] = {}
            for name, cell in zip(columns, cells):
                if name and name not in row:  # first matching column wins
                    row[name] = cell.strip()
            reason, values, warnings = validate_row(schema, row)
            if reason:
                counts["rows_rejected"] += 1
                conn.execute("INSERT INTO rejections VALUES (?, ?, ?, ?, ?)",
                             (sha, schema.workflow_id, batch_id, row_number, reason))
                continue
            counts["field_warnings"] += warnings
            counts["rows_merged"] += upsert_lead(conn, schema, values, batch_id)
    return counts


# ---------- events ----------

def ingest_events_file(conn: sqlite3.Connection, path: Path, sha: str) -> dict[str, int]:
    """Count malformed and duplicate lines; store events with hashed phones."""
    counts = {"lines_total": 0, "malformed": 0, "duplicates": 0}
    rows = []
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.strip():
                continue
            counts["lines_total"] += 1
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                event = None
            occurred_at = parse_ts(event.get("occurred_at")) if isinstance(event, dict) else None
            # malformed: bad JSON, no event_id, or bad timestamp
            if not isinstance(event, dict) or not event.get("event_id") or occurred_at is None:
                counts["malformed"] += 1
                continue
            phone = event.get("phone")
            canonical = parse_phone(phone) if isinstance(phone, str) else None
            payload = event.get("payload")
            code = payload.get("disposition_code") if isinstance(payload, dict) else None
            rows.append((str(event["event_id"]), event.get("event_type"), event.get("workflow_id"),
                         event.get("call_id"), occurred_at, phone_hash(canonical) if canonical else None,
                         code, sha))
    # duplicates = rows the primary key ignored
    before = conn.total_changes
    conn.executemany("INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    counts["duplicates"] = len(rows) - (conn.total_changes - before)
    return counts


# ---------- drop ----------

def ingest_drop(conn: sqlite3.Connection, drop: Path, schemas: dict[str, Schema]) -> list[str]:
    """Lead files first, then event files, each in filename order."""
    log = []
    for path in sorted((drop / "leads").glob("*/*.csv")):
        workflow_id = path.parent.name
        if workflow_id not in schemas:
            raise SystemExit(f"{path}: no schema for workflow {workflow_id!r}")
        schema = schemas[workflow_id]
        log.append(_ingest_file(conn, path, "leads", lambda sha: ingest_leads_file(conn, path, schema, sha)))
    for path in sorted((drop / "events").glob("*.jsonl")):
        log.append(_ingest_file(conn, path, "events", lambda sha: ingest_events_file(conn, path, sha)))
    return log


def _ingest_file(conn: sqlite3.Connection, path: Path, kind: str, work) -> str:
    """Skip a known file; else ingest it in one transaction."""
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    if conn.execute("SELECT 1 FROM ingested_files WHERE sha256 = ?", (sha,)).fetchone():
        return f"skip   {path} (already ingested)"
    with conn:  # rows + file record commit together
        counts = work(sha)
        cols = ", ".join(counts)
        conn.execute(
            f"INSERT INTO ingested_files (sha256, path, kind, ingested_at, {cols})"
            f" VALUES (?, ?, ?, ?{', ?' * len(counts)})",
            (sha, str(path), kind, datetime.now(timezone.utc).isoformat(), *counts.values()))
    return f"ingest {path} {counts}"
