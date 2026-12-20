"""Header mapping shared by xlsx import and export.

I have not seen your real networking_tracker.xlsx, so headers are matched by loose aliases
(case/punctuation-insensitive). Anything that doesn't match is NOT dropped: it is stored in
extra_json under its original header and written back on export. The import report lists what
was unmapped so we can add aliases here after your first real import.
"""
import re
from datetime import date, datetime

SHEET_PEOPLE_MAIN = "Networking Tracker"
SHEET_WARM = "Warm Leads"
SHEET_ORGS = "Organizations"
SHEETS = (SHEET_PEOPLE_MAIN, SHEET_WARM, SHEET_ORGS)

PERSON_ALIASES = {
    "name": {"name", "person", "contact", "contact name", "full name"},
    "org": {"organization", "organisation", "org", "company", "employer", "institution", "lab"},
    "role": {"role", "title", "position", "job title"},
    "relationship": {"relationship", "connection", "how we know", "connection type", "how do i know them", "connection source"},
    "profile_url": {"linkedin", "linkedin url", "linkedin profile", "profile", "profile url", "url", "link"},
    "email": {"email", "e mail", "email address", "contact information", "contact info"},
    "status": {"status", "stage", "response status"},
    "last_contacted": {"date contacted", "contacted", "sent date", "date sent", "last contacted",
                       "message date", "outreach date", "date of outreach", "date of initial contact", "initial contact"},
    "follow_up": {"follow up", "follow up date", "next follow up", "followup", "follow up due", "follow up on"},
    "notes": {"notes", "comments", "note", "additional notes"},
}
ORG_ALIASES = {
    "name": {"organization", "organisation", "organization name", "org", "name", "company"},
    "type": {"type", "category", "sector", "kind"},
    "country": {"country", "location", "region", "city"},
    "url": {"website", "url", "link", "site"},
    "hires_international": {"hires international", "international students", "work authorization",
                            "work authorisation", "visa", "sponsorship", "hires international students"},
    "notes": {"notes", "comments", "note"},
}
PERSON_DATE_FIELDS = {"last_contacted", "follow_up"}

# Free-text status -> canonical status
_STATUS_WORDS = {
    "new": {"new", "", "not contacted", "to contact", "todo", "to do", "lead", "not started", "idea"},
    # "In Progress" in your tracker marks an application still being prepared (not yet submitted).
    "drafted": {"drafted", "draft", "draft ready", "in progress", "preparing"},
    "sent": {"sent", "pending", "awaiting response", "not yet responded", "contacted", "messaged", "emailed", "reached out", "message sent", "email sent",
             "dm sent", "connection sent", "requested", "no response", "awaiting reply", "waiting"},
    "replied": {"replied", "responded", "response", "got reply", "reply", "reply received", "connected",
                "response received", "in conversation"},
    "call booked": {"call booked", "call scheduled", "scheduled", "booked", "call set", "meeting booked",
                    "call done", "met", "meeting scheduled", "completed", "interview completed", "call completed"},
    "applied": {"applied"},
    "rejected": {"rejected", "declined", "closed", "no", "passed"},
    "offer": {"offer", "offered", "accepted"},
}
# Order matters: the first format that parses wins.
# Slash dates are read MONTH-first (US style): your real tracker is a US university template and
# contains "11/29/2026", which can only be month-first. Day-first is still the fallback, so
# "29/11/2026" also works. Dot dates (29.11.2026) are always day-first (European style).
_DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y")


def norm(h) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(h or "").lower()).strip()


def build_header_map(headers: list, aliases: dict[str, set]) -> dict:
    """header -> canonical field or None. First header claiming a field wins; later dupes go to extra."""
    out, used = {}, set()
    for h in headers:
        canon = next((c for c, names in aliases.items() if norm(h) in names and c not in used), None)
        if canon:
            used.add(canon)
        out[h] = canon
    return out


def parse_date(v):
    """Return (iso_string | None, ok). Excel dates arrive as datetime; text is tried against common formats.
    Ambiguous 03/04/2026 is read month-first (March 4). Change order in _DATE_FORMATS if wrong."""
    if v is None or str(v).strip() == "":
        return None, True
    if isinstance(v, datetime):
        return v.date().isoformat(), True
    if isinstance(v, date):
        return v.isoformat(), True
    s = str(v).strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat(), True
        except ValueError:
            pass
    return None, False


def normalize_status(text) -> tuple[str, bool]:
    """Return (canonical status, recognized)."""
    t = norm(text)
    for status, words in _STATUS_WORDS.items():
        if t in words:
            return status, True
    if "call" in t and ("book" in t or "sched" in t):
        return "call booked", True
    return "new", False


def normalize_hires(text) -> str:
    t = norm(text)
    if t in {"yes", "y", "true", "sponsors", "ok"}:
        return "yes"
    if t in {"no", "n", "false", "none"}:
        return "no"
    return "unknown"
