"""Can the owner apply to this job at all? Reads the posting for three things the word lists in scout.screen
miss: a master's or PhD being required, a term other than next summer, and a work permit she would need already.

Fixed patterns, no LLM. A warning never hides a saved job, and the page shows why. rundown.pick puts such a job after
the others, and never picks one outside summer (NOT_SUMMER) for the summer list.
"""
from __future__ import annotations

import re

from . import scout

DEGREE = "Asks for a master's or PhD student or graduate"
NOT_SUMMER = "Not summer:"

_GRAD = re.compile(r"\bph\.?\s?d\b|\bdoctora(?:l|te)\b|\bmaster(?:['’]?s)?\b(?! data)|\bgraduate[- ]level\b"
                   r"|(?<!under)\bgraduate students?\b|(?-i:\bM\.?Sc?\b\.?)(?! (?:office|excel|word|teams))", re.I)
_UNDERGRAD = re.compile(r"\bbachelor|\bundergrad|(?-i:\bB\.?(?:Sc?|A|Eng)\b)|\bany degree\b", re.I)
# "a plus", "preferably": wished for, not required.
_SOFT = re.compile(r"\b(?:plus|prefer\w*|advantage\w*|desir\w*|nice to have|bonus|encouraged|not required|no)\b", re.I)
# Who the sentence is about: the applicant's degree, not a colleague's.
_APPLICANT = re.compile(r"\b(?:pursuing|enrol\w*|completing|obtaining|eligib\w*|required?|requires|must|open to|only"
                        r"|looking for|seeking|currently (?:a|an|in|doing)|doing an?|working towards?|studying for|current graduate|year of|in the process of)\b"
                        r"|^\W*(?:level|education\w*|degree|qualifications?)\b[^:]{0,20}:"
                        r"|^\W*(?:[\w-]+ ){0,2}?(?:master['’]?s?|ph\.?\s?d\.?)(?: (?:or|and|/) ?(?:master['’]?s?|ph\.?\s?d\.?))? (?:student|candidate)"
                        r"|^\W*(?:an? )?(?:master['’]?s?|ph\.?\s?d\.?|msc)(?: (?:or|and|/) ?(?:master['’]?s?|ph\.?\s?d\.?))?(?: degree)? in\b"
                        r"|\bas an? [^.]{0,60}\bph\.?\s?d\.? (?:\w+ ){0,3}intern\b", re.I)
_GRAD_TITLE = re.compile(r"\bpost-?doc", re.I)

_MONTHS = "january february march april may june july august september october november december".split()
_START = re.compile(r"\bstart(?:s|ing)?(?: date)?\s*:(?!\s*from\b)[^.\n]{0,12}?\b(early|%s)\b[^.\n]{0,12}?\b(20\d\d)\b"
                    % "|".join(_MONTHS), re.I)

# Hired beside their studies (a German "Werkstudent"), so during term. Only the title counts: postings often name
# these jobs in the text of a real internship.
_DURING_TERM = re.compile(r"\bworking student|\bstudent worker\b|werkstudent|\bpart[- ]time\b"
                          r"|\b(?:[12]?\d\s*(?:-|\u2013|to)\s*)?[12]\d\s*(?:hours|hrs|h)\s*(?:/|per|a)\s*(?:week|wk)\b", re.I)

_PERMIT = re.compile(r"\bwork(?:ing)? (?:authori[sz]ation|permits?|visa)\b|\bright to (?:live and )?work\b"
                     r"|\b(?:authori[sz]ed|eligible) to work\b", re.I)
_NEEDED = re.compile(r"\b(?:must|required?|requires|already|only if|need to|valid|unable|cannot|not able)\b|\bcan['’]t\b", re.I)


def _segments(text: str) -> list[str]:
    """Lines, cut into sentences ("Ph.D. in" and "M.S. or" stay whole: the next word must be capitalized)."""
    return [s.strip() for line in (text or "").splitlines()
            for s in re.split(r"(?<=[a-z)][.!?;])\s+(?=[A-Z])", line) if s.strip()]


def _short(s: str) -> str:
    s = " ".join(s.split())
    return s if len(s) <= 140 else s[:137].rstrip() + "..."


def _degree(title: str, segs: list[str]) -> bool:
    if _GRAD_TITLE.search(title) or (_GRAD.search(title) and not _UNDERGRAD.search(title)):
        return True
    asks = [s for s in segs if _APPLICANT.search(s)]
    if any(_UNDERGRAD.search(s) for s in asks):
        return False
    return any(_GRAD.search(s) and not _SOFT.search(s) for s in asks)


def _other_term(title: str, segs: list[str], cfg: dict) -> str | None:
    """The phrase that puts the job outside next summer, else None."""
    screen = cfg.get("screen") or {}
    summer = screen.get("summer_term", "Summer 2027")
    if summer.lower() in "\n".join([title, *segs]).lower():
        return None
    year = summer.split()[-1]
    terms = screen.get("other_term_summer") or []
    for s in [title, *segs]:
        m = _START.search(s)
        if m and (m.group(2) != year or m.group(1).lower() not in ("may", "june", "july")):
            return _short(s)
        # "Spring 2027" counts as the job's term in the title, on a line of its own, or next to "program/internship";
        # "graduating between Fall 2027 and ..." is about the applicant.
        plain = re.sub(r"\b(spring|fall|autumn|winter|summer) of (20\d\d)", r"\1 \2", s, flags=re.I)
        if scout.hits(plain, terms) and not re.search(r"graduat|class of|enrol", s, re.I) and (
                s is title or len(s) <= 40 or re.search(r"\b(?:program|internship|intern|join)\b", s, re.I)):
            return _short(s)
    return None


def warnings(p: dict, lst: str, profile: dict, cfg: dict) -> list[str]:
    """Why she may not be able to apply, as short lines for the page. [] = nothing found (or no text to read)."""
    title, loc = p.get("title") or "", p.get("location") or ""
    segs = _segments(p.get("text") or "")
    geo = cfg.get("geo") or {}
    out = []
    if _degree(title, segs):
        out.append(DEGREE)
    if lst == "summer":
        t = _other_term(title, segs, cfg)
        if t:
            out.append(f"{NOT_SUMMER} {t}")
        elif _DURING_TERM.search(title) and not re.search(r"\bintern(?:ship)?s?\b|\bsummer\b", title, re.I):
            out.append(f"{NOT_SUMMER} this looks like a part-time job during term")
    # In the US an F-1 student interns on CPT; scout.screen already handles US wording.
    if not scout.is_us(loc, geo) and not scout._authorized(loc, profile, geo):
        need = next((s for s in segs if _PERMIT.search(s) and _NEEDED.search(s)
                     and not re.search(r"\bunited states\b|\bu\.?s\.?\b", s, re.I)), None)
        if need:
            out.append(f"Needs a work permit you don't have: {_short(need)}")
    return out
