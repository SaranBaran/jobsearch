-- The search snippet for each found person (e.g. "senior at Brown University"), so the why-line and the
-- evidence can name a Brown link. Text from the search API's answer, not from opening LinkedIn.
ALTER TABLE search_hits ADD COLUMN snippet TEXT NOT NULL DEFAULT '';
