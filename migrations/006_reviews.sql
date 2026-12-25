-- Stage 6 (Reviewer): one row per review round of a file. A pass counts only while the file's
-- content still has the same hash, so any edit drops it.
CREATE TABLE reviews (
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL,
  file_hash TEXT NOT NULL,
  packet TEXT,                       -- job name when reviewed with its CV/letter partner
  round INTEGER NOT NULL,
  verdict TEXT NOT NULL CHECK (verdict IN ('pass', 'pass_with_ok', 'fail', 'needs_you')),
  report_json TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX ix_reviews_path ON reviews (path, id);

-- Your OKs: "this flagged item is true" (with where it's from). Tied to the file hash too.
CREATE TABLE review_oks (
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL,
  file_hash TEXT NOT NULL,
  item TEXT NOT NULL,
  note TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
