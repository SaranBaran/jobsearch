-- What interests her about a place ("I am interested in X, especially ..."), and the page it comes from ('' = she typed it).
ALTER TABLE organizations ADD COLUMN interest TEXT;
ALTER TABLE organizations ADD COLUMN interest_source TEXT;
-- "Skip" on a connection: off Today and holding nobody up, still on People.
ALTER TABLE people ADD COLUMN skipped_at TEXT;
