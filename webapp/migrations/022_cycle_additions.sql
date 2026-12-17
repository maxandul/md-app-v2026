-- New people after the first dispatch of a cycle (additive, idempotent).
-- Once anything of a cycle was dispatched, the cycle no longer follows the master data by
-- itself. People and employments planned on the current stock but without a conversation
-- there are proposed to HR (``cycle_additions``). hr_cycle_additions keeps what HR decided
-- for one person and employment in one cycle, with who and when: 'added' (the conversation
-- was created) or 'declined' (not taken up, the proposal does not come back for them).
CREATE TABLE IF NOT EXISTS hr_cycle_additions (
 id INTEGER PRIMARY KEY,
 cycle_id INTEGER NOT NULL REFERENCES cycles(id),
 person_number TEXT NOT NULL,
 assignment_number TEXT NOT NULL,
 decision TEXT NOT NULL CHECK (decision IN ('added','declined')),
 user_id INTEGER REFERENCES app_users(id),
 created_at TEXT NOT NULL,
 UNIQUE (cycle_id, person_number, assignment_number)
)
