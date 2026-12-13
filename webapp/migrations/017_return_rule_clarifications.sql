-- Facts HR supplied in the list of exceptions (additive, idempotent).
-- hr_return_rule_clarifications: at most one row per PDF intake with the facts
-- HR gave in the line (person, employment, document type, rating or decision,
-- conducted, chosen part) and the decision of the rules with these facts
-- (decision_json: codes and numbers only). A row counts only while sha256 and
-- rules_version equal those of the intake and of the current rules, otherwise
-- it is stale and is ignored. Nothing is taken over here: a clarified intake
-- waits for «geklärte übernehmen».
-- hr_return_rule_run_selections: which accepted intakes a run takes over
-- (no row: the clear ones without clarification, as before).
-- hr_return_rule_refresh: a new evaluation of the open intakes after a change
-- of the master data that is not finished yet, last_import_id is the last
-- intake done (no row: nothing pending).
CREATE TABLE IF NOT EXISTS hr_return_rule_clarifications (
 import_id INTEGER PRIMARY KEY REFERENCES word_pdf_imports(id),
 person_number TEXT NOT NULL DEFAULT '',
 assignment TEXT NOT NULL DEFAULT '',
 document_type TEXT NOT NULL DEFAULT '' CHECK (document_type IN ('','review','probation_review','outlook')),
 answer TEXT NOT NULL DEFAULT '' CHECK (answer IN ('','A','B','C','D','E','ja','nein')),
 conducted TEXT NOT NULL DEFAULT '' CHECK (conducted IN ('','ja','nein')),
 case_id TEXT NOT NULL DEFAULT '',
 decision_json TEXT NOT NULL DEFAULT '{}',
 decision_person TEXT NOT NULL DEFAULT '',
 sha256 TEXT NOT NULL,
 rules_version TEXT NOT NULL,
 user_id INTEGER REFERENCES app_users(id),
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hr_return_rule_run_selections (
 run_id INTEGER PRIMARY KEY REFERENCES hr_return_rule_runs(id),
 selection TEXT NOT NULL CHECK (selection IN ('plain','clarified'))
);
CREATE TABLE IF NOT EXISTS hr_return_rule_refresh (
 id INTEGER PRIMARY KEY CHECK (id = 1),
 last_import_id INTEGER NOT NULL DEFAULT 0,
 requested_at TEXT NOT NULL
)
