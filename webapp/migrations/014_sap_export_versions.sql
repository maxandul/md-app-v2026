DROP INDEX IF EXISTS idx_sap_export_rows_batch;
CREATE TABLE sap_export_rows_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES sap_export_batches(id) ON DELETE CASCADE,
    dialog_event_id INTEGER NOT NULL REFERENCES dialog_events(id),
    case_id TEXT NOT NULL REFERENCES dialog_cases(case_id),
    source_document_id INTEGER REFERENCES official_documents(id),
    source_version TEXT NOT NULL,
    employee_pn TEXT NOT NULL,
    employment_assignment TEXT NOT NULL,
    assessment_type INTEGER NOT NULL DEFAULT 1 CHECK (assessment_type = 1),
    it9075_start TEXT NOT NULL,
    it9075_end TEXT NOT NULL,
    dialog_date TEXT NOT NULL,
    assessment_period_start TEXT NOT NULL,
    assessment_period_end TEXT NOT NULL,
    overall_rating TEXT NOT NULL CHECK (overall_rating IN ('A', 'B', 'C', 'D', 'E')),
    evidence_json TEXT NOT NULL DEFAULT '{}',
    correction_of INTEGER REFERENCES sap_export_rows_new(id),
    UNIQUE (dialog_event_id, source_version)
);

INSERT INTO sap_export_rows_new (id,batch_id,dialog_event_id,case_id,source_document_id,source_version,employee_pn,employment_assignment,assessment_type,it9075_start,it9075_end,dialog_date,assessment_period_start,assessment_period_end,overall_rating) SELECT id,batch_id,dialog_event_id,case_id,source_document_id,source_version,employee_pn,employment_assignment,assessment_type,it9075_start,it9075_end,dialog_date,assessment_period_start,assessment_period_end,overall_rating FROM sap_export_rows;
DROP TABLE sap_export_rows;
ALTER TABLE sap_export_rows_new RENAME TO sap_export_rows;
CREATE INDEX idx_sap_export_rows_batch ON sap_export_rows(batch_id,employee_pn);
