-- Reminders as a batch: one encrypted mail per manager with all overdue parts of a cycle (additive, idempotent).
-- hr_reminder_batches: one batch HR started for one cycle, with its mode (send now
-- or Outlook drafts), the sender, the subject and text templates used for all its
-- mails (edited for this batch only), the minimum gap in days between two reminders
-- to the same manager and the key of the confirmation it came from (request_key,
-- a second click on the same confirmation starts nothing new). excluded_json: the
-- parts left out when it started, counted per reason. pause_code: why the batch is
-- held (Outlook not reachable, encryption not confirmed, unclear outcome), HR goes
-- on with «Weiter». A batch ends when every manager is done or HR ends it.
-- hr_reminder_messages: at most one mail per manager and batch. A row is written
-- as 'processing' and committed before Outlook is called, afterwards it is
-- 'sent_confirmed', 'draft_created' or 'failed' (fixed error_code). A row left
-- 'processing' (outcome unclear) holds back that manager until HR says what happened.
-- hr_reminder_message_parts: the parts one mail reminds of, with their status and
-- due date at that time.
CREATE TABLE IF NOT EXISTS hr_reminder_batches (
 id INTEGER PRIMARY KEY,
 cycle_id INTEGER NOT NULL REFERENCES cycles(id),
 user_id INTEGER REFERENCES app_users(id),
 mode TEXT NOT NULL CHECK (mode IN ('send','draft')),
 sender_email TEXT NOT NULL,
 subject_template TEXT NOT NULL,
 body_template TEXT NOT NULL,
 gap_days INTEGER NOT NULL CHECK (gap_days >= 0),
 request_key TEXT NOT NULL UNIQUE,
 excluded_json TEXT NOT NULL DEFAULT '{}',
 pause_code TEXT NOT NULL DEFAULT '',
 stop_code TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 finished_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS hr_reminder_messages (
 id INTEGER PRIMARY KEY,
 batch_id INTEGER NOT NULL REFERENCES hr_reminder_batches(id),
 manager_pn TEXT NOT NULL,
 recipient_email TEXT NOT NULL,
 subject TEXT NOT NULL,
 body_html TEXT NOT NULL,
 status TEXT NOT NULL CHECK (status IN ('processing','sent_confirmed','draft_created','failed')),
 outlook_entry_id TEXT NOT NULL DEFAULT '',
 error_code TEXT NOT NULL DEFAULT '',
 resolved_by INTEGER REFERENCES app_users(id),
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 UNIQUE (batch_id, manager_pn)
);
CREATE INDEX IF NOT EXISTS hr_reminder_messages_manager ON hr_reminder_messages(manager_pn, status);
CREATE TABLE IF NOT EXISTS hr_reminder_message_parts (
 message_id INTEGER NOT NULL REFERENCES hr_reminder_messages(id),
 obligation_id INTEGER NOT NULL REFERENCES document_obligations(id),
 part_status TEXT NOT NULL,
 due_date TEXT NOT NULL,
 PRIMARY KEY (message_id, obligation_id)
);
CREATE INDEX IF NOT EXISTS hr_reminder_message_parts_obligation ON hr_reminder_message_parts(obligation_id)
