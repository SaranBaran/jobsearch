-- 1 = the owner wants this company's jobs on top (e.g. a referral there).
ALTER TABLE boards ADD COLUMN first INTEGER NOT NULL DEFAULT 0;
