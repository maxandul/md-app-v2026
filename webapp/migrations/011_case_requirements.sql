CREATE TABLE hr_part_requirements (
 obligation_id INTEGER PRIMARY KEY REFERENCES document_obligations(id),
 mode TEXT NOT NULL CHECK(mode IN ('required','waived')),
 revision INTEGER NOT NULL,
 reason TEXT NOT NULL,
 effective_date TEXT NOT NULL,
 user_id INTEGER REFERENCES app_users(id),
 updated_at TEXT NOT NULL
);
CREATE TABLE hr_probation_outlook_decisions (
 case_id TEXT PRIMARY KEY REFERENCES dialog_cases(case_id),
 source_document_id INTEGER NOT NULL REFERENCES official_documents(id),
 outcome TEXT NOT NULL CHECK(outcome IN ('requested','waived')),
 target_case_id TEXT REFERENCES dialog_cases(case_id),
 revision INTEGER NOT NULL,
 reason TEXT NOT NULL,
 proposal_json TEXT NOT NULL,
 user_id INTEGER REFERENCES app_users(id),
 updated_at TEXT NOT NULL
);
CREATE VIEW hr_probation_outlook_options AS
SELECT o.*,d.id AS source_document_id,
 json_extract(d.data_block_json,'$.period_end') AS probation_end,
 date(json_extract(d.data_block_json,'$.period_end'),'+1 day') AS proposed_start,
 min(substr(json_extract(d.data_block_json,'$.period_end'),1,4)||'-12-31',
     COALESCE(NULLIF(a.exit_date,''),'9999-12-31')) AS proposed_end,
 pd.outcome AS decision,pd.target_case_id,
 (SELECT x.case_id FROM hr_resolved_obligations x
   JOIN dialog_cases xc ON xc.case_id=x.case_id JOIN cycles cy ON cy.id=x.cycle_id
   WHERE x.employee_pn=o.employee_pn AND x.assignment_number=o.assignment_number
     AND x.document_kind='outlook' AND x.active=1 AND x.event_status<>'cancelled'
     AND (x.required=1 OR EXISTS(SELECT 1 FROM official_documents od WHERE od.case_id=x.case_id AND od.document_kind='outlook' AND od.is_current=1))
     AND COALESCE(x.assigned_period_start,NULLIF(xc.period_start,''),printf('%04d-01-01',cy.outlook_year))<=
       min(substr(json_extract(d.data_block_json,'$.period_end'),1,4)||'-12-31',COALESCE(NULLIF(a.exit_date,''),'9999-12-31'))
     AND COALESCE(x.assigned_period_end,NULLIF(xc.period_end,''),printf('%04d-12-31',cy.outlook_year))>=date(json_extract(d.data_block_json,'$.period_end'),'+1 day')
     AND substr(COALESCE(x.assigned_period_end,NULLIF(xc.period_end,''),printf('%04d-12-31',cy.outlook_year)),1,4)=substr(json_extract(d.data_block_json,'$.period_end'),1,4)
   ORDER BY x.id LIMIT 1) AS existing_case_id
FROM hr_resolved_obligations o
JOIN employment_assignments a ON a.person_number=o.employee_pn AND a.assignment_number=o.assignment_number
JOIN official_documents d ON d.case_id=o.case_id AND d.document_kind='review' AND d.is_current=1 AND d.variant<>'administrative'
LEFT JOIN hr_probation_outlook_decisions pd ON pd.case_id=o.case_id
WHERE a.active=1 AND o.event_type='probation_review' AND o.document_kind='review' AND o.active=1 AND o.event_status<>'cancelled'
 AND json_extract(d.data_block_json,'$.employment_continues')='ja'
 AND json_extract(d.data_block_json,'$.conducted')<>'nein'
 AND json_extract(d.data_block_json,'$.period_end')<substr(json_extract(d.data_block_json,'$.period_end'),1,4)||'-06-30'
 AND date(json_extract(d.data_block_json,'$.period_end'),'+1 day')<=min(substr(json_extract(d.data_block_json,'$.period_end'),1,4)||'-12-31',COALESCE(NULLIF(a.exit_date,''),'9999-12-31'));
