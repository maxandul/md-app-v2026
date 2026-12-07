DROP VIEW hr_return_status;
CREATE VIEW hr_return_status AS
WITH base AS (
    SELECT d.id AS document_id,d.cycle_id,d.is_current,
        COALESCE(o.manager_pn,d.manager_pn) AS manager_pn,
        r.evidence_id,r.signature_status,r.external_followup,
        (d.variant<>'administrative' AND COALESCE(c.overall_rating_code IN ('D','E'),0)) AS required,
        (COALESCE(h.status='staged',0) OR d.handoff_status='staged'
            OR COALESCE(s.handoff_status='staged',0)) AS locally_staged
    FROM official_documents d JOIN hr_return_reviews r ON r.document_id=d.id
    JOIN dialog_cases c ON c.case_id=d.case_id
    LEFT JOIN hr_resolved_obligations o ON o.id=d.document_obligation_id
    LEFT JOIN hr_return_evidence e ON e.id=r.evidence_id
    LEFT JOIN official_documents s ON s.id=e.legacy_document_id
    LEFT JOIN hr_return_handoffs h ON h.document_id=d.id
), readiness AS (
    SELECT *, (NOT required OR signature_status IN ('confirmed','legacy_confirmed')) AS signature_ready,
        (external_followup<>'' OR (locally_staged AND required
            AND signature_status NOT IN ('confirmed','legacy_confirmed'))) AS external_open
    FROM base
)
SELECT *, (signature_ready AND locally_staged AND NOT external_open) AS complete
FROM readiness;
