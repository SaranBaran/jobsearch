-- Companies the owner flagged on the Jobs page. site + slug = their job board (greenhouse, lever, ashby, personio);
-- both NULL when no board was found: the company is only flagged.
CREATE TABLE boards (
  id INTEGER PRIMARY KEY,
  org_id INTEGER NOT NULL UNIQUE REFERENCES organizations(id),
  site TEXT CHECK (site IN ('greenhouse', 'lever', 'ashby', 'personio')),
  slug TEXT,
  open_jobs INTEGER,
  checked_at TEXT,
  error TEXT,
  added_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE (site, slug)
);
