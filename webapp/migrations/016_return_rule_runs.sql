-- Batch takeovers of the return rules (additive, idempotent).
-- One row per run of «Alle eindeutigen übernehmen», kept on the server so that
-- the batches of one run share exactly one backup. A run is active while
-- finished_at is empty and it was used within the last 30 minutes. The client
-- only ever names the id the server gave it, checked against this table.
-- Only codes and counts are stored, never names or file names.
CREATE TABLE IF NOT EXISTS hr_return_rule_runs (
 id INTEGER PRIMARY KEY,
 user_id INTEGER REFERENCES app_users(id),
 phase TEXT NOT NULL DEFAULT 'evaluate' CHECK (phase IN ('evaluate','apply','done')),
 backup TEXT NOT NULL DEFAULT '',
 total INTEGER NOT NULL DEFAULT 0,
 counts_json TEXT NOT NULL DEFAULT '{}',
 handoff_json TEXT NOT NULL DEFAULT '{}',
 stop_code TEXT NOT NULL DEFAULT '',
 started_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 finished_at TEXT NOT NULL DEFAULT ''
)
