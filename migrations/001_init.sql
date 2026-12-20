-- Stage 1 schema: tracker. Later stages add tables via 002_*.sql, 003_*.sql ...
-- Dates are stored as ISO text (YYYY-MM-DD) so they sort and compare correctly in SQLite.

CREATE TABLE organizations (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  type TEXT,                      -- lab, nonprofit, company, fellowship ...
  country TEXT,
  url TEXT,
  notes TEXT,
  -- Work-authorization policy is a stored field per employer (checked, never assumed).
  hires_international TEXT NOT NULL DEFAULT 'unknown'
      CHECK (hires_international IN ('yes','no','unknown')),
  sponsorship_notes TEXT,
  extra_json TEXT NOT NULL DEFAULT '{}',   -- spreadsheet columns we don't model, kept for round-trip
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX ux_org_name ON organizations (lower(name));

CREATE TABLE people (
  id INTEGER PRIMARY KEY,
  org_id INTEGER REFERENCES organizations(id),
  name TEXT NOT NULL,
  role TEXT,
  relationship TEXT,              -- alumni, team lead, poster, other
  profile_url TEXT,               -- stored link only; the app never visits it
  email TEXT,
  pasted_text TEXT,               -- profile text you paste in (used for drafting)
  warm INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'new'
      CHECK (status IN ('new','drafted','sent','replied','call booked','applied','rejected','offer')),
  last_contacted TEXT,
  source_sheet TEXT,              -- which xlsx sheet it came from, so export puts it back
  notes TEXT,
  extra_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX ux_person ON people (lower(name), coalesce(org_id, 0));

CREATE TABLE opportunities (
  id INTEGER PRIMARY KEY,
  org_id INTEGER REFERENCES organizations(id),
  title TEXT NOT NULL,
  level TEXT,
  location TEXT,
  deadline TEXT,
  url TEXT,
  track TEXT,                     -- ai_for_good | cv_robotics_research | investigative | other
  fit_score REAL,
  notes TEXT,
  status TEXT NOT NULL DEFAULT 'new'
      CHECK (status IN ('new','drafted','sent','replied','call booked','applied','rejected','offer')),
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Append-only log of what happened. Statuses are derived from this plus a forward-only rule.
CREATE TABLE events (
  id INTEGER PRIMARY KEY,
  type TEXT NOT NULL
      CHECK (type IN ('drafted','sent','replied','call booked','applied','rejected','offer')),
  person_id INTEGER REFERENCES people(id),
  org_id INTEGER REFERENCES organizations(id),
  opportunity_id INTEGER REFERENCES opportunities(id),
  at TEXT NOT NULL,
  notes TEXT
);
CREATE INDEX ix_events_org_type ON events (org_id, type, at);

CREATE TABLE follow_ups (
  id INTEGER PRIMARY KEY,
  person_id INTEGER REFERENCES people(id),
  org_id INTEGER REFERENCES organizations(id),
  due_at TEXT NOT NULL,
  done INTEGER NOT NULL DEFAULT 0,
  note TEXT
);

-- Remembers each imported sheet's original headers so export can write them back.
CREATE TABLE sheet_meta (
  sheet TEXT PRIMARY KEY,
  headers_json TEXT NOT NULL,     -- original header order
  map_json TEXT NOT NULL          -- original header -> canonical field (or null)
);
