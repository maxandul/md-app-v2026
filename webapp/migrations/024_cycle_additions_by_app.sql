-- New people the app took up by itself (additive).
-- After master data are written, the running cycle takes up the people it proposes
-- (``cycle_additions.take_up_by_app``). by_app=1 marks such a row in hr_cycle_additions, and
-- its user_id stays empty. user_id alone cannot tell it: it is empty as well for a decision of
-- HR made while login is off (practice mode). Rows before this migration were all decided by HR.
ALTER TABLE hr_cycle_additions ADD COLUMN by_app INTEGER NOT NULL DEFAULT 0 CHECK (by_app IN (0, 1))
