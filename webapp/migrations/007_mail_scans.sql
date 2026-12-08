CREATE TABLE hr_mail_scans (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    result_json TEXT NOT NULL DEFAULT '{}',
    error_message TEXT NOT NULL DEFAULT ''
);
CREATE TABLE hr_mail_scan_messages (
    scan_id INTEGER NOT NULL REFERENCES hr_mail_scans(id),
    message_id INTEGER NOT NULL REFERENCES inbound_mail_messages(id),
    PRIMARY KEY (scan_id, message_id)
);
CREATE TABLE hr_mail_texts (
    message_id INTEGER PRIMARY KEY REFERENCES inbound_mail_messages(id),
    body_text TEXT,
    preview_text TEXT NOT NULL DEFAULT '',
    read_error TEXT NOT NULL DEFAULT '',
    original_inbox INTEGER NOT NULL DEFAULT 1 CHECK (original_inbox IN (0,1))
);
