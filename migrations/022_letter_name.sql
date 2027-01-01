-- The company's name as the owner wants it in cover letters, when the saved one is wrong ("Examplejobs" from a board's address).
-- NULL = use organizations.name. The saved name stays as it is: finding jobs and people again depends on it.
ALTER TABLE organizations ADD COLUMN letter_name TEXT;
