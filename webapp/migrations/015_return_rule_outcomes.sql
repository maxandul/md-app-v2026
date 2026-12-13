-- Return rules in the live intake (additive, idempotent).
-- hr_return_rule_outcomes: one raw decision of return_rules per PDF intake, the
-- analysis it rests on (OCR row text when read) and the result of the takeover.
-- Raw, not resolved: the rules between returns are applied over all open
-- intakes when read, so a stored row never goes stale by a later intake.
-- hr_return_rule_settings: a single row with the mode off, propose or apply.
CREATE TABLE IF NOT EXISTS hr_return_rule_outcomes (
 import_id INTEGER PRIMARY KEY REFERENCES word_pdf_imports(id),
 outcome TEXT NOT NULL,
 reason TEXT NOT NULL,
 detail TEXT NOT NULL DEFAULT '',
 document_type TEXT NOT NULL DEFAULT 'unknown',
 source TEXT NOT NULL DEFAULT 'none',
 case_id TEXT NOT NULL DEFAULT '',
 person_number TEXT NOT NULL DEFAULT '',
 part_kind TEXT NOT NULL DEFAULT '',
 rating TEXT NOT NULL DEFAULT '',
 employment_decision TEXT NOT NULL DEFAULT '',
 layout_validated INTEGER NOT NULL DEFAULT 0 CHECK (layout_validated IN (0,1)),
 creates_part INTEGER NOT NULL DEFAULT 0 CHECK (creates_part IN (0,1)),
 fingerprint TEXT NOT NULL DEFAULT '',
 sha256 TEXT NOT NULL DEFAULT '',
 feedback_manager_pn TEXT NOT NULL DEFAULT '',
 feedback_cycle_id INTEGER,
 notice TEXT NOT NULL DEFAULT '',
 text_source TEXT NOT NULL DEFAULT 'layer' CHECK (text_source IN ('layer','ocr_lines','ocr_rows')),
 ocr_code TEXT NOT NULL DEFAULT '',
 ocr_facts_json TEXT NOT NULL DEFAULT '{}',
 ocr_parsed_json TEXT NOT NULL DEFAULT '',
 positions_json TEXT NOT NULL DEFAULT '',
 error_code TEXT NOT NULL DEFAULT '',
 rules_version TEXT NOT NULL,
 evaluated_at TEXT NOT NULL,
 applied INTEGER NOT NULL DEFAULT 0 CHECK (applied IN (0,1)),
 apply_code TEXT NOT NULL DEFAULT '',
 handoff_code TEXT NOT NULL DEFAULT '',
 applied_document_id INTEGER REFERENCES official_documents(id),
 applied_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_return_rule_outcomes_case ON hr_return_rule_outcomes(case_id,part_kind);
CREATE TABLE IF NOT EXISTS hr_return_rule_settings (
 id INTEGER PRIMARY KEY CHECK (id = 1),
 mode TEXT NOT NULL DEFAULT 'off' CHECK (mode IN ('off','propose','apply')),
 updated_at TEXT NOT NULL DEFAULT '',
 updated_by INTEGER REFERENCES app_users(id)
);
INSERT OR IGNORE INTO hr_return_rule_settings (id, mode) VALUES (1, 'off')
