-- Requests to managers for returns with outcome «Nachfordern» (additive, idempotent).
-- hr_return_request_batches: one batch HR started, with its mode (send now or
-- Outlook drafts), the sender and the subject and text templates used for all
-- its mails (edited for this batch only), so that a batch in several steps
-- keeps one text. excluded_count: returns left out when it started.
-- hr_return_request_messages: at most one mail per manager and batch. A row is
-- written as 'processing' and committed before Outlook is called, afterwards
-- it is 'sent_confirmed', 'draft_created' or 'failed' (fixed error_code). A row
-- left 'processing' after an interruption is resolved by HR.
-- hr_return_request_items: the returns one mail asks for, with the sha256 of
-- the intake at that time and the reason code. A request counts for an intake
-- only while its sha256 is the same and the item is not released again
-- (released_at, «Nochmals nachfordern lassen»).
CREATE TABLE IF NOT EXISTS hr_return_request_batches (
 id INTEGER PRIMARY KEY,
 user_id INTEGER REFERENCES app_users(id),
 mode TEXT NOT NULL CHECK (mode IN ('send','draft')),
 sender_email TEXT NOT NULL,
 subject_template TEXT NOT NULL,
 body_template TEXT NOT NULL,
 excluded_count INTEGER NOT NULL DEFAULT 0,
 stop_code TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 finished_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS hr_return_request_messages (
 id INTEGER PRIMARY KEY,
 batch_id INTEGER NOT NULL REFERENCES hr_return_request_batches(id),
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
CREATE TABLE IF NOT EXISTS hr_return_request_items (
 message_id INTEGER NOT NULL REFERENCES hr_return_request_messages(id),
 import_id INTEGER NOT NULL REFERENCES word_pdf_imports(id),
 sha256 TEXT NOT NULL,
 reason TEXT NOT NULL,
 released_at TEXT NOT NULL DEFAULT '',
 released_by INTEGER REFERENCES app_users(id),
 PRIMARY KEY (message_id, import_id)
);
CREATE INDEX IF NOT EXISTS hr_return_request_items_import ON hr_return_request_items(import_id)
