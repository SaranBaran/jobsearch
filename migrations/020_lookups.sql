-- Look up: the people found at a company or lab the owner searched for, kept so looking again costs no search.
CREATE TABLE lookups (
  org_id INTEGER PRIMARY KEY REFERENCES organizations(id),
  people_json TEXT NOT NULL DEFAULT '[]',   -- [{kind, name, headline, url, snippet}]; nobody is in `people` until chosen
  looked_at TEXT NOT NULL
);
