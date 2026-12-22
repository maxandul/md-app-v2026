-- The hourly reading of the mailbox is on by default (idempotent).
-- An existing database is switched on once, unless HR has used the switch before (an audit entry
-- mail_scan_schedule_changed): then the setting HR chose stays. A new database starts with it on
-- (schema.sql). The practice stock switches it off where it is built.
UPDATE mail_scan_schedule SET enabled=1
 WHERE id=1 AND NOT EXISTS (SELECT 1 FROM audit_log WHERE action='mail_scan_schedule_changed')
