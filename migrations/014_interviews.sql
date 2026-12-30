-- Interviews with a date (job page, Status "Coming up"). source_message_id is for the Gmail spotter (part 3).
CREATE TABLE interviews (
  id INTEGER PRIMARY KEY,
  opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
  person_id INTEGER REFERENCES people(id),
  starts_at TEXT NOT NULL,            -- YYYY-MM-DD or YYYY-MM-DD HH:MM
  note TEXT,
  source_message_id TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX ix_interviews_start ON interviews (starts_at);
