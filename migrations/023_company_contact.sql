-- How to ask a company about an application: its phone, where that number comes from, and a general email.
ALTER TABLE organizations ADD COLUMN phone TEXT;
ALTER TABLE organizations ADD COLUMN phone_note TEXT;
ALTER TABLE organizations ADD COLUMN contact_email TEXT;
