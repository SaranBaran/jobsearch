-- Today page: one readable "why it fits" line per rundown row, stored when the row is picked
-- (LLM reason, else the first scoring note, else a readable track label). NULL on rows from before.
ALTER TABLE rundown_items ADD COLUMN why_fit TEXT;
