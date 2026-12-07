CREATE TABLE hr_mail_forwards (
    message_id INTEGER PRIMARY KEY REFERENCES inbound_mail_messages(id),
    token TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('prepared','processing','submitted','failed','uncertain')),
    subject TEXT NOT NULL,
    body_text TEXT NOT NULL,
    attachments_json TEXT NOT NULL,
    external_imports_json TEXT NOT NULL DEFAULT '[]',
    outlook_entry_id TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    submitted_at TEXT NOT NULL DEFAULT '',
    resolution_note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE hr_external_probation_imports (
    import_id INTEGER PRIMARY KEY REFERENCES word_pdf_imports(id),
    message_id INTEGER NOT NULL REFERENCES hr_mail_forwards(message_id),
    transferred_at TEXT NOT NULL
);
