-- 1 = she put this job on Today herself (job page): it takes none of the day's picks and doesn't count as "started".
ALTER TABLE rundown_items ADD COLUMN added INTEGER NOT NULL DEFAULT 0;
