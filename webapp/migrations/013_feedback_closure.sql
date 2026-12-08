CREATE TABLE hr_feedback_closures (
 cycle_id INTEGER PRIMARY KEY REFERENCES cycles(id),
 status TEXT NOT NULL CHECK(status IN ('closing','closed')),
 reason TEXT NOT NULL,
 user_id INTEGER REFERENCES app_users(id),
 created_at TEXT NOT NULL,
 completed_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE hr_feedback_actions (
 id INTEGER PRIMARY KEY,
 request_key TEXT NOT NULL UNIQUE,
 cycle_id INTEGER NOT NULL REFERENCES cycles(id),
 mode TEXT NOT NULL CHECK(mode IN ('complete','individual','close','late')),
 plan_json TEXT NOT NULL,
 user_id INTEGER REFERENCES app_users(id),
 created_at TEXT NOT NULL
);
CREATE TABLE hr_feedback_handoffs (
 bundle_id INTEGER PRIMARY KEY REFERENCES feedback_bundles(id),
 action_id INTEGER NOT NULL REFERENCES hr_feedback_actions(id),
 kind TEXT NOT NULL CHECK(kind IN ('bundle','single')),
 status TEXT NOT NULL CHECK(status IN ('prepared','processing','staged','failed','uncertain')),
 target_path TEXT NOT NULL,
 sha256 TEXT NOT NULL,
 error_message TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE INDEX idx_feedback_handoffs_action ON hr_feedback_handoffs(action_id,status);
