-- Stage 5b (People finder): the candidate pool lives in `people`, so the outreach drafter works unchanged.
-- pool: NULL = an ordinary tracker contact; 'lead' = found but not yet confirmed on a real page;
--       'ready' = confirmed, can be picked; 'dismissed' = never pick again ("Never" button).
ALTER TABLE people ADD COLUMN pool TEXT CHECK (pool IN ('lead', 'ready', 'dismissed'));
ALTER TABLE people ADD COLUMN is_recruiter INTEGER NOT NULL DEFAULT 0;
ALTER TABLE people ADD COLUMN found_via TEXT;          -- seed | openalex | team_page | contact | manual
ALTER TABLE people ADD COLUMN found_url TEXT;          -- the page that confirms this person
ALTER TABLE people ADD COLUMN openalex_id TEXT;
-- Evidence for every role and warm-link claim: [{signal, quote, url, source}]. Never inferred from a name.
ALTER TABLE people ADD COLUMN evidence_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE people ADD COLUMN pick_score REAL;
ALTER TABLE people ADD COLUMN pick_parts TEXT;         -- JSON: every signal behind pick_score
-- 0 = pool person not picked yet: hidden from tracker views, digest and xlsx export.
ALTER TABLE people ADD COLUMN in_tracker INTEGER NOT NULL DEFAULT 1;
ALTER TABLE organizations ADD COLUMN in_tracker INTEGER NOT NULL DEFAULT 1;
CREATE INDEX ix_people_pool ON people (pool, is_recruiter);

-- One row per slot of each day's list (5 people + 1 recruiter). A skipped pick keeps its row
-- (not_now / never) and its replacement is a new row with the same date and slot.
CREATE TABLE daily_picks (
  id INTEGER PRIMARY KEY,
  date TEXT NOT NULL,                 -- YYYY-MM-DD the list is for
  slot INTEGER NOT NULL,              -- 1-5 people, 6 recruiter
  kind TEXT NOT NULL CHECK (kind IN ('person', 'recruiter', 'find_recruiter', 'empty')),
  person_id INTEGER REFERENCES people(id),
  org_id INTEGER REFERENCES organizations(id),
  status TEXT NOT NULL DEFAULT 'open'
      CHECK (status IN ('open', 'sent', 'not_now', 'never', 'expired')),
  draft_path TEXT,
  reason TEXT,                        -- one line: why this person (shown on /today only)
  links_json TEXT NOT NULL DEFAULT '[]',   -- search links (LinkedIn profile search, recruiter search)
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX ix_picks_date ON daily_picks (date, slot);
