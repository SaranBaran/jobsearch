-- Stage 4 (outreach): how to address each person. Both optional; the drafter has defaults.
-- salutation: what follows "Dear", e.g. "Professor Lopez" or "Dr. Chen". Typed by you, never guessed
--   from a name (no Mr./Ms. inference).
-- tone: formal (professors, labs) or warm (practitioners, alumni). Empty = default from their role.
ALTER TABLE people ADD COLUMN salutation TEXT;
ALTER TABLE people ADD COLUMN tone TEXT CHECK (tone IN ('formal', 'warm'));
