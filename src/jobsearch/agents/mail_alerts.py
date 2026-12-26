"""Gmail job alerts: reads job-alert emails (e.g. LinkedIn's) over IMAP and adds the jobs to the Scout.

Safety rules this module keeps (CLAUDE.md rules 1 and 2, scout-widen design):
- Read-only. The inbox is opened with select(..., readonly=True), which sends IMAP EXAMINE, and messages are
  read with BODY.PEEK so not even the "read" flag changes. The only IMAP commands used are LOGIN, STATUS,
  EXAMINE, UID SEARCH, UID FETCH and LOGOUT. Nothing here can send, move, flag or delete mail.
- The Gmail app password lives only in the macOS Keychain (service "jobsearch-gmail", account = the address).
  It is read just before login and handed to login(); it is never printed, logged, stored or put in
  exception text (login errors are re-raised `from None`, which drops the server's original message).
- LinkedIn links from the emails are stored, never fetched. The job is looked up on the company's public
  Greenhouse / Lever / Ashby board instead, using the same public API URLs as scout_fetch.fetch_posting.
"""
from __future__ import annotations

import email
import email.policy
import imaplib
import re
import sqlite3
import subprocess
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path

from .. import tracker
from . import scout, scout_sources
from .scout_fetch import (Blocked, FetchError, Posting, normalize_url, parse_ashby, parse_greenhouse,
                          parse_lever)

SERVICE = "jobsearch-gmail"          # Keychain service name for the app password
# For scout_sources.keep_row. Alert rows have no list hint, so keep_row keeps every job: alerts have no title
# filter (the alert's own search already chose them). The call stays so a future keep_row rule applies here too.
ALERT_SOURCE = {"name": "gmail-alerts", "allow_generic": True}
FIRST_RUN_DAYS = 14                  # the first run looks back this many days

# A job link in an alert email: linkedin.com/jobs/view/<id> or /comm/jobs/view/<id> (optionally slug-<id>).
JOB_LINK = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[\w%-]*?-)?(\d+)", re.I)


class MailError(Exception):
    """Gmail could not be read. Messages never contain the password."""


class NoPassword(MailError):
    """No app password in the Keychain yet."""


class LoginFailed(MailError):
    """Gmail refused the login (wrong or revoked app password)."""


# ---------- Keychain ----------

def no_password_message(account: str) -> str:
    return (f"No Gmail app password in the Keychain for {account}. Store it with: "
            f"security add-generic-password -s {SERVICE} -a {account} -w  (it asks for the password)")


def get_password(account: str, run=subprocess.run) -> str:
    """The app password from the macOS Keychain. Output is captured, never shown; errors carry no secret."""
    try:
        r = run(["security", "find-generic-password", "-s", SERVICE, "-a", account, "-w"],
                capture_output=True, text=True)
    except OSError:
        raise NoPassword(no_password_message(account)) from None
    if r.returncode != 0 or not (r.stdout or "").strip():
        raise NoPassword(no_password_message(account))
    return r.stdout.rstrip("\r\n")


# ---------- IMAP (read-only) ----------

def connect_gmail():
    """Default imap_factory: a TLS connection to Gmail's IMAP server."""
    return imaplib.IMAP4_SSL("imap.gmail.com", 993)


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_SAFE_SENDER = re.compile(r"^[\w.+-]+@[\w.-]+$")


def _imap_date(d: date) -> str:
    """IMAP SEARCH date (e.g. 12-Dec-2026), independent of the machine's locale."""
    return f"{d.day:02d}-{_MONTHS[d.month - 1]}-{d.year}"


def _login(imap, account: str, password_fn) -> None:
    # The password goes straight from the Keychain into login(); no variable holds it.
    try:
        imap.login(account, password_fn(account))
    except (imaplib.IMAP4.error, UnicodeError):
        # `from None` drops the server's original text, which could echo what was sent.
        raise LoginFailed("Gmail login failed: check or recreate the app password") from None


def _uidvalidity(imap) -> int | None:
    typ, data = imap.status("INBOX", "(UIDVALIDITY)")
    m = re.search(rb"UIDVALIDITY (\d+)", b" ".join(x for x in data if isinstance(x, bytes)))
    return int(m.group(1)) if typ == "OK" and m else None


def fetch_alert_messages(imap, senders: list[str], since_uid: int | None, since_days: int) -> list[tuple[int, bytes]]:
    """(uid, raw email) for alert emails, oldest first. Opens the inbox read-only (EXAMINE).
    since_uid set: only UIDs from since_uid on; else emails from the last since_days days."""
    imap.select("INBOX", readonly=True)
    uids: set[int] = set()
    for sender in senders:
        if not _SAFE_SENDER.match(sender or ""):
            continue                                   # odd characters could change the IMAP command
        if since_uid is not None:
            crit = ["FROM", f'"{sender}"', "UID", f"{since_uid}:*"]
        else:
            crit = ["FROM", f'"{sender}"', "SINCE", _imap_date(date.today() - timedelta(days=since_days))]
        typ, data = imap.uid("search", *crit)
        if typ != "OK":
            continue
        for chunk in data:
            uids.update(int(x) for x in (chunk or b"").split())
    if since_uid is not None:
        # IMAP quirk: "n:*" always matches the newest message, even when its UID is below n.
        uids = {u for u in uids if u >= since_uid}
    out = []
    for u in sorted(uids):
        typ, data = imap.uid("fetch", str(u), "(BODY.PEEK[])")
        raw = next((part[1] for part in data or [] if isinstance(part, tuple) and len(part) > 1), None)
        if typ == "OK" and raw:
            out.append((u, raw))
    return out


# ---------- parsing alert emails ----------

_BLOCK = {"p", "div", "br", "li", "tr", "td", "table", "h1", "h2", "h3", "h4", "span"}


class _Cards(HTMLParser):
    """Groups the email's text by job: every text line after a job link (until the next job) belongs to it."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.jobs: dict[str, list[str]] = {}       # job id -> text lines, in email order
        self.current: str | None = None
        self.buf: list[str] = []

    def _flush(self):
        line = " ".join("".join(self.buf).split())
        self.buf = []
        if line and self.current is not None:
            self.jobs[self.current].append(line)

    def handle_starttag(self, tag, attrs):
        if tag in _BLOCK:
            self._flush()
        if tag == "a":
            m = JOB_LINK.search(dict(attrs).get("href") or "")
            if m:
                self._flush()
                self.current = m.group(1)
                self.jobs.setdefault(self.current, [])

    def handle_endtag(self, tag):
        if tag in _BLOCK or tag == "a":
            self._flush()

    def handle_data(self, data):
        self.buf.append(data)


def _html_part(raw: bytes) -> str | None:
    try:
        msg = email.message_from_bytes(raw, policy=email.policy.default)
        part = msg.get_body(preferencelist=("html",))
        return part.get_content() if part is not None else None
    except (LookupError, ValueError, TypeError, AttributeError):
        return None


def parse_alert(raw: bytes) -> list[Posting]:
    """The jobs in one alert email (empty list if the layout isn't recognized).
    Title = the first text after the job link; then "Company · Location" (or company and location lines)."""
    html = _html_part(raw)
    if not html:
        return []
    p = _Cards()
    p.feed(html)
    p.close()
    p._flush()
    out = []
    for job_id, lines in p.jobs.items():
        if not lines:
            continue
        title, org, location = lines[0], "", ""
        rest = lines[1:]
        if rest and "·" in rest[0]:
            org, _, location = (x.strip() for x in rest[0].partition("·"))
        elif rest:
            org = rest[0]
            location = rest[1] if len(rest) > 1 else ""
        if not org:
            continue
        # The clean link: no tracking parameters (they identify the recipient).
        out.append(Posting(org=org, title=title, location=location, source="alert", lists_hint=None,
                           url=f"https://www.linkedin.com/jobs/view/{job_id}"))
    return out


# ---------- finding the job on a public ATS board ----------

def board_slugs(org: str) -> list[str]:
    """Likely board names for an org: "Acme Robotics, Inc." -> ["acmerobotics", "acme-robotics"]."""
    words = re.sub(r"[^\w\s]", " ", (org or "").lower())
    words = re.sub(scout._LEGAL, " ", words).split()
    out = []
    for s in ("".join(words), "-".join(words)):
        if s and s not in out:
            out.append(s)
    return out


def _tokens(title: str) -> list[str]:
    return re.sub(r"[^\w\s]", " ", (title or "").lower()).split()


_INTERN_WORDS = {"intern", "interns", "internship", "internships", "praktikum", "praktikant", "praktikantin",
                 "werkstudent", "werkstudentin"}


def _is_intern(tokens: list[str]) -> bool:
    """Internship-type title (intern, internship, Praktikum, working student / Werkstudent)."""
    return bool(_INTERN_WORDS & set(tokens)) or "working student" in " ".join(tokens)


def title_match_score(a: str, b: str) -> int:
    """2 = same normalized title, 1 = close (shared words / the LARGER title's words >= 0.8), 0 = no match.
    An internship title never matches a non-internship one, so an intern alert is not swapped for a full-time job."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb or _is_intern(ta) != _is_intern(tb):
        return 0
    if " ".join(ta) == " ".join(tb):
        return 2
    sa, sb = set(ta), set(tb)
    return 1 if len(sa & sb) / max(len(sa), len(sb)) >= 0.8 else 0


def titles_match(a: str, b: str) -> bool:
    return title_match_score(a, b) > 0


def _board(fetcher, url: str, cache: dict):
    """A board's JSON, or None when it doesn't exist. Cached for the run (one org often has several jobs)."""
    if url not in cache:
        try:
            cache[url] = fetcher.get_json(url)
        except (FetchError, Blocked):
            cache[url] = None
    return cache[url]


def _candidates(slug: str, fetcher, cache: dict):
    """(board title, function that builds the ATS Posting) for every job on the slug's public boards."""
    d = _board(fetcher, f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", cache)
    for j in d.get("jobs") or [] if isinstance(d, dict) else []:
        url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{j['id']}"
        yield j.get("title", ""), lambda url=url: parse_greenhouse(fetcher.get_json(url))
    d = _board(fetcher, f"https://api.lever.co/v0/postings/{slug}", cache)
    for j in d if isinstance(d, list) else []:
        yield j.get("text", ""), lambda j=j: parse_lever(j, company=slug)
    d = _board(fetcher, f"https://api.ashbyhq.com/posting-api/job-board/{slug}", cache)
    for j in d.get("jobs") or [] if isinstance(d, dict) else []:
        yield j.get("title", ""), lambda j=j, d=d: parse_ashby(d, j.get("id"), board=slug)


def find_on_ats(p: Posting, fetcher, cache: dict | None = None) -> Posting | None:
    """The same job on the org's public Greenhouse, Lever or Ashby board (with its text), or None.
    The best match wins: an exact title beats a close one; among equals, the first found."""
    cache = {} if cache is None else cache
    best, best_score = None, 0
    for slug in board_slugs(p.org):
        try:
            for title, build in _candidates(slug, fetcher, cache):
                score = title_match_score(p.title, title)
                if score > best_score:
                    best, best_score = build, score
                if best_score == 2:
                    break
        except (AttributeError, TypeError, KeyError):
            continue                                  # odd answer from one board: try the next guess
        if best_score == 2:
            break
    if best is None:
        return None
    try:
        return best()
    except (FetchError, Blocked, AttributeError, TypeError, KeyError):
        return None


# ---------- the whole run ----------

def _already_have(conn: sqlite3.Connection, p: Posting) -> bool:
    """Same link, or same org|title|location (e.g. it came from a public list first)."""
    d = tracker.find_opportunity_dupes(conn, normalize_url(p.url) if p.url else None, p.ats, p.external_id,
                                       scout.dedupe_key(p.org, p.title, p.location))
    return d["hard"] is not None or d["possible"] is not None


def run_alerts(conn: sqlite3.Connection, account: str, profile: dict, cfg: dict, *, imap_factory, fetcher,
               postings_dir: Path, dry_run: bool, days: int = FIRST_RUN_DAYS, password_fn=None) -> dict:
    """Read new alert emails, save their jobs (ATS link and text when found, else the LinkedIn link only).
    Returns {"emails", "jobs", "added", "ats_matched", "unparsed", "sample"}. Raises MailError subclasses."""
    password_fn = password_fn or get_password           # looked up at call time (tests replace it)
    senders = list(profile.get("alert_senders") or [])
    rep = {"emails": 0, "jobs": 0, "added": 0, "ats_matched": 0, "unparsed": 0, "sample": []}
    try:
        imap = imap_factory()
    except (OSError, imaplib.IMAP4.error) as e:
        raise MailError(f"Could not reach Gmail ({e.__class__.__name__}); check the connection") from None
    try:
        try:
            _login(imap, account, password_fn)
            validity = _uidvalidity(imap)
            st = tracker.get_mail_state(conn, account)
            # A stored UID only means something while UIDVALIDITY is unchanged; else search by date again.
            since_uid = None
            if st is not None and st["last_uid"] is not None and st["uidvalidity"] == validity:
                since_uid = st["last_uid"] + 1
            messages = fetch_alert_messages(imap, senders, since_uid, days)
        except (OSError, imaplib.IMAP4.error) as e:
            raise MailError(f"Reading Gmail failed ({e.__class__.__name__})") from None
        except (ValueError, TypeError) as e:          # malformed server answer (e.g. a non-numeric UID)
            raise MailError(f"Gmail sent an unexpected answer ({e.__class__.__name__})") from None
    finally:
        try:
            imap.logout()
        except (OSError, imaplib.IMAP4.error):
            pass

    seen: set[str] = set()                               # LinkedIn links already handled this run
    cache: dict = {}
    for _uid, raw in messages:
        rep["emails"] += 1
        posts = parse_alert(raw)
        if not posts:
            rep["unparsed"] += 1                         # layout change or not a job email: counted, run goes on
            continue
        for p in posts:
            if p.url in seen:
                continue
            seen.add(p.url)
            rep["jobs"] += 1
            if not scout_sources.keep_row(p, ALERT_SOURCE, cfg, list(profile.get("big_tech") or [])):
                continue
            if len(rep["sample"]) < 10:
                rep["sample"].append(p)
            if dry_run or _already_have(conn, p):
                continue
            hit = find_on_ats(p, fetcher, cache)
            if hit is not None:
                rep["ats_matched"] += 1
                # The ATS gives the real link, id and text; keep LinkedIn's company name and the alert source.
                hit.org, hit.source, hit.lists_hint = p.org, "alert", None
                hit.location = hit.location or p.location
                if _already_have(conn, hit):
                    continue
                p = hit
            r = scout.save_posting(conn, p, postings_dir=postings_dir, cfg=cfg)
            if r.status in ("new", "possible_duplicate"):
                rep["added"] += 1

    if not dry_run and validity is not None:
        last = max([u for u, _ in messages], default=None)
        if last is None and st is not None and st["uidvalidity"] == validity:
            last = st["last_uid"]
        tracker.set_mail_state(conn, account, last, validity)
    return rep
