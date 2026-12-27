-- Today page (UI part 1): the rundown list of job rows, one row per opportunity.
-- status walks shown -> making -> ready / failed, or shown -> skipped / applied.
-- why_source says whether the "why" text was typed by the owner or drafted by the LLM.
CREATE TABLE rundown_items (
  id INTEGER PRIMARY KEY,
  opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
  list TEXT NOT NULL CHECK (list IN ('summer', 'long')),
  kind TEXT,
  first_shown TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'shown'
    CHECK (status IN ('shown', 'making', 'ready', 'needs_you', 'failed', 'skipped', 'applied')),
  why TEXT,
  why_source TEXT CHECK (why_source IN ('typed', 'llm')),
  packet_name TEXT,
  error TEXT,
  started_at TEXT,
  decided_at TEXT,
  UNIQUE (opportunity_id)
);

-- Replies seen in Gmail (or added by hand) from people already in the tracker. Shown on Today until
-- answered or dismissed. source says where the hit came from; only 'gmail' and 'manual' are allowed.
CREATE TABLE reply_hits (
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES people(id),
  from_addr TEXT,
  found_at TEXT NOT NULL,
  source TEXT NOT NULL CHECK (source IN ('gmail', 'manual')),
  answered_at TEXT,
  dismissed_at TEXT
);
