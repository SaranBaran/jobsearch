"""LinkedIn connect-first flow (C2). LinkedIn is never fetched or automated.

Request (no note) -> they accept -> you send the stored message yourself. Acceptance is spotted in your own
Gmail, read-only (EXAMINE, header peek), from LinkedIn's notice mails. Nothing is ever sent from here.
"""
from __future__ import annotations

import email
import email.policy
import re
from datetime import date, timedelta
from email.utils import parseaddr

from .. import tracker
from . import mail_alerts
from .people import same_person

NO_ANSWER_DAYS = 21
SENDER = "invitations@linkedin.com"


def _day(d) -> str:
    return d.isoformat() if isinstance(d, date) else str(d)


def mark_requested(conn, person_id: int, today: date) -> None:
    conn.execute("UPDATE people SET li_request_at = ?, li_accepted_at = NULL WHERE id = ?", (_day(today), person_id))
    conn.commit()


def mark_accepted(conn, person_id: int, today: date) -> None:
    conn.execute("UPDATE people SET li_accepted_at = ? WHERE id = ? AND li_accepted_at IS NULL",
                 (_day(today), person_id))
    conn.commit()


def mark_messaged(conn, person_id: int, today: date) -> bool:
    """Log the LinkedIn message as sent, once. False when a `sent` event already exists since acceptance."""
    p = conn.execute("SELECT li_accepted_at FROM people WHERE id = ?", (person_id,)).fetchone()
    since = (p["li_accepted_at"] if p else None) or "0000-00-00"
    if conn.execute("SELECT 1 FROM events WHERE person_id = ? AND type = 'sent' AND at >= ?",
                    (person_id, since)).fetchone():
        return False
    tracker.record_event(conn, "sent", person_id=person_id, at=today,
                         notes="LinkedIn message after accepted request")
    conn.execute("UPDATE daily_picks SET status = 'sent' WHERE person_id = ? AND status = 'open'", (person_id,))
    conn.commit()
    return True


_LIVE = "coalesce(pool, '') != 'dismissed'"    # "Never" people are out of every LinkedIn list


def _cutoff(today: date) -> str:
    return (today - timedelta(days=NO_ANSWER_DAYS)).isoformat()


def pending(conn, today: date) -> list:
    """Requested, not accepted, under 21 days old."""
    return conn.execute("SELECT * FROM people WHERE li_request_at IS NOT NULL AND li_accepted_at IS NULL "
                        f"AND {_LIVE} AND li_request_at > ? ORDER BY li_request_at, id", (_cutoff(today),)).fetchall()


def no_answer(conn, today: date) -> list:
    """Requested 21 or more days ago and never accepted."""
    return conn.execute("SELECT * FROM people WHERE li_request_at IS NOT NULL AND li_accepted_at IS NULL "
                        f"AND {_LIVE} AND li_request_at <= ? ORDER BY li_request_at, id", (_cutoff(today),)).fetchall()


def connected_back(conn) -> list:
    """Accepted, message not sent yet."""
    return conn.execute(
        f"SELECT * FROM people WHERE li_accepted_at IS NOT NULL AND {_LIVE} AND NOT EXISTS ("
        "SELECT 1 FROM events e WHERE e.person_id = people.id AND e.type = 'sent' AND e.at >= people.li_accepted_at) "
        "ORDER BY li_accepted_at, id").fetchall()


def parse_accept(from_header: str, subject: str) -> str | None:
    """Full name from "Name[, credentials] via LinkedIn" <invitations@linkedin.com>, only for an acceptance notice."""
    display, addr = parseaddr(from_header or "")
    if addr.lower() != SENDER or "accepted your invitation" not in (subject or "").lower():
        return None
    name = re.sub(r"\s+via LinkedIn\s*$", "", display.strip(), flags=re.I)
    name = name.split(",")[0].strip()
    return name or None


def check_acceptances(conn, today: date, *, fetch_headers=None) -> list[int]:
    """Mark pending people as accepted when exactly one acceptance notice matches their name."""
    waiting = pending(conn, today)
    if not waiting:
        return []
    fetch = fetch_headers or default_fetch_headers
    since = min(date.fromisoformat(p["li_request_at"]) for p in waiting)
    names = [n for n in (parse_accept(f, s) for f, s in fetch(since)) if n]
    done = []
    for name in dict.fromkeys(names):
        hits = [p for p in waiting if same_person(name, p["name"])]
        if len(hits) == 1:                       # none or ambiguous: leave it to the manual button
            mark_accepted(conn, hits[0]["id"], today)
            done.append(hits[0]["id"])
    return done


def default_fetch_headers(since: date, *, imap_factory=None, password_fn=None, account=None):
    """(From, Subject) of LinkedIn invitation notices since a day. Read-only: EXAMINE and BODY.PEEK."""
    if account is None:
        from .mailer import _default_sender
        account = _default_sender()
    if not account:
        return []
    imap = (imap_factory or mail_alerts.connect_gmail)()
    out = []
    try:
        mail_alerts._login(imap, account, password_fn or mail_alerts.get_password)
        imap.select("INBOX", readonly=True)
        typ, data = imap.uid("SEARCH", None, "FROM", f'"{SENDER}"', "SINCE", mail_alerts._imap_date(since))
        uids = data[0].split() if typ == "OK" and data and data[0] else []
        for uid in uids:
            typ, parts = imap.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
            if typ != "OK":
                continue
            raw = b"".join(x[1] for x in parts if isinstance(x, tuple))
            msg = email.message_from_bytes(raw, policy=email.policy.default)
            out.append((str(msg.get("From", "")), str(msg.get("Subject", ""))))
    finally:
        try:
            imap.logout()
        except Exception:
            pass
    return out
