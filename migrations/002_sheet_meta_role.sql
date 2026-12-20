-- Remember each tab's role and the rows above its header (e.g. a template's instruction text),
-- so export can rebuild the sheet the way it came in.
ALTER TABLE sheet_meta ADD COLUMN role TEXT;           -- people | warm | orgs
ALTER TABLE sheet_meta ADD COLUMN preamble_json TEXT NOT NULL DEFAULT '[]';
