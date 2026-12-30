-- Gmail spotter (UI part 3): emails that look like an interview, a rejection or a reply, waiting for her click.
-- Only matches are stored (sender, subject, one short quote), never whole emails.
CREATE TABLE mail_hits (
  id INTEGER PRIMARY KEY,
  message_id TEXT NOT NULL UNIQUE,
  received_at TEXT NOT NULL,          -- YYYY-MM-DD
  from_name TEXT,
  from_addr TEXT,
  subject TEXT,
  quote TEXT,
  kind TEXT NOT NULL CHECK (kind IN ('interview', 'rejection', 'reply', 'followup', 'unsure')),
  starts_at TEXT,                     -- YYYY-MM-DD or YYYY-MM-DD HH:MM, when the email gives one
  opportunity_id INTEGER REFERENCES opportunities(id),
  person_id INTEGER REFERENCES people(id),
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'confirmed', 'dismissed')),
  decided_at TEXT
);
CREATE INDEX ix_mail_hits_status ON mail_hits (status, kind);
