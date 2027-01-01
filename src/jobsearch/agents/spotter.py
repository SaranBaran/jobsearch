"""Gmail spotter (UI part 3): finds emails that look like an interview, a rejection or a reply, and suggests them.

- Read-only, like mail_alerts: EXAMINE + BODY.PEEK. It cannot send, move, flag or delete mail.
- Everything runs on this computer with fixed rules: no email text goes to any model or website.
- Only matches are stored (sender, subject, one quote of up to 200 characters). Nothing changes until she clicks.
- Missing an interview is the costly mistake, so an unclear email about an interview is shown as "unsure".
"""
from __future__ import annotations

import email
import email.policy
import hashlib
import html
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from email.utils import parseaddr, parsedate_to_datetime
from zoneinfo import ZoneInfo

from .. import tracker
from . import mail_alerts, scout

FIRST_RUN_DAYS = 60
BATCH = 50
MAX_BYTES = 150_000             # enough for the text and a calendar invite; big attachments stay on the server

# Sites that send mail for many employers.
ATS = ("greenhouse.io", "greenhouse-mail.io", "lever.co", "ashbyhq.com", "myworkday.com", "workday.com", "myworkdayjobs.com",
       "smartrecruiters.com", "icims.com", "jobvite.com", "workable.com", "workablemail.com", "teamtailor.com",
       "teamtailor-mail.com", "personio.de", "personio.com", "join.com", "recruitee.com", "breezy.hr", "bamboohr.com",
       "successfactors.com", "taleo.net", "oraclecloud.com", "eightfold.ai", "hackerrank.com", "codesignal.com",
       "hirevue.com", "karat.com", "goodtime.io", "calendly.com", "modernloop.io", "applytojob.com", "rippling.com")
FREEMAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "yahoo.com", "icloud.com", "me.com", "gmx.de",
            "web.de", "proton.me", "protonmail.com"}
SKIP_DOMAINS = ("linkedin.com",)          # job alerts and notices: mail_alerts and linkedin_flow read those

_F = re.I
_INTERVIEW = re.compile(r"\binterview(?:s|ing)?\b|\bphone[- ]screen|\bscreening call\b|vorstellungsgespr|\bentretien\b", _F)
_TALK = re.compile(_INTERVIEW.pattern + r"|\b(?:call|chat|conversation|meeting|meet|zoom|speak|talk)\b|\bassessment\b"
                   r"|\bcoding (?:challenge|test)\b|\btake[- ]home\b|\bgespr(?:ä|ae)ch\b|kennenlern", _F)
_INVITE = re.compile(r"\b(?:re)?schedul\w*|\bbook(?:ing)?\b|\bset(?:ting)? up\b|\barrang\w+|\binvit\w+|\bavailab\w+"
                     r"|\bfree (?:for|on|to|at|this|next)\b|\b(?:pick|choose|select|find|suggest) an? (?:time|slot|date)\b"
                     r"|\bwould (?:like|love) to (?:speak|talk|meet|chat)\b|calendly\.com|goodtime\.io|cal\.com/|savvycal"
                     r"|einladen|einladung|termin\b|verf(?:ü|ue)gbar", _F)
_JOB = re.compile(_INTERVIEW.pattern + r"|\bappl(?:ication|ied|ying|icant)\w*|\brole\b|\bposition\b|\bcandida\w+|\brecruit\w*"
                  r"|\binternship\b|\bhiring\b|\bassessment\b|\bnext steps?\b|bewerbung|\bstelle\b|praktikum", _F)
_REJECT = re.compile(r"\bnot (?:be )?(?:mov(?:e|ing)|proceed(?:ing)?|progress(?:ing)?|continu(?:e|ing)|advanc(?:e|ing))\b"
                     r"|\b(?:move|moving|proceed|proceeding|go|going) (?:forward |ahead )?with (?:other|another)\b"
                     r"|\bother candidates\b|\bregret to\b|\bnot (?:been |be )?(?:selected|successful|shortlisted)\b"
                     r"|\bunsuccessful\b|\bno longer (?:under consideration|being considered)\b|\bposition (?:has been|is) (?:now )?filled\b"
                     r"|\bunable to offer you\b|\bnot able to offer you\b|\babsage\b|nicht ber(?:ü|ue)cksichtig|andere bewerber", _F)
# "If you are selected, we will schedule an interview": an automatic thank-you, not an invitation.
_IF = re.compile(r"[^.!?\n]*\b(?:if|should|once|when)\b[^.!?\n]{0,90}\b(?:selected|shortlisted|a match|good (?:fit|match)|suitable"
                 r"|successful|meet the requirements|matches)\b[^.!?\n]*", _F)
# "If you have not heard from us in 3 weeks, your application was not successful": said to everyone, not a rejection.
_IF_NOT = re.compile(r"(?:^|(?<=[.!?\n]))\s*(?:if|should)\b[^.!?\n]*(?:\bnot\b|n['\u2019]t\b)[^.!?\n]*", _F)
_CONTACT = re.compile(r"\b(?:reach out|(?:be|get) in touch|get back to you|contact you|let you know)\b", _F)
_LATER = re.compile(r"\b(?:get|reach|check|circle|come) (?:back|out|in)\b[^.!?\n]{0,40}\b(?:in|after|next|later|again|once)\b"
                    r"|\bfollow up (?:with me )?(?:in|after|next|later)\b|\bback in (?:the )?office\b", _F)

MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_MON = r"(?P<{0}>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DATES = [re.compile(r"(?<![\d.\-])(?P<y>20\d\d)-(?P<m>\d\d)-(?P<d>\d\d)(?!\d)"),
          re.compile(r"(?<![\d.])(?P<d>\d{1,2})\.\s?(?P<m>\d{1,2})\.(?P<y>20\d\d)(?![\d]|\.\d)"),
          re.compile(r"\b" + _MON.format("mon") + r"\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(?P<y>20\d\d))?", _F),
          re.compile(r"\b(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON.format("mon") + r"(?:,?\s+(?P<y>20\d\d))?\b", _F)]
_TIME = re.compile(r"^.{0,25}?\b(?P<h>\d{1,2})(?::(?P<min>\d\d)\s*(?P<ap>[ap]\.?m\b)?|\s*(?P<ap2>[ap]\.?m\b)|\s*(?P<uhr>uhr)\b)", _F | re.S)


def find_date(text: str, received: date) -> str | None:
    """The first date in the next six months ("YYYY-MM-DD" or with " HH:MM"), as written in the email."""
    found = sorted(((m.start(), m) for rx in _DATES for m in rx.finditer(text)), key=lambda x: x[0])
    for _, m in found:
        g = m.groupdict()
        month = int(g["m"]) if g.get("m") else MONTHS.index(g["mon"].lower()) + 1
        for year in ([int(g["y"])] if g["y"] else [received.year, received.year + 1]):
            try:
                d = date(year, month, int(g["d"]))
            except ValueError:
                continue
            if timedelta(0) <= d - received <= timedelta(days=183):
                t = _TIME.match(text[m.end():m.end() + 40])
                if not t:
                    return d.isoformat()
                h, ap = int(t["h"]), (t["ap"] or t["ap2"] or "").lower()
                h = h % 12 + 12 if ap.startswith("p") else h % 12 if ap else h
                return f"{d.isoformat()} {h:02d}:{int(t['min'] or 0):02d}" if h < 24 and int(t["min"] or 0) < 60 else d.isoformat()
    return None


def _invite(msg) -> tuple[str | None, bool] | None:
    """(start in this computer's time, cancelled?) from a calendar invite; None when there is none."""
    for part in msg.walk():
        if part.get_content_type() == "text/calendar" or (part.get_filename() or "").lower().endswith(".ics"):
            raw = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
            raw = re.sub(r"\r?\n[ \t]", "", raw)                  # long lines are folded
            event = raw.split("BEGIN:VEVENT", 1)[-1]
            m = re.search(r"^DTSTART([^:\r\n]*):(\d{8})(?:T(\d{4})\d{0,2}(Z)?)?", event, re.M)
            cancelled = "METHOD:CANCEL" in raw or "STATUS:CANCELLED" in raw
            if not m:
                return None, cancelled
            if not m[3]:
                return datetime.strptime(m[2], "%Y%m%d").date().isoformat(), cancelled
            start = datetime.strptime(m[2] + m[3], "%Y%m%d%H%M")
            zone = re.search(r'TZID="?([^";:]+)', m[1])
            try:
                tz = timezone.utc if m[4] else ZoneInfo(zone[1]) if zone else None
            except (KeyError, ValueError, OSError):
                tz = None                                         # an unknown zone name: the time as written
            if tz:
                start = start.replace(tzinfo=tz).astimezone()
            return start.strftime("%Y-%m-%d %H:%M"), cancelled
    return None


def _text(msg) -> str:
    """The email's own words: plain text, or HTML without tags; quoted earlier emails are cut off."""
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        t = part.get_content()
    except (LookupError, UnicodeError, ValueError):
        t = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    if part.get_content_type() == "text/html":
        t = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", t)
        t = html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?i)<(?:br|/p|/div|/tr|/li)\b[^>]*>", "\n", t)))
    t = re.split(r"(?m)^\s*(?:On .{5,120}wrote:|Am .{5,120}schrieb.*:|-{3,}\s*Original Message|_{10,})", t)[0]
    return "\n".join(" ".join(ln.split()) for ln in t.splitlines() if not ln.lstrip().startswith(">"))[:20000]


def _plain(name: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", re.sub(scout._LEGAL, " ", (name or "").lower())).split())


def known(conn: sqlite3.Connection) -> dict:
    """The companies she applied to (or has a CV ready for) or wrote to, and the people she wrote to."""
    orgs: dict[int, dict] = {}
    for r in conn.execute("""SELECT g.id, g.name, o.id AS opp, 1 AS applied FROM events e JOIN opportunities o ON o.id = e.opportunity_id
                             JOIN organizations g ON g.id = o.org_id WHERE e.type = 'applied'
                             UNION SELECT g.id, g.name, o.id, 0 FROM rundown_items i JOIN opportunities o ON o.id = i.opportunity_id
                             JOIN organizations g ON g.id = o.org_id WHERE i.status IN ('ready', 'needs_you')
                             UNION SELECT g.id, g.name, NULL, 0 FROM events e JOIN organizations g ON g.id = e.org_id
                             WHERE e.type = 'sent' ORDER BY applied DESC, opp DESC"""):
        orgs.setdefault(r["id"], {"name": _plain(r["name"]), "opp": r["opp"], "domains": set()})
    people = [dict(r) for r in conn.execute("""SELECT DISTINCT p.id, p.name, lower(p.email) AS email, p.org_id FROM people p
                                               JOIN events e ON e.person_id = p.id AND e.type = 'sent'""")]
    for p in people:
        dom = (p["email"] or "").rpartition("@")[2]
        if "@" in (p["email"] or "") and dom not in FREEMAIL and p["org_id"] in orgs:
            orgs[p["org_id"]]["domains"].add(dom)
    return {"orgs": orgs, "people": people}


def _under(domain: str, parents) -> bool:
    return any(domain == p or domain.endswith("." + p) for p in parents)


def _org_of(domain: str, head: str, body: str, ats: bool, kn: dict, own: set[str]) -> dict | None:
    """The known company this email is from: by its domain, or its name in the sender / subject (for a
    recruiting site also in the text). Her own school is left out: every campus email would match."""
    label = domain.rsplit(".", 1)[0].split(".")[-1] if "." in domain else domain
    where = f" {_plain(head)} " + (f"{_plain(body[:1500])} " if ats else "")
    for o in kn["orgs"].values():
        joined = o["name"].replace(" ", "")
        if len(joined) < 4 or any(a.rpartition("@")[2].split(".")[0] in o["name"].split() for a in own):
            continue
        if _under(domain, o["domains"]) or (not ats and label == joined) or f" {o['name']} " in where:
            return o
    return None


def _quote(text: str, *patterns) -> str:
    """The first sentence with one of these patterns, up to 200 characters."""
    parts = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n", text) if s.strip()]
    s = next((s for rx in patterns for s in parts if rx.search(s)), parts[0] if parts else "")
    return s if len(s) <= 200 else s[:197] + "..."


def _news(text: str) -> str:
    """The text without "if there is a fit, we will reach out with next steps": every confirmation says that."""
    return "".join(s for s in re.split(r"(?<=[.!?\n])", text) if not (
        re.search(r"\bif\b", s, _F) and re.search(r"(?:\bwill|['\u2019]ll)\b", s, _F) and _CONTACT.search(s)))


def sort_mail(msg, kn: dict, own: set[str]) -> dict | None:
    """A mail_hits row for an email worth showing, else None. `own` = her own addresses."""
    name, addr = parseaddr(str(msg.get("From", "")))
    addr = addr.lower()
    domain = addr.rpartition("@")[2]
    if addr in own or _under(domain, SKIP_DOMAINS):
        return None
    subject, body = " ".join(str(msg.get("Subject", "")).split()), _text(msg)
    try:
        received = parsedate_to_datetime(str(msg.get("Date"))).date()
    except (TypeError, ValueError):
        received = date.today()
    ics, bulk, ats = _invite(msg), bool(msg.get("List-Unsubscribe")), _under(domain, ATS)
    person = next((p for p in kn["people"] if p["email"] == addr), None) or next(
        (p for p in kn["people"] if name and p["name"].casefold() == name.casefold()), None)
    org = (kn["orgs"].get(person["org_id"]) if person else None) or _org_of(domain, f"{name} {subject}", body, ats, kn, own)
    everything = f"{subject}.\n{body}"
    text = _IF.sub(" ", everything)                      # without "if you are selected ..."
    interview, invite = _INTERVIEW.search(text), _INVITE.search(text) and _TALK.search(text)
    job = _JOB.search(text)
    rejected = _REJECT.search(_IF_NOT.sub(" ", everything))
    news = _news(text)                                   # an invitation counts wherever it stands; a mere mention only here

    kind = None
    if org or ats or person:
        if ics and not (bulk and not job):
            kind = "unsure" if ics[1] or not (org or ats) else "interview"
        elif rejected and _JOB.search(everything):
            kind = "unsure" if interview and invite and re.search(r"calendly|\byour availab|\breschedul", text, _F) else "rejection"
        elif invite and (job or person) and not (bulk and not ats and not interview):
            kind = "interview"
        elif _INTERVIEW.search(news) or (job and re.search(r"\bnext steps?\b|\bassessment\b", news, _F)):
            kind = None if bulk and not ats else "unsure"
        if kind == "interview" and person and not (org and org["opp"]):
            kind = "unsure"                              # a chat with someone, not tied to an application
    elif not bulk and interview and (invite or ics or _JOB.search(_INTERVIEW.sub(" ", text))):
        kind = "unsure"
    elif not bulk and rejected and re.search(r"\byour application\b|\bbewerbung\b", text, _F):
        kind = "unsure"
    if kind is None and person and not bulk:
        # A reply from the address she wrote to is already found by Today step 1 (agents/replies.py).
        kind = "followup" if _LATER.search(body) else "reply" if person["email"] != addr else None
    if kind is None:
        return None
    want = {"rejection": (_REJECT,), "followup": (_LATER,)}.get(kind, (_INVITE, _INTERVIEW))
    mid = " ".join(str(msg.get("Message-ID") or "").split())
    return {"message_id": mid or "none-" + hashlib.sha256(f"{addr}|{subject}|{msg.get('Date')}".encode()).hexdigest()[:20],
            "received_at": received.isoformat(), "from_name": name or addr, "from_addr": addr, "subject": subject[:200],
            "quote": _quote(body, *want), "kind": kind,
            "starts_at": (ics[0] if ics else find_date(everything, received)) if kind in ("interview", "unsure") else None,
            "opportunity_id": org["opp"] if org else None, "person_id": person["id"] if person else None}


# ---------- reading Gmail ----------

def _all_mail(imap) -> str:
    """The "All Mail" folder by its flag (its name depends on the account's language); INBOX if it is hidden."""
    typ, boxes = imap.list()
    for b in boxes or [] if typ == "OK" else []:
        m = re.match(rb'\((?P<flags>[^)]*)\) "[^"]*" (?P<name>.+)$', b) if isinstance(b, bytes) else None
        if m and rb"\All" in m["flags"].split():
            return m["name"].decode("ascii", "replace")
    return "INBOX"


def scan(conn: sqlite3.Connection, imap, account: str, own: set[str], day: date) -> dict:
    """Read everything new since the last scan (first time: 60 days) and store the matches. Saved batch by
    batch, so a scan that is cut off continues where it stopped. Returns {"read", "found"}."""
    box, key = _all_mail(imap), f"{account}#spotter"
    typ, data = imap.status(box, "(UIDVALIDITY)")
    m = re.search(rb"UIDVALIDITY (\d+)", b" ".join(x for x in data if isinstance(x, bytes)))
    validity = int(m[1]) if typ == "OK" and m else None
    imap.select(box, readonly=True)                       # EXAMINE, never SELECT
    st = tracker.get_mail_state(conn, key)
    after = st["last_uid"] if st and st["uidvalidity"] == validity and st["last_uid"] is not None else None
    crit = ["UID", f"{after + 1}:*"] if after is not None else \
        ["SINCE", mail_alerts._imap_date(day - timedelta(days=FIRST_RUN_DAYS))]
    typ, data = imap.uid("search", *crit)
    if typ != "OK":
        raise mail_alerts.MailError("Gmail did not answer the search")
    uids = sorted(int(x) for chunk in data for x in (chunk or b"").split())
    uids = [u for u in uids if after is None or u > after]        # "n:*" always returns the newest one
    kn, rep = known(conn), {"read": 0, "found": 0}
    for i in range(0, len(uids), BATCH):
        part = uids[i:i + BATCH]
        typ, data = imap.uid("fetch", ",".join(map(str, part)), f"(BODY.PEEK[]<0.{MAX_BYTES}>)")
        if typ != "OK":
            raise mail_alerts.MailError("Gmail stopped answering")        # these are read again next time
        for x in data or []:
            if not (isinstance(x, tuple) and len(x) > 1):
                continue
            rep["read"] += 1
            hit = sort_mail(email.message_from_bytes(x[1], policy=email.policy.default), kn, own)
            if hit:
                rep["found"] += conn.execute(
                    f"INSERT OR IGNORE INTO mail_hits ({', '.join(hit)}) VALUES ({', '.join('?' * len(hit))})",
                    list(hit.values())).rowcount
        conn.commit()
        tracker.set_mail_state(conn, key, part[-1], validity)
    return rep


def _own_addresses(account: str) -> set[str]:
    from . import formfill, outreach
    out = {account, formfill.load_answers().get("email", "")}
    try:
        p = outreach.load_profile()
        out |= {*p.reply_to, p.bcc}
    except outreach.OutreachError:
        pass
    return {a.strip().lower() for a in out if a and "@" in a}


def run(conn: sqlite3.Connection, day: date) -> str | None:
    """One scan of her Gmail. Returns an error line for the page or None; no addresses or mail text in it."""
    from . import mailer
    account = mailer._default_sender()
    if not account:
        return "Gmail check failed: no Gmail address in your profile"
    try:
        imap = mail_alerts.connect_gmail()
        try:
            mail_alerts._login(imap, account, mail_alerts.get_password)
            scan(conn, imap, account, _own_addresses(account), day)
        finally:
            try:
                imap.logout()
            except Exception:                              # logout is best effort
                pass
    except mail_alerts.MailError as e:
        return f"Gmail check failed: {e}"
    except Exception as e:                                 # noqa: BLE001 - a mail check must never break the page
        return f"Gmail check failed: {e.__class__.__name__}"
    return None


# ---------- her clicks ----------

def open_hits(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Suggestions waiting for her: interviews first, unclear ones last, newest first."""
    return conn.execute("""SELECT h.*, p.name AS person FROM mail_hits h LEFT JOIN people p ON p.id = h.person_id
                           WHERE h.status = 'open'
                           ORDER BY CASE h.kind WHEN 'interview' THEN 0 WHEN 'unsure' THEN 2 ELSE 1 END,
                                    h.received_at DESC, h.id DESC""").fetchall()


def close(conn: sqlite3.Connection, hit_id: int, status: str, day: date) -> bool:
    """Mark an open suggestion as decided. False if it already was (a double click)."""
    cur = conn.execute("UPDATE mail_hits SET status = ?, decided_at = ? WHERE id = ? AND status = 'open'",
                       (status, day.isoformat(), hit_id))
    conn.commit()
    return cur.rowcount == 1
