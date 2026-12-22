-- The deadline of its own for a later dispatch of a cycle («Nachversand», additive).
-- follow_up_due_date: the date HR confirmed when the run started (default: day of dispatch plus
-- 14 days). Every part of the run whose own deadline is missing, past or less than 14 days away
-- gets it (document_obligations.due_date, recorded in deadline_changes). Empty: the run is the first dispatch of its
-- cycle, or started before this migration, and changes no deadline.
ALTER TABLE hr_dispatch_runs ADD COLUMN follow_up_due_date TEXT NOT NULL DEFAULT ''
