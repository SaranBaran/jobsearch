"""Replies for Today step 1 (UI part 1): people who wrote back after she emailed them.

scan() looks in Gmail (read-only IMAP: EXAMINE + SEARCH) for mail from everyone she emailed, since her last
email to them, and keeps one reply_hits row per reply found. A row stays on Today until she clicks
"✓ I answered" (logs a 'replied' event via tracker.record_event) or "Not a reply". add_manual() is the
"They replied" button for replies that came another way (e.g. LinkedIn). Nothing here sends or changes mail.
"""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from .. import tracker
from . import mail_alerts, mailer, outreach


class NoAccount(Exception):
    """No Gmail address in the profile, so there is no inbox to look in."""


def _open(conn: sqlite3.Connection, person_id: int):
    return conn.execute("SELECT id FROM reply_hits WHERE person_id = ? AND answered_at IS NULL "
                        "AND dismissed_at IS NULL", (person_id,)).fetchone()


def wanted(conn: sqlite3.Connection) -> dict[str, tuple[date, list[int]]]:
    """{address: (look since, [person ids])} for every person with a 'sent' event and a real email, minus
    people with an open hit. "Since" is the last sent day, or the day after their latest hit if that is
    later, so a reply already shown (and answered or dismissed) is not found again."""
    out: dict[str, tuple[date, list[int]]] = {}
    rows = conn.execute("""SELECT p.id, p.email, max(substr(e.at, 1, 10)) AS last_sent,
                                  (SELECT max(h.found_at) FROM reply_hits h WHERE h.person_id = p.id) AS last_hit
                           FROM people p JOIN events e ON e.person_id = p.id AND e.type = 'sent'
                           GROUP BY p.id ORDER BY p.id""").fetchall()
    for r in rows:
        if not outreach.valid_email(r["email"]) or _open(conn, r["id"]):
            continue
        try:
            since = date.fromisoformat(r["last_sent"])
            if r["last_hit"]:
                since = max(since, date.fromisoformat(r["last_hit"][:10]) + timedelta(days=1))
        except (TypeError, ValueError):
            continue                                   # an odd stored date: skip this person, never crash
        addr = r["email"].strip()
        old = out.get(addr)
        out[addr] = (min(since, old[0]) if old else since, (old[1] if old else []) + [r["id"]])
    return out


def _gmail_check(addrs: dict[str, date]) -> set[str]:
    """Default check: one read-only IMAP login running mailer.replies_since, then log out."""
    account = mailer._default_sender()
    if not account:
        raise NoAccount("no Gmail address in your profile")
    imap = mail_alerts.connect_gmail()
    try:
        mail_alerts._login(imap, account, mail_alerts.get_password)
        return mailer.replies_since(imap, addrs)
    finally:
        try:
            imap.logout()
        except Exception:                              # logout is best effort
            pass


def scan(conn: sqlite3.Connection, day: date, check=None) -> str | None:
    """Look for new replies and add a reply_hits row (source 'gmail') per person found.
    check(wanted: {address: date}) -> set of addresses (default: Gmail). Returns an error line or None;
    never raises, and the line names only the error class (no addresses, no server text)."""
    want = wanted(conn)
    if not want:
        return None                                    # nobody emailed: no login at all
    try:
        hits = (check or _gmail_check)({a: since for a, (since, _) in want.items()})
    except Exception as e:                             # noqa: BLE001 - LoginFailed, NoPassword, OSError, imaplib.error
        short = str(e) if isinstance(e, (mail_alerts.NoPassword, NoAccount)) else e.__class__.__name__
        return f"Gmail check failed: {short}"
    for addr in sorted(hits or ()):
        for pid in want.get(addr, (None, []))[1]:
            if not _open(conn, pid):
                conn.execute("INSERT INTO reply_hits (person_id, from_addr, found_at, source) "
                             "VALUES (?, ?, ?, 'gmail')", (pid, addr, day.isoformat()))
    conn.commit()
    return None


def open_hits(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Hits not answered or dismissed yet, with the person's name and org, oldest first."""
    return conn.execute("""SELECT h.*, p.name, p.email, g.name AS org FROM reply_hits h
                           JOIN people p ON p.id = h.person_id LEFT JOIN organizations g ON g.id = p.org_id
                           WHERE h.answered_at IS NULL AND h.dismissed_at IS NULL
                           ORDER BY h.found_at, h.id""").fetchall()


def done_on(conn: sqlite3.Connection, day: date) -> list[sqlite3.Row]:
    """Hits answered or dismissed on `day` (the step's "Done today" fold)."""
    d = day.isoformat()
    return conn.execute("""SELECT h.*, p.name, g.name AS org FROM reply_hits h
                           JOIN people p ON p.id = h.person_id LEFT JOIN organizations g ON g.id = p.org_id
                           WHERE h.answered_at = ? OR h.dismissed_at = ? ORDER BY h.id""", (d, d)).fetchall()


def answered(conn: sqlite3.Connection, hit_id: int, day: date) -> None:
    """She answered: log 'replied' for the person (only if their status is below it), close the hit."""
    h = conn.execute("SELECT h.person_id, h.answered_at, p.status FROM reply_hits h "
                     "JOIN people p ON p.id = h.person_id WHERE h.id = ?", (hit_id,)).fetchone()
    if not h or h["answered_at"]:
        return
    if tracker.RANK.get(h["status"] or "new", 0) < tracker.RANK["replied"]:
        tracker.record_event(conn, "replied", person_id=h["person_id"], at=day, notes="reply seen on Today")
    conn.execute("UPDATE reply_hits SET answered_at = ? WHERE id = ?", (day.isoformat(), hit_id))
    conn.commit()


def close_after_send(conn: sqlite3.Connection, person_id: int, day: date) -> None:
    """She wrote to them again through the app ("Approve & send"): their open hit leaves step 1.
    No event here: the send already logged 'sent', and a 'replied' now would close the new follow-up."""
    conn.execute("UPDATE reply_hits SET answered_at = ? WHERE person_id = ? AND answered_at IS NULL "
                 "AND dismissed_at IS NULL", (day.isoformat(), person_id))
    conn.commit()


def dismiss(conn: sqlite3.Connection, hit_id: int, day: date) -> None:
    """Not a reply (e.g. an auto-reply): the hit leaves Today, nothing is logged."""
    conn.execute("UPDATE reply_hits SET dismissed_at = ? WHERE id = ? AND answered_at IS NULL "
                 "AND dismissed_at IS NULL", (day.isoformat(), hit_id))
    conn.commit()


def add_manual(conn: sqlite3.Connection, person_id: int, day: date) -> None:
    """The "They replied" button: an open hit for this person (one at most)."""
    p = conn.execute("SELECT email FROM people WHERE id = ?", (person_id,)).fetchone()
    if not p or _open(conn, person_id):
        return
    addr = p["email"].strip() if outreach.valid_email(p["email"]) else None
    conn.execute("INSERT INTO reply_hits (person_id, from_addr, found_at, source) VALUES (?, ?, ?, 'manual')",
                 (person_id, addr, day.isoformat()))
    conn.commit()
