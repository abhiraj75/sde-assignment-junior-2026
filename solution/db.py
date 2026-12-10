"""SQLite schema: ingested_files, rejections, leads, events (append-only ledger)."""
from __future__ import annotations

import sqlite3

SCHEMA = """
-- one row per ingested file + its counts
CREATE TABLE IF NOT EXISTS ingested_files (
    sha256          TEXT PRIMARY KEY,
    path            TEXT NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('leads', 'events')),
    ingested_at     TEXT NOT NULL,
    -- lead files
    rows_total      INTEGER NOT NULL DEFAULT 0,
    rows_rejected   INTEGER NOT NULL DEFAULT 0,
    rows_merged     INTEGER NOT NULL DEFAULT 0,
    field_warnings  INTEGER NOT NULL DEFAULT 0,
    -- event files
    lines_total     INTEGER NOT NULL DEFAULT 0,
    malformed       INTEGER NOT NULL DEFAULT 0,
    duplicates      INTEGER NOT NULL DEFAULT 0
);

-- rejected lead rows, no PII
CREATE TABLE IF NOT EXISTS rejections (
    file_sha    TEXT NOT NULL REFERENCES ingested_files (sha256) DEFERRABLE INITIALLY DEFERRED,
    workflow_id TEXT NOT NULL,
    batch_id    TEXT NOT NULL,
    row_number  INTEGER NOT NULL,
    reason      TEXT NOT NULL,
    PRIMARY KEY (file_sha, row_number)
);

-- current state of each lead
CREATE TABLE IF NOT EXISTS leads (
    id           INTEGER PRIMARY KEY,
    workflow_id  TEXT NOT NULL,
    phone_hash   TEXT NOT NULL,
    phone_last4  TEXT NOT NULL CHECK (length(phone_last4) = 4),
    phone_enc    BLOB NOT NULL,
    name_enc     BLOB NOT NULL,
    external_ref TEXT NOT NULL,
    batch_id     TEXT NOT NULL,          -- from the first row, never updated
    fields_json  TEXT NOT NULL,          -- other non-PII fields
    UNIQUE (workflow_id, phone_hash)
);

-- the ledger
CREATE TABLE IF NOT EXISTS events (
    event_id         TEXT PRIMARY KEY,   -- dedupes across drops
    event_type       TEXT,
    workflow_id      TEXT,
    call_id          TEXT,
    occurred_at      INTEGER NOT NULL,   -- epoch seconds
    phone_hash       TEXT,               -- NULL: no/invalid phone
    disposition_code TEXT,
    file_sha         TEXT NOT NULL REFERENCES ingested_files (sha256) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS events_by_phone ON events (workflow_id, phone_hash);
CREATE INDEX IF NOT EXISTS events_by_call  ON events (workflow_id, call_id);

-- append-only: refuse edits
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
"""


def connect(path: str) -> sqlite3.Connection:
    """Open the database, creating tables if needed."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn
