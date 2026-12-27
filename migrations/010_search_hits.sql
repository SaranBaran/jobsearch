-- People found by the Tavily search button (rule 2 exception, 2026-12-28): shown on Scout, added only on
-- "Use this person". url is a linkedin.com/in link the app stores and never opens.
CREATE TABLE search_hits (
  id INTEGER PRIMARY KEY,
  opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
  kind TEXT NOT NULL CHECK (kind IN ('lead', 'team', 'alum')),
  name TEXT NOT NULL,
  headline TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL,
  found_at TEXT NOT NULL,
  UNIQUE (opportunity_id, url)
);
