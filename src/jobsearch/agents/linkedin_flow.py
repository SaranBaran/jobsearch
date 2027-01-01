"""LinkedIn connect-first flow (C2). LinkedIn is never fetched or automated.

Request (no note) -> they accept -> you send the stored message yourself. Acceptance is spotted in your own
Gmail, read-only (EXAMINE, peek), from LinkedIn's notice mails. Nothing is ever sent from here.
"""
from __future__ import annotations

import email
import email.policy
import html
import re
from datetime import date, timedelta
from email.utils import parseaddr

from .. import tracker
from . import mail_alerts
from .people import name_variants, same_person

NO_ANSWER_DAYS = 21
NEW_DAYS = 7              # how long a connection without a noted request stays on Today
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
    """Accepted, message not sent yet. (A connection without a request noted has no message written.)"""
    return conn.execute(
        f"SELECT * FROM people WHERE li_accepted_at IS NOT NULL AND li_request_at IS NOT NULL AND {_LIVE} AND skipped_at IS NULL AND NOT EXISTS ("
        "SELECT 1 FROM events e WHERE e.person_id = people.id AND e.type = 'sent' AND e.at >= people.li_accepted_at) "
        "ORDER BY li_accepted_at, id").fetchall()


def new_connections(conn, today: date) -> list:
    """Connected in the last week without a request noted here, and not messaged yet. Someone whose drafted message
    already waits on Today is left to that one."""
    return conn.execute(
        f"SELECT * FROM people WHERE li_accepted_at > ? AND li_request_at IS NULL AND {_LIVE} AND skipped_at IS NULL AND in_tracker = 1 "
        "AND status IN ('new', 'drafted') AND NOT EXISTS ("
        "SELECT 1 FROM events e WHERE e.person_id = people.id AND e.type = 'sent' AND e.at >= people.li_accepted_at) "
        "AND NOT EXISTS (SELECT 1 FROM daily_picks d WHERE d.person_id = people.id AND d.status = 'open') "
        "ORDER BY li_accepted_at DESC, id", ((today - timedelta(days=NEW_DAYS)).isoformat(),)).fetchall()


def parse_accept(from_header: str, subject: str) -> str | None:
    """Full name from "Name[, credentials] via LinkedIn" <invitations@linkedin.com>, only for an acceptance notice."""
    display, addr = parseaddr(from_header or "")
    if addr.lower() != SENDER or "accepted your invitation" not in (subject or "").lower():
        return None
    name = re.sub(r"\s+via LinkedIn\s*$", "", display.strip(), flags=re.I)
    name = name.split(",")[0].strip()
    return name or None


def _name(text: str) -> str:
    """Without credentials: "Al Example, MBA"."""
    return text.split(",")[0].strip()


def parse_people(from_header: str, subject: str, html_text: str, plain: str) -> list[tuple[str, str]]:
    """[(name, headline)] in one of LinkedIn's emails about new connections: "Al accepted your invitation", or "See
    Al's and other people's connections" with several. The people it suggests below are left out."""
    if parseaddr(from_header or "")[1].lower() != SENDER:
        return []
    one = parse_accept(from_header, subject)
    if one:
        body = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", html_text or "")
        nodes = [" ".join(html.unescape(x).split()) for x in re.split(r"<[^>]+>", body)]
        nodes = [x for x in nodes if x]
        at = next((i for i, x in enumerate(nodes) if x.endswith("accepted your invitation")), None)
        head = nodes[at + 2] if at is not None and at + 2 < len(nodes) and _name(nodes[at + 1]) == one else ""
        return [(one, "" if head in ("Message", "--") else head)]
    if not re.search(r"other people.s connections", subject or "", re.I):
        return []
    out, block = [], []
    for line in re.split(r"\n-{5,}", plain or "")[0].splitlines():
        line = " ".join(line.split())
        if line.startswith("View profile"):
            if block:
                head = " ".join(block[1:])
                out.append((_name(block[0]), "" if head == "--" else head))
            block = []
        elif line and not line.startswith(("Message:", "You have ")):
            block.append(line)
    return out


_SCHOOL = re.compile(r"\b(university|college|school|brown)\b", re.I)


def company_of(headline: str, orgs: set[str]) -> str | None:
    """The company a headline names, a school only when there is nothing else, None when it is not clear.
    orgs: names of known organizations in small letters."""
    found = []
    segments = [s.strip() for s in re.split(r"\s*[|•·—–]\s*", headline or "") if s.strip()]
    for s in segments:
        if re.match(r"(prev|ex|former|formerly|past)\b", s, re.I):
            continue
        parts = [p.strip() for p in re.split(r",\s+|\s+/\s+", s)]
        if m := re.search(r"(?:\bat\s|@\s?|\bpresso\s)\s*(.+)", s):
            found.append(re.split(r",|\(|\s-\s|\s&\s(?=.*\b(?:at|of)\b)", m[1])[0].strip(" ."))
        elif known := [p for p in parts if p.lower() in orgs]:
            found.append(known[0])
        elif m := re.match(r"(?:President|CEO|CTO|COO|Founder|Co-founder|Director|Partner),\s+(.+)", s):
            found.append(m[1])
        elif len(segments) == 1 and (m := re.match(r".*\b(?:engineer|developer|researcher|scientist|designer|analyst|manager|recruiter)\s-\s(.+)", s, re.I)):
            found.append(m[1])
        else:
            found += [p for p in parts if re.search(r"\bUniversity\b", p)][:1]
    found = [f for f in found if re.match(r"[A-Z0-9]", f)]
    best = next((f for f in found if not _SCHOOL.search(f)), found[0] if found else None)
    return "Brown University" if best == "Brown" else best


def _same(a: str, b: str) -> bool:
    """same_person, and short first names: Ben / Benjamin."""
    if same_person(a, b):
        return True
    return any(x[-1] == y[-1] and min(len(x[0]), len(y[0])) >= 3 and (x[0].startswith(y[0]) or y[0].startswith(x[0]))
               for x in name_variants(a) for y in name_variants(b))


def check_acceptances(conn, today: date, *, fetch=None) -> list[int]:
    """Note everyone LinkedIn's emails name as a new connection; returns their ids. One person with a noted request, or
    with a drafted LinkedIn message (she may not have noted the request), gets their message in step 2. Someone else in the tracker is
    only marked. A new name joins the tracker, with the company from the headline. Two people it could be: neither."""
    rows, done = (fetch or fetch_people)(conn, today)
    orgs = {r[0].lower() for r in conn.execute("SELECT name FROM organizations")}
    out = []
    for day, name, headline in rows:
        pid = _connect(conn, day, name, headline, company_of(headline, orgs))
        if pid:
            out.append(pid)
    done()
    return out


def _known(conn, name: str) -> list:
    return [p for p in conn.execute("SELECT * FROM people").fetchall() if name and _same(name, p["name"])]


def _connect(conn, day, name: str, headline: str, company: str | None) -> int | None:
    """Note one new connection; None when they are connected already, marked Never, or could be two people."""
    known = _known(conn, name)
    if not name or any(p["li_accepted_at"] for p in known):
        return None
    live = [p for p in known if p["pool"] != "dismissed"]
    waiting = [p for p in live if p["li_request_at"] or (p["in_tracker"] and p["status"] == "drafted" and not p["email"])]
    hits = waiting or [p for p in live if p["in_tracker"]]
    if len(hits) == 1:
        pid = hits[0]["id"]
        if waiting and not hits[0]["li_request_at"]:
            mark_requested(conn, pid, day)
    elif hits or (known and not live):
        return None
    else:
        if company and company.lower() == name.lower():        # a company's own page
            return None
        org = tracker.get_or_create_org(conn, company, in_tracker=1) if company else None
        pid = tracker.upsert_person(conn, name, org, role=headline or None, relationship="LinkedIn", in_tracker=1)
    mark_accepted(conn, pid, day)
    return pid


def skip(conn, person_id: int, today: date) -> None:
    """"Skip" on a connection: off Today, and their place is free for someone else. They stay on People."""
    conn.execute("UPDATE people SET skipped_at = ? WHERE id = ?", (today.isoformat(), person_id))
    conn.commit()


def unskip(conn, person_id: int, today: date) -> None:
    """Back on Today, for another week when no request was noted (new_connections)."""
    conn.execute("UPDATE people SET skipped_at = NULL, li_accepted_at = CASE WHEN li_accepted_at IS NOT NULL "
                 "AND li_request_at IS NULL THEN ? ELSE li_accepted_at END WHERE id = ?", (today.isoformat(), person_id))
    conn.commit()


def set_company(conn, person_id: int, company: str, interest: str, source: str = "") -> None:
    """The company (only when none is known) and what interests her there; the unsent message is then written again."""
    p = conn.execute("SELECT org_id FROM people WHERE id = ?", (person_id,)).fetchone()
    org_id = p["org_id"] or (tracker.get_or_create_org(conn, company, in_tracker=1) if company.strip() else None)
    if org_id:
        conn.execute("UPDATE organizations SET interest = ?, interest_source = ? WHERE id = ?",
                     (interest.strip().rstrip(".") or None, source, org_id))
    conn.execute("UPDATE people SET org_id = ?, li_message_path = NULL WHERE id = ? AND status IN ('new', 'drafted')",
                 (org_id, person_id))
    conn.commit()


def add_pasted(conn, text: str, today: date) -> str:
    """People she says connected: one per line, "Name" or "Name, Company". Someone connected already only gets the
    company that was missing (their unsent message is then written again). Returns what happened, for the page."""
    added, filled, already, unclear = 0, [], [], []
    for line in text.splitlines():
        name, _, company = (x.strip() for x in line.partition(","))
        if not name:
            continue
        old = [p for p in _known(conn, name) if p["li_accepted_at"]]
        if len(old) == 1 and company and not old[0]["org_id"]:
            conn.execute("UPDATE people SET org_id = ?, li_message_path = CASE WHEN status IN ('new', 'drafted') "
                         "THEN NULL ELSE li_message_path END WHERE id = ?",
                         (tracker.get_or_create_org(conn, company, in_tracker=1), old[0]["id"]))
            conn.commit()
            filled.append(name)
        elif old:
            already.append(name)
        elif _connect(conn, today, name, "", company or None):
            added += 1
        else:
            unclear.append(name)
    said = [f"Added {added}"] if added else []
    said += [f"company added: {', '.join(filled)}"] if filled else []
    said += [f"already connected: {', '.join(already)}"] if already else []
    said += [f"not added: {', '.join(unclear)} (two people with that name, or you chose Never)"] if unclear else []
    return "; ".join(said) or "Type at least one name"


def fetch_people(conn, today: date, *, imap_factory=None, password_fn=None, account=None):
    """([(day, name, headline)] from LinkedIn's emails not read before, what to call when they are stored). The first
    time: the last 60 days. Read-only: EXAMINE and BODY.PEEK."""
    if account is None:
        from .mailer import _default_sender
        account = _default_sender()
    if not account:
        return [], lambda: None
    imap, key = (imap_factory or mail_alerts.connect_gmail)(), f"{account}#linkedin"
    try:
        mail_alerts._login(imap, account, password_fn or mail_alerts.get_password)
        validity = mail_alerts._uidvalidity(imap)
        imap.select("INBOX", readonly=True)
        st = tracker.get_mail_state(conn, key)
        after = st["last_uid"] if st and st["uidvalidity"] == validity else None
        crit = ("UID", f"{after + 1}:*") if after is not None else ("SINCE", mail_alerts._imap_date(today - timedelta(days=60)))
        typ, data = imap.uid("SEARCH", None, "FROM", f'"{SENDER}"', *crit)
        uids = sorted(int(u) for u in data[0].split()) if typ == "OK" and data and data[0] else []
        uids = [u for u in uids if after is None or u > after]        # "n:*" always returns the newest one
        out = []
        for uid in uids:
            typ, parts = imap.uid("FETCH", str(uid), "(BODY.PEEK[])")
            if typ != "OK":
                raise mail_alerts.MailError("Gmail stopped answering")        # read again next time
            msg = email.message_from_bytes(b"".join(x[1] for x in parts if isinstance(x, tuple)), policy=email.policy.default)
            body = {k: p.get_content() if (p := msg.get_body((k,))) else "" for k in ("html", "plain")}
            day = msg["Date"].datetime.date().isoformat() if msg["Date"] and msg["Date"].datetime else today.isoformat()
            out += [(day, *who) for who in parse_people(str(msg.get("From", "")), str(msg.get("Subject", "")), body["html"], body["plain"])]
    finally:
        try:
            imap.logout()
        except Exception:                          # logout is best effort
            pass
    return out, lambda: tracker.set_mail_state(conn, key, uids[-1], validity) if uids else None
