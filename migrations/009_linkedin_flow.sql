-- C2: LinkedIn connect-first. A request (no note) is sent first; the drafted message waits until they accept.
ALTER TABLE people ADD COLUMN li_request_at TEXT;     -- day you sent the connection request
ALTER TABLE people ADD COLUMN li_accepted_at TEXT;    -- day they accepted (Gmail notice or manual button)
ALTER TABLE people ADD COLUMN li_message_path TEXT;   -- the drafted LinkedIn message, kept for after acceptance
