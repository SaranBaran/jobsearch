-- Gmail label "Network" on emails the app sends. NULL = sent before the label existed (never labeled),
-- 'todo' = still to label, 'done' = labeled.
ALTER TABLE sends ADD COLUMN label TEXT CHECK (label IN ('todo', 'done'));
