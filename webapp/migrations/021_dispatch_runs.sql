-- Dispatch runs: the documents of a cycle, prepared and handed to Outlook in one step (additive, idempotent).
-- hr_dispatch_runs: one run HR started for one cycle with one confirmation, with its mode
-- (send now or Outlook drafts), the sender, the subject and text used for all its mails
-- (edited for this run only), the optional limit to areas or managers (scope_json), the
-- stage key shared by all its packages and the key of the confirmation it came from
-- (request_key, a second click on the same confirmation starts nothing new). held_json:
-- the parts held back when it started, counted per reason. pause_code: why the run is
-- held (Outlook not reachable, encryption not confirmed, unclear outcome, recipients not
-- sent), HR goes on with «Weiter» or «Erneut versuchen». A run ends when every manager
-- is done or HR ends it.
-- hr_dispatch_run_items: at most one entry per manager and run. The package and its
-- mail stay documented in word_dispatch_packages and word_mail_deliveries. The entry
-- says what the run did for the manager: 'processing' (committed before Outlook is
-- called, outcome unclear while it stays), 'sent_confirmed', 'draft_created' or 'failed'
-- (fixed error_code, nothing reached Outlook). documents: the parts in its package.
CREATE TABLE IF NOT EXISTS hr_dispatch_runs (
 id INTEGER PRIMARY KEY,
 cycle_id INTEGER NOT NULL REFERENCES cycles(id),
 user_id INTEGER REFERENCES app_users(id),
 mode TEXT NOT NULL CHECK (mode IN ('send','draft')),
 sender_email TEXT NOT NULL,
 subject_template TEXT NOT NULL,
 body_template TEXT NOT NULL,
 scope_json TEXT NOT NULL DEFAULT '{}',
 stage_key TEXT NOT NULL,
 request_key TEXT NOT NULL UNIQUE,
 held_json TEXT NOT NULL DEFAULT '{}',
 pause_code TEXT NOT NULL DEFAULT '',
 stop_code TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 finished_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS hr_dispatch_run_items (
 id INTEGER PRIMARY KEY,
 run_id INTEGER NOT NULL REFERENCES hr_dispatch_runs(id),
 manager_pn TEXT NOT NULL,
 package_id INTEGER REFERENCES word_dispatch_packages(id),
 status TEXT NOT NULL CHECK (status IN ('processing','sent_confirmed','draft_created','failed')),
 error_code TEXT NOT NULL DEFAULT '',
 documents INTEGER NOT NULL DEFAULT 0,
 resolved_by INTEGER REFERENCES app_users(id),
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 UNIQUE (run_id, manager_pn)
);
CREATE INDEX IF NOT EXISTS hr_dispatch_run_items_package ON hr_dispatch_run_items(package_id)
