-- Scout widening: how a job relates to the candidate's tracks (target / generic), and the mail-alert read position.
ALTER TABLE opportunities ADD COLUMN kind TEXT;
CREATE TABLE mail_state (account TEXT PRIMARY KEY, last_uid INTEGER, uidvalidity INTEGER, updated_at TEXT);
