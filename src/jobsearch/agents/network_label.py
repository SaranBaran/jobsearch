"""Adds the Gmail label "Network" to emails the app sent. The only code in the app that changes the mailbox.

- Only messages in the `sends` table marked 'todo' (sent by the app after an "Approve & send" click), found by their
  Message-ID and her own From address. Any other mail is never touched.
- The only two changes it can make: create the label, and add it. Nothing is deleted, moved, archived or marked read.
- The email has already been sent by then: a failure here only means "try the label again later".
"""
from __future__ import annotations

import re
import sqlite3
import time

from . import mail_alerts, mailer, spotter

LABEL = "Network"
_SAFE_ID = re.compile(r"^<[\w.+=$/-]+@[\w.-]+>$")        # nothing that could change the IMAP command


def _label_one(imap, account: str, message_id: str) -> bool:
    if not _SAFE_ID.match(message_id or ""):
        return False
    typ, data = imap.uid("search", "HEADER", "Message-ID", f'"{message_id}"', "FROM", f'"{account}"')
    uids = (data[0] or b"").split() if typ == "OK" and data else []
    return bool(uids) and all(imap.uid("store", u.decode(), "+X-GM-LABELS", f"({LABEL})")[0] == "OK" for u in uids)


def run(conn: sqlite3.Connection, *, account: str | None = None, imap_factory=None, password_fn=None,
        tries: int = 3, wait: float = 5) -> str | None:
    """Label every waiting email. A new email can take a few seconds to show up in Gmail, so it looks `tries` times.
    Returns an error line for the Status page or None; no addresses or server text in it."""
    todo = conn.execute("SELECT id, message_id FROM sends WHERE label = 'todo'").fetchall()
    if not todo:
        return None                                      # no login at all
    account = mailer._default_sender() if account is None else account
    try:
        imap = (imap_factory or mail_alerts.connect_gmail)()
        try:
            mail_alerts._login(imap, account, password_fn or mail_alerts.get_password)
            imap.create(LABEL)                           # answers NO when it already exists: fine
            box = spotter._all_mail(imap)
            for n in range(tries):
                if n:
                    time.sleep(wait)
                imap.select(box)                         # not read-only: adding a label is a change
                for r in list(todo):
                    if _label_one(imap, account, r["message_id"]):
                        conn.execute("UPDATE sends SET label = 'done' WHERE id = ?", (r["id"],))
                        conn.commit()
                        todo.remove(r)
                if not todo:
                    return None
        finally:
            try:
                imap.logout()
            except Exception:                            # logout is best effort
                pass
    except mail_alerts.MailError as e:
        return f'"{LABEL}" label not added: {e}'
    except Exception as e:                               # noqa: BLE001 - the email is sent; only the label waits
        return f'"{LABEL}" label not added: {e.__class__.__name__}'
    return f'"{LABEL}" label not added to {len(todo)} email{"" if len(todo) == 1 else "s"} yet'
