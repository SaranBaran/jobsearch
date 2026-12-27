-- Item C: per-org follow-up chain, Dive Deeper picks, Laidlaw flag, and a log of emails the app sent after approval.
CREATE TABLE org_chains (
  org_id INTEGER PRIMARY KEY REFERENCES organizations(id),
  status TEXT NOT NULL CHECK (status IN ('active','paused','given_up','stopped')),
  started_at TEXT NOT NULL,
  note TEXT,
  updated_at TEXT
);
CREATE TABLE sends (
  id INTEGER PRIMARY KEY,
  draft_path TEXT NOT NULL,
  text_hash TEXT NOT NULL UNIQUE,     -- hash of the approved text: a second click cannot send it twice
  person_id INTEGER,
  org_id INTEGER,
  to_addr TEXT NOT NULL,
  sent_at TEXT NOT NULL,
  message_id TEXT
);
ALTER TABLE opportunities ADD COLUMN laidlaw INTEGER NOT NULL DEFAULT 0;
ALTER TABLE daily_picks ADD COLUMN purpose TEXT NOT NULL DEFAULT 'daily';   -- daily | dive | chain
ALTER TABLE daily_picks ADD COLUMN opportunity_id INTEGER REFERENCES opportunities(id);
