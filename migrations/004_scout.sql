-- Stage 5 (Scout): where a posting came from, which list it belongs to, its screen and scores.
-- lists: 'summer', 'long' or 'summer,long' (a summer internship that can turn full-time).
ALTER TABLE opportunities ADD COLUMN lists TEXT NOT NULL DEFAULT 'summer';
-- 1 = you set the list by hand (scout set); the Scout never recomputes it then.
ALTER TABLE opportunities ADD COLUMN lists_manual INTEGER NOT NULL DEFAULT 0;
-- 1 = conversion signals ("return offer", "path to full-time"); shown as ->FT.
ALTER TABLE opportunities ADD COLUMN converts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE opportunities ADD COLUMN paid TEXT NOT NULL DEFAULT 'unknown'
    CHECK (paid IN ('yes', 'no', 'unknown'));
ALTER TABLE opportunities ADD COLUMN source TEXT;          -- paste | ats | list | watch (NULL = xlsx/manual)
ALTER TABLE opportunities ADD COLUMN source_url TEXT;      -- normalized URL used for duplicate checks
ALTER TABLE opportunities ADD COLUMN ats TEXT;             -- greenhouse | lever | ashby | workday
ALTER TABLE opportunities ADD COLUMN external_id TEXT;     -- the ATS's job id
ALTER TABLE opportunities ADD COLUMN posting_text TEXT;    -- plain text of the posting
ALTER TABLE opportunities ADD COLUMN term TEXT;            -- matched term phrase, '' if none found
ALTER TABLE opportunities ADD COLUMN screen TEXT;          -- ok | check | skip (worst across its lists)
ALTER TABLE opportunities ADD COLUMN screen_why TEXT;      -- the sentence that caused the screen result
ALTER TABLE opportunities ADD COLUMN rule_score REAL;      -- 0-10, recomputed by every `scout rank`
ALTER TABLE opportunities ADD COLUMN score_parts TEXT;     -- JSON per list: every signal behind the score
ALTER TABLE opportunities ADD COLUMN dupe_of INTEGER REFERENCES opportunities(id);  -- possible duplicate
ALTER TABLE opportunities ADD COLUMN dedupe_key TEXT;      -- normalized org|title|location
ALTER TABLE opportunities ADD COLUMN fetch_failed_at TEXT; -- last failed posting-text fetch (lists retry after a week)
CREATE INDEX ix_opp_dedupe ON opportunities (dedupe_key);
CREATE UNIQUE INDEX ux_opp_ats ON opportunities (ats, external_id)
    WHERE ats IS NOT NULL AND external_id IS NOT NULL;
CREATE INDEX ix_opp_url ON opportunities (source_url);

-- Watched program pages: last snapshot, so the next run can show what changed.
CREATE TABLE watch_pages (
  id INTEGER PRIMARY KEY,
  url TEXT NOT NULL UNIQUE,
  name TEXT,
  last_hash TEXT,
  last_text TEXT,
  checked_at TEXT
);

-- Optional LLM scores, one per (posting, list). Cached until the posting text changes.
CREATE TABLE llm_scores (
  opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
  list TEXT NOT NULL,
  score REAL,
  track TEXT,
  why TEXT,
  model TEXT,
  text_hash TEXT,
  prompt_hash TEXT,            -- model + prompt + priorities; a change means re-score
  at TEXT,
  PRIMARY KEY (opportunity_id, list)
);

-- Public USCIS H-1B Employer Data Hub counts, per normalized employer name and fiscal year.
CREATE TABLE h1b_sponsors (
  name_norm TEXT NOT NULL,
  fiscal_year TEXT NOT NULL,
  approvals INTEGER NOT NULL,
  source TEXT NOT NULL DEFAULT 'USCIS',   -- file or URL it came from (several files per year add up)
  PRIMARY KEY (name_norm, fiscal_year, source)
);
