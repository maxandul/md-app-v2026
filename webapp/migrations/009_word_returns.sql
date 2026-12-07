CREATE TABLE hr_word_returns (
    id INTEGER PRIMARY KEY,
    sha256 TEXT NOT NULL UNIQUE,
    original_filename TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    parsed_json TEXT NOT NULL,
    obligation_id INTEGER REFERENCES document_obligations(id),
    created_at TEXT NOT NULL,
    assigned_at TEXT NOT NULL DEFAULT '',
    assignment_note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX hr_word_returns_obligation ON hr_word_returns(obligation_id);
