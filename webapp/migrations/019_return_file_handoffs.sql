-- One handoff per file of a document: the data source PDF (file_role 'document') and the
-- signed scan (file_role 'scan') are handed to the robot separately, each at most once.
-- The visual check of the signatures is abolished: D or E without a scan only carries
-- the note «Scan erforderlich». signature_status stays as a column for the old model.
DROP VIEW hr_return_status;
CREATE TABLE hr_return_file_handoffs (
    document_id INTEGER NOT NULL REFERENCES official_documents(id),
    file_role TEXT NOT NULL CHECK(file_role IN ('document','scan')),
    evidence_id INTEGER REFERENCES hr_return_evidence(id),
    source_sha256 TEXT NOT NULL,
    destination TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('processing','failed','uncertain','staged')),
    error_message TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    completed_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(document_id,file_role)
);
-- The former single handoff handed over the scan when it named a scan evidence (D or E)
-- or when the data source itself was a scan (file name with _HANDSCAN), else the PDF.
INSERT INTO hr_return_file_handoffs(document_id,file_role,evidence_id,source_sha256,destination,status,
        error_message,started_at,completed_at)
    SELECT h.document_id,
        CASE WHEN h.evidence_id IS NOT NULL OR COALESCE(r.source_role,'')='scan' THEN 'scan' ELSE 'document' END,
        h.evidence_id,h.source_sha256,h.destination,h.status,h.error_message,h.started_at,h.completed_at
    FROM hr_return_handoffs h LEFT JOIN hr_return_reviews r ON r.document_id=h.document_id;
DROP TABLE hr_return_handoffs;
ALTER TABLE hr_return_file_handoffs RENAME TO hr_return_handoffs;
-- Documents held back until now because of the signature check (D or E, or a result
-- «signature_required» of the return rules) and not handed over in any way. They are
-- filed by «Jetzt ablegen» (return_decisions.FILE_BACKLOG_AUTOMATICALLY).
CREATE TABLE hr_return_filing_backlog (
    document_id INTEGER PRIMARY KEY REFERENCES official_documents(id),
    created_at TEXT NOT NULL
);
INSERT INTO hr_return_filing_backlog(document_id,created_at)
    SELECT d.id,strftime('%Y-%m-%dT%H:%M:%fZ','now')
    FROM official_documents d JOIN hr_return_reviews r ON r.document_id=d.id
    JOIN dialog_cases c ON c.case_id=d.case_id
    WHERE d.is_current=1 AND d.variant<>'administrative' AND d.document_kind IN ('review','outlook')
      AND r.external_followup='' AND COALESCE(d.handoff_status,'')<>'staged'
      AND NOT EXISTS(SELECT 1 FROM hr_return_handoffs h WHERE h.document_id=d.id)
      AND NOT EXISTS(SELECT 1 FROM hr_return_evidence e JOIN official_documents s ON s.id=e.legacy_document_id
          WHERE e.id=r.evidence_id AND s.handoff_status='staged')
      AND (COALESCE(c.overall_rating_code IN ('D','E'),0)
          OR EXISTS(SELECT 1 FROM hr_return_rule_outcomes o
              WHERE o.applied_document_id=d.id AND o.handoff_code='signature_required'));
-- Derived status per document. due_file: the file still to hand over ('scan', 'document'
-- or ''). A scan is due when present and not handed over, the PDF only while no scan is
-- present. scan_missing is the note «Scan erforderlich». A handoff in an unclear state is
-- never due again until HR clarifies it.
CREATE VIEW hr_return_status AS
WITH base AS (
    SELECT d.id AS document_id,d.cycle_id,d.is_current,
        COALESCE(o.manager_pn,d.manager_pn) AS manager_pn,
        r.source_role,r.evidence_id,r.external_followup,
        (d.variant<>'administrative' AND COALESCE(c.overall_rating_code IN ('D','E'),0)) AS scan_required,
        (r.source_role='scan' OR r.evidence_id IS NOT NULL) AS scan_present,
        COALESCE(hd.status,'') AS document_handoff,
        COALESCE(hs.status,'') AS scan_handoff,
        (COALESCE(hd.status='staged',0) OR (hd.document_id IS NULL AND hs.document_id IS NULL
            AND COALESCE(d.handoff_status='staged',0))) AS document_staged,
        (COALESCE(hs.status='staged',0) OR COALESCE(s.handoff_status='staged',0)) AS scan_staged
    FROM official_documents d JOIN hr_return_reviews r ON r.document_id=d.id
    JOIN dialog_cases c ON c.case_id=d.case_id
    LEFT JOIN hr_resolved_obligations o ON o.id=d.document_obligation_id
    LEFT JOIN hr_return_evidence e ON e.id=r.evidence_id
    LEFT JOIN official_documents s ON s.id=e.legacy_document_id
    LEFT JOIN hr_return_handoffs hd ON hd.document_id=d.id AND hd.file_role='document'
    LEFT JOIN hr_return_handoffs hs ON hs.document_id=d.id AND hs.file_role='scan'
), derived AS (
    SELECT *,
        (scan_required AND NOT scan_present) AS scan_missing,
        (document_staged OR scan_staged) AS locally_staged,
        (document_handoff IN ('processing','uncertain') OR scan_handoff IN ('processing','uncertain')) AS handoff_unclear,
        CASE WHEN scan_present AND NOT scan_staged AND scan_handoff NOT IN ('processing','uncertain') THEN 'scan'
            WHEN NOT scan_present AND NOT document_staged AND document_handoff NOT IN ('processing','uncertain')
                THEN 'document'
            ELSE '' END AS due_file,
        (external_followup<>'') AS external_open
    FROM base
)
SELECT *, (due_file='' AND NOT handoff_unclear AND NOT external_open AND NOT scan_missing AND locally_staged)
    AS complete
FROM derived
