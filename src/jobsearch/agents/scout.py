"""Scout: sorts postings into the Summer 2027 / Long-term lists, screens them, scores and ranks them.

The pure part (this top section) never touches the DB or the network: keyword matching,
list sorting, the work-authorization screen, location tiers and the rule score.
The screen idea is adapted from github.com/pqthangv/AutoInternshipClaude (MIT).

Your personal goals (visa status, tiers, weights) come from the profile (data/scout.yaml);
keyword and place lists come from config/settings.toml [scout].
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

# ---------- keyword matching ----------

_RX: dict[tuple[str, bool], re.Pattern] = {}


def _rx(word: str) -> re.Pattern:
    """Whole-word pattern. Short all-caps words (ROS, NGO, PI, UN) match case-sensitively."""
    strict = 2 <= len(word) <= 4 and word.isupper()
    key = (word, strict)
    if key not in _RX:
        # An optional plural ending: "lab" also matches "labs", "NGO" matches "NGOs".
        _RX[key] = re.compile(r"(?<!\w)" + re.escape(word) + r"(?:s|es)?(?!\w)", 0 if strict else re.I)
    return _RX[key]


def hits(text: str, words: list[str]) -> list[str]:
    """The words (in list order) that appear in text as whole words."""
    if not text:
        return []
    low = text.lower()
    out = []
    for w in words:
        # Cheap substring test first; the whole-word regex only runs when the word is present at all.
        strict = 2 <= len(w) <= 4 and w.isupper()
        if (w in text) if strict else (w.lower() in low):
            if _rx(w).search(text):
                out.append(w)
    return out


def _sentence(text: str, phrase: str) -> str:
    """The sentence of text that contains phrase (for screen_why)."""
    m = _rx(phrase).search(text)
    if not m:
        return phrase
    start = max(text.rfind(c, 0, m.start()) for c in ".!?\n") + 1
    ends = [i for i in (text.find(c, m.end()) for c in ".!?\n") if i != -1]
    end = min(ends) + 1 if ends else len(text)
    return " ".join(text[start:end].split())


_NEG = re.compile(r"\b(not|no|unable|cannot|can't|won't|isn't|ineligible|without)\b|n't\b", re.I)


def _negated(text: str, phrase: str) -> bool:
    """Does the sentence holding phrase deny it ("No security clearance is required")?"""
    return bool(_NEG.search(_sentence(text, phrase)))


def _sig(cfg: dict, name: str) -> list[str]:
    return list((cfg.get("signals") or {}).get(name, []))


def _scr(cfg: dict, name: str) -> list[str]:
    return list((cfg.get("screen") or {}).get(name, []))


# ---------- which list ----------

def classify_lists(title: str, text: str, lists_hint: str | None, cfg: dict) -> tuple[str, bool, str | None]:
    """(lists, converts, note). lists is 'summer', 'long' or 'summer,long'."""
    both = f"{title}\n{text}"
    converts = bool(hits(both, _sig(cfg, "converts")))
    if lists_hint in ("summer", "long"):
        base = lists_hint
        note = None
    else:
        is_summer = bool(hits(title, _sig(cfg, "summer_words")) or hits(text, ["summer 2027"]))
        # Body text only counts for long-term when nothing says summer/intern (Workday's "Full time" = hours).
        is_long = bool(hits(title, _sig(cfg, "long_words")) or (not is_summer and hits(text, _sig(cfg, "long_words"))))
        note = None
        if is_long and not is_summer:
            base = "long"
        elif is_summer:
            base = "summer"
        else:
            base, note = "summer", "list unclear: check it (scout set <id> --list ...)"
    if converts and base == "summer":
        return "summer,long", True, note
    return base, converts, note


def detect_paid(text: str, cfg: dict) -> str:
    if hits(text, _sig(cfg, "paid_no")):
        return "no"
    if hits(text, _sig(cfg, "paid_yes")):
        return "yes"
    return "unknown"


# ---------- term ----------

_TERM_RX = [re.compile(r"\b(?:Summer|Fall|Autumn|Spring|Winter)\s+20\d\d\b", re.I),
            re.compile(r"\b\d+\s*-\s*\d+\s*months\b", re.I),
            re.compile(r"\b20\d\d\s+start\b", re.I),
            re.compile(r"\bflexible start\b", re.I)]


def detect_term(text: str) -> str:
    """The first term phrase in text ("Summer 2027", "3-6 months"), or "" when none is found."""
    for rx in _TERM_RX:
        m = rx.search(text or "")
        if m:
            return m.group(0)
    return ""


# ---------- places ----------

def _region_names(name: str, geo: dict) -> list[str]:
    """Region names that make up `name` ("north_america" = united_states + canada)."""
    if name == "north_america" and "north_america" not in geo:
        return ["united_states", "canada"]
    return [name]


_PLACE_RX: dict[tuple[str, ...], re.Pattern] = {}
_CODE_RX: dict[tuple[str, ...], re.Pattern] = {}


def _place_hit(part: str, words: list[str]) -> bool:
    # Place words are lowercase; match case-insensitively, whole words. One compiled pattern per word list
    # (Python's own regex cache is too small for all the place names, so it kept recompiling).
    key = tuple(words)
    rx = _PLACE_RX.get(key)
    if rx is None:
        if not words:
            return False
        rx = _PLACE_RX[key] = re.compile(
            r"(?<!\w)(?:" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) + r")(?!\w)", re.I)
    return bool(rx.search(part))


def _code_hit(part: str, codes: list[str]) -> bool:
    """Two-letter state/province codes count only as "City, XX" at the end (optionally a ZIP/postal code,
    a country, or a note in parentheses after it), in capitals: "on site" or "Milano, MI, Italy" don't."""
    key = tuple(codes)
    rx = _CODE_RX.get(key)
    if rx is None:
        if not codes:
            return False
        rx = _CODE_RX[key] = re.compile(
            r",\s*(?:" + "|".join(map(re.escape, codes)) + r")\s*(?:\d{5}(?:-\d{4})?|[A-Z]\d[A-Z]\s?\d[A-Z]\d)?"
            r"\s*(?:,\s*(?:US|USA|U\.S\.|United States|CA|Canada))?\s*(?:\([^)]*\))?\s*$")
    return bool(rx.search(part))


def _region_hit(part: str, name: str, geo: dict) -> bool:
    for n in _region_names(name, geo):
        words = geo.get(n, [n] if n not in geo else [])
        if _place_hit(part, list(words)) or _code_hit(part, list(geo.get(f"{n}_codes", []))):
            return True
    return False


def _parts(location: str) -> list[str]:
    return [x.strip() for x in re.split(r";|\||/|\bor\b", location or "") if x.strip()]


def location_tier(location: str, tiers: list[list[str]], geo: dict) -> int | None:
    """1-based tier of the best place in location; None if no tier matches."""
    best = None
    for part in _parts(location):
        for i, names in enumerate(tiers, start=1):
            if any(_region_hit(part, n, geo) for n in names):
                best = i if best is None else min(best, i)
                break
    return best


def is_us(location: str, geo: dict) -> bool:
    # "Toronto, ON, CA": CA here is Canada, so a Canadian match wins.
    return any(_region_hit(part, "united_states", geo) and not _region_hit(part, "canada", geo)
               for part in _parts(location))


def _authorized(location: str, profile: dict, geo: dict) -> bool:
    """Is the job in a place where the candidate needs no sponsorship?"""
    wa = profile.get("work_authorized") or []
    return any(_region_hit(part, n, geo) for part in _parts(location) for n in wa)


# ---------- screen ----------

_ORDER = {"ok": 0, "check": 1, "skip": 2}


# "3+ years of relevant experience", "minimum of 4 years experience" (3 years or more).
_YEARS = re.compile(r"(?<![\d\-\u2013])(?:(\d+)\s*(?:-|\u2013|to)\s*)?(\d+)\s*\+?\s*(?:years?|yrs)\b(?:\s+\w+){0,3}?\s+experience", re.I)
# "We have 10 years of experience helping clients" is about the company, not the applicant.
_ABOUT_US = re.compile(r"(?:we have|we've|our|with over)(?:\s+\w+){0,2}\s*$", re.I)


def years_required(text: str) -> str | None:
    """The phrase asking for 3+ years of experience (a range counts by its lower bound), else None."""
    for m in _YEARS.finditer(text):
        lower = int(m.group(1) or m.group(2))
        if lower >= 3 and not _ABOUT_US.search(text[max(0, m.start() - 30):m.start()]):
            return " ".join(m.group(0).split())
    return None


def never_apply(p: dict, profile: dict) -> str | None:
    """Why this is a job the owner never wants to apply to (profile "never_apply": company names, and phrases in the
    posting), else None. Where she may work makes no difference here."""
    never = profile.get("never_apply") or {}
    if org := hits(p.get("org") or "", never.get("orgs") or []):
        return f"On your never-apply list: {org[0]}"
    text = f"{p.get('title') or ''}\n{p.get('text') or ''}"
    ph = next((x for x in hits(text, never.get("phrases") or []) if not _negated(text, x)), None)
    return f"On your never-apply list: {_sentence(text, ph)}" if ph else None


def screen(p: dict, lst: str, profile: dict, cfg: dict) -> tuple[str, str, list[str]]:
    """('ok' | 'check' | 'skip', the sentence that caused it, notes) for one list."""
    geo = cfg.get("geo") or {}
    text = "\n".join(x for x in (p.get("title"), p.get("text"), p.get("sponsorship_hint")) if x)
    loc = p.get("location") or ""
    us = is_us(loc, geo)
    f1 = profile.get("us_status") == "f1"
    citizen = profile.get("us_status") == "citizen"
    authorized_here = _authorized(loc, profile, geo) or (us and citizen)
    found: list[tuple[str, str]] = []          # (result, why)
    notes: list[str] = []

    if why := never_apply(p, profile):
        return "skip", why, []
    if p.get("hires_international") == "no":
        found.append(("skip", "org does not hire internationally (tracker)"))
    if p.get("list_unclear"):
        found.append(("check", p["list_unclear"]))

    for ph in hits(text, _scr(cfg, "skip")):
        if not authorized_here and not _negated(text, ph):
            found.append(("skip", _sentence(text, ph)))
            break

    specific = False                           # a specific visa rule already explained the sentence
    for ph in hits(text, _scr(cfg, "us_no_sponsor")):
        specific = True
        if authorized_here:
            break
        if us and f1 and lst == "summer":
            found.append(("ok", _sentence(text, ph)))
            notes.append("US: CPT needed")
        elif us and f1:
            found.append(("check", _sentence(text, ph)))
            notes.append("US: OPT only, no H-1B later")
        else:
            found.append(("check", _sentence(text, ph)))
        break
    for ph in hits(text, _scr(cfg, "us_must_be_authorized")):
        specific = True
        if authorized_here:
            break
        if us and f1:
            found.append(("ok", _sentence(text, ph)))
            notes.append("US: CPT needed" if lst == "summer" else "US: OPT")
        else:
            found.append(("check", _sentence(text, ph)))
        break
    for ph in hits(text, _scr(cfg, "abroad_right_to_work")):
        specific = True
        if not authorized_here and not us:
            found.append(("check", _sentence(text, ph)))
        break
    for ph in hits(text, _scr(cfg, "grad_only")):
        found.append(("check", _sentence(text, ph)))
        break
    for ph in hits(text, _scr(cfg, "other_term_summer" if lst == "summer" else "other_term_long")):
        found.append(("check", _sentence(text, ph)))
        break
    if lst == "long":
        # Long list only: senior titles and 3+ years of experience are out of reach for an intern-level search.
        t = hits(p.get("title") or "", _scr(cfg, "senior_titles"))
        if t:
            found.append(("skip", p.get("title") or t[0]))
        yrs = years_required(text)
        if yrs:
            found.append(("skip", yrs))
    if lst == "long" and p.get("paid") == "no":
        found.append(("check", "unpaid long-term role"))
    # A posting that says it sponsors (and nowhere says it won't) needs no generic "sponsorship" check.
    offers = _offers_h1b(text, cfg)
    if not specific and not authorized_here and not offers:
        for ph in hits(text, _scr(cfg, "check")):
            found.append(("check", _sentence(text, ph)))
            break

    notes = list(dict.fromkeys(notes))         # each note once
    if not found:
        return "ok", "", notes
    worst = max(found, key=lambda f: _ORDER[f[0]])
    return worst[0], worst[1], notes


# ---------- rule score ----------

_TRACK_VALUE = (1.0, 0.75, 0.5, 0.25)
_TIER_VALUE = {1: 1.0, 2: 0.66, 3: 0.33}
NGO_TYPES = {"nonprofit", "non-profit", "ngo", "foundation", "charity"}


def _groups(profile: dict) -> list[list[str]]:
    """track_order as groups of equal tracks (a plain name, as in hand-made profiles, is a group of one)."""
    return [[g] if isinstance(g, str) else list(g) for g in profile.get("track_order", [])]


def track_rank(profile: dict, track: str) -> int:
    """Index of the group holding the track (tracks in one group rank the same)."""
    for i, g in enumerate(_groups(profile)):
        if track in g:
            return i
    return len(_groups(profile))


def best_track(text: str, profile: dict, cfg: dict) -> tuple[str, int]:
    tracks = cfg.get("tracks") or {}
    best, best_n = "other", 0
    for group in _groups(profile):
        for t in group:
            if t == "other":
                continue
            n = len(hits(text, tracks.get(t, [])))
            if n > best_n:                     # ties: earlier group, then earlier in the group
                best, best_n = t, n
    return best, best_n


def is_big_tech(org: str, profile: dict) -> bool:
    """True when the normalized org equals or starts with a big_tech name (whole words)."""
    o = _norm(org)
    return bool(o) and any(o == b or o.startswith(b + " ") for b in map(_norm, profile.get("big_tech") or []) if b)


def _offers_h1b(text: str, cfg: dict) -> bool:
    """A sponsorship sentence that isn't denied, and no 'will not sponsor' anywhere."""
    if hits(text, _scr(cfg, "us_no_sponsor")):
        return False
    return any(not _negated(text, ph) for ph in hits(text, _sig(cfg, "h1b_yes")))


def h1b_signal(text: str, cfg: dict, approvals: int | None) -> tuple[float, str | None]:
    """(value 0-1, where it came from). A 'will not sponsor' sentence cancels H-1B words in the text."""
    if _offers_h1b(text, cfg):
        return 1.0, "posting"
    n = approvals or 0
    if n >= 10:
        return 1.0, "uscis"
    if n >= 1:
        return 0.6, "uscis"
    return 0.0, None


def rule_score(p: dict, lst: str, profile: dict, cfg: dict, h1b_approvals: int | None) -> tuple[float, dict]:
    """Score 0-10 for one list, and every signal behind it (stored as score_parts)."""
    title, body = p.get("title") or "", p.get("text") or ""
    text = f"{title}\n{body}\n{p.get('sponsorship_hint') or ''}"
    geo = cfg.get("geo") or {}

    r_hits = hits(text, _sig(cfg, "research"))
    research = min(1.0, len(r_hits) / 3)
    n_hits = hits(text, _sig(cfg, "ngo"))
    ngo = 1.0 if (p.get("org_type") or "").lower() in NGO_TYPES else min(1.0, len(n_hits) / 2)
    track, t_n = best_track(text, profile, cfg)
    if track == "other":
        track_v = 0.1
    else:
        track_v = _TRACK_VALUE[min(track_rank(profile, track), 3)] * min(1.0, t_n / 2)
    tier = location_tier(p.get("location") or "", profile["location_tiers"][lst], geo)
    location = _TIER_VALUE.get(tier, 0.0)
    converts = 1.0 if p.get("converts") else 0.0
    h1b, h1b_src = h1b_signal(text, cfg, h1b_approvals)

    big_tech = 1.0 if is_big_tech(p.get("org") or "", profile) else 0.0
    s = {"research": research, "ngo": ngo, "track": track_v, "location": location, "converts": converts, "h1b": h1b,
         "big_tech": big_tech}
    w = profile["weights"][lst]
    total_w = sum(w.values())
    score = 10 * sum(w.get(k, 0.0) * s[k] for k in s) / total_w if total_w else 0.0
    # Long-term US jobs that say they won't sponsor: an F-1 holder gets OPT only, no H-1B later.
    penalty = None
    no_sp = hits(text, _scr(cfg, "us_no_sponsor"))
    if (lst == "long" and profile.get("us_status") == "f1" and no_sp and is_us(p.get("location") or "", geo)
            and not _authorized(p.get("location") or "", profile, geo)):
        factor = float(profile.get("long_no_sponsor_factor", 0.5))
        score *= factor
        penalty = {"factor": factor, "why": _sentence(text, no_sp[0])}
    # Long list: a role with no technical word at all is demoted.
    no_tech = None
    if lst == "long":
        tech = (_sig(cfg, "tech") + _sig(cfg, "generic") + _sig(cfg, "research")
                + [w for ws in (cfg.get("tracks") or {}).values() for w in ws])
        if not hits(text, tech):
            factor = float(profile.get("long_no_tech_factor", 0.6))
            score *= factor
            no_tech = {"factor": factor}
    # A title from another field ("Robotics Data Annotator") counts half, however many track words the text has.
    off_field = None
    off = hits(title, _sig(cfg, "off_field"))
    if off:
        factor = float(profile.get("off_field_factor", 0.5))
        score *= factor
        off_field = {"factor": factor, "words": off}
    score = round(score, 1)
    parts = {
        "research": {"value": round(research, 2), "words": r_hits},
        "ngo": {"value": round(ngo, 2), "words": n_hits},
        "track": {"value": round(track_v, 2), "name": track, "hits": t_n},
        "location": {"value": location, "tier": tier},
        "converts": {"value": converts},
        "h1b": {"value": h1b, "source": h1b_src, "approvals": h1b_approvals},
        "big_tech": {"value": big_tech},
        "no_text": not body.strip(),
        "penalty": penalty,
        "no_tech": no_tech,
        "off_field": off_field,
        "score": score,
    }
    return score, parts


# ======================================================================
# Storage: saving postings, duplicates, posting files (uses tracker helpers only)
# ======================================================================
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .. import tracker
from .scout_fetch import Posting, normalize_url

_LEGAL = r"\b(inc|llc|corp|corporation|co|ltd|lp|plc|gmbh|ag|sa|the)\b"


def title_matches(title: str, cfg: dict) -> bool:
    """True when the title has a track, research or NGO word."""
    words = [w for ws in (cfg.get("tracks") or {}).values() for w in ws]
    words += _sig(cfg, "research") + _sig(cfg, "ngo")
    return bool(hits(title, words))


def job_kind(title: str, text: str, cfg: dict) -> str | None:
    """'target' (title or body shows a track), 'generic' (plain engineering title), or None."""
    if title_matches(title, cfg):
        return "target"
    track_words = [w for ws in (cfg.get("tracks") or {}).values() for w in ws]
    if len(hits(text or "", track_words)) >= 2:
        return "target"
    if hits(title, _sig(cfg, "generic")):
        return "generic"
    return None


def _norm(s: str) -> str:
    s = re.sub(r"[^\w\s]", " ", (s or "").lower())
    s = re.sub(_LEGAL, " ", s)
    return " ".join(s.split())


def dedupe_key(org: str, title: str, location: str) -> str:
    return "|".join((_norm(org), _norm(title), _norm(location)))


def norm_lists(lists: str | None) -> str | None:
    if lists is None:
        return None
    return {"both": "summer,long", "long,summer": "summer,long"}.get(lists, lists)


@dataclass
class SaveResult:
    id: int
    status: str                      # new | duplicate | possible_duplicate | filled_text
    existing_id: int | None = None


def write_posting_file(postings_dir: Path, opp_id: int, p: Posting) -> None:
    """data/postings/<id>.txt, so `tailor make --job` and `cover make --job` work on it unchanged."""
    if not (p.text or "").strip():
        return
    postings_dir.mkdir(parents=True, exist_ok=True)
    head = [p.title, p.org, p.location, p.url]
    (postings_dir / f"{opp_id}.txt").write_text("\n".join(x for x in head if x) + "\n\n" + p.text.strip() + "\n", encoding="utf-8")


def save_posting(conn: sqlite3.Connection, p: Posting, *, lists: str | None = None,
                 postings_dir: Path, cfg: dict | None = None) -> SaveResult:
    """Insert a posting unless it is already there. Never records events (status stays 'new')."""
    from ..config import settings
    cfg = cfg if cfg is not None else settings.get("scout", {})
    url = normalize_url(p.url) if p.url else None
    key = dedupe_key(p.org, p.title, p.location)
    d = tracker.find_opportunity_dupes(conn, url, p.ats, p.external_id, key)
    if d["hard"] is None and not url and not p.external_id and d["possible"] is not None:
        # Pasted text with no link: nothing else tells two postings apart, so same org/title/place = same posting.
        d = {"hard": d["possible"], "possible": None}
    if d["hard"] is not None:
        old = d["hard"]
        if (p.text or "").strip() and not (old["posting_text"] or "").strip():
            tracker._set(conn, "opportunities", old["id"], tracker.OPP_FIELDS,
                         {"posting_text": p.text, "term": detect_term(f"{p.title}\n{p.text}"),
                          "kind": job_kind(p.title, p.text, cfg)})
            conn.commit()
            write_posting_file(postings_dir, old["id"], p)
            return SaveResult(old["id"], "filled_text", old["id"])
        return SaveResult(old["id"], "duplicate", old["id"])

    auto_lists, converts, _note = classify_lists(p.title, p.text, p.lists_hint, cfg)
    chosen = norm_lists(lists) or auto_lists
    org_id = tracker.get_or_create_org(conn, p.org, in_tracker=1) if p.org else None   # visible in your tracker
    opp_id = tracker.add_opportunity(
        conn, org_id, p.title or "(untitled)", location=p.location or None, url=p.url or None,
        deadline=p.deadline, lists=chosen, lists_manual=1 if lists else 0, converts=1 if converts else 0,
        paid=detect_paid(p.text, cfg), source=p.source, source_url=url, ats=p.ats, external_id=p.external_id,
        posting_text=p.text or None, dedupe_key=key, term=detect_term(f"{p.title}\n{p.text}"),
        dupe_of=d["possible"]["id"] if d["possible"] is not None else None,
        notes=p.sponsorship_hint, kind=job_kind(p.title, p.text, cfg))
    conn.commit()
    write_posting_file(postings_dir, opp_id, p)
    if d["possible"] is not None:
        return SaveResult(opp_id, "possible_duplicate", d["possible"]["id"])
    return SaveResult(opp_id, "new")


def set_lists(conn: sqlite3.Connection, opp_id: int, lists: str) -> None:
    """Your choice of list; the Scout never recomputes it afterwards."""
    lists = norm_lists(lists)
    if lists not in ("summer", "long", "summer,long"):
        raise ValueError("list must be summer, long or both")
    if conn.execute("SELECT 1 FROM opportunities WHERE id = ?", (opp_id,)).fetchone() is None:
        raise KeyError(opp_id)
    tracker._set(conn, "opportunities", opp_id, tracker.OPP_FIELDS, {"lists": lists, "lists_manual": 1})
    conn.commit()


def reclassify(conn: sqlite3.Connection, cfg: dict, *, dry_run: bool) -> list[tuple[int, str, str]]:
    """Re-decide the list of ReliefWeb / 80,000 Hours rows (never ones you set by hand), using the feed
    hint: an internship title -> summer, a "summer" title is left to classify_lists, the rest -> long.
    Returns (id, old lists, new lists) for the rows that change."""
    from .scout_sources import _feed_hint
    out = []
    rows = conn.execute("SELECT id, title, posting_text, lists, source_url FROM opportunities "
                        "WHERE lists_manual = 0 AND source_url IS NOT NULL").fetchall()
    for r in rows:
        host = (urlparse(r["source_url"]).hostname or "").lower()
        if host not in ("reliefweb.int", "jobs.80000hours.org"):
            continue
        hint = _feed_hint(r["title"], bool(hits(r["title"], ["intern", "internship"])))
        new = norm_lists(classify_lists(r["title"], r["posting_text"] or "", hint, cfg)[0])
        if new != r["lists"]:
            out.append((r["id"], r["lists"], new))
            if not dry_run:
                tracker._set(conn, "opportunities", r["id"], tracker.OPP_FIELDS, {"lists": new})
    if out and not dry_run:
        conn.commit()
    return out


# ======================================================================
# Ranking: screens and rule scores are recomputed on every run (cheap), so settings changes apply at once.
# ======================================================================
import hashlib
import json


def text_hash(text: str | None) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()


@dataclass
class Ranked:
    id: int
    org: str
    title: str
    location: str
    deadline: str | None
    lst: str
    screen: str
    screen_why: str
    notes: list
    track: str
    rule_score: float
    llm_score: float | None
    llm_track: str | None
    llm_why: str | None
    final: float
    converts: bool
    dupe_of: int | None
    no_text: bool
    h1b_note: str | None
    kind: str | None = None


_CLOSED = ("rejected", "offer")


def _row_post(r, cfg: dict) -> dict:
    return {"title": r["title"], "text": r["posting_text"] or "", "location": r["location"] or "",
            "org": r["org"] or "", "org_type": r["org_type"], "hires_international": r["hires_international"],
            "paid": r["paid"], "sponsorship_hint": r["notes"], "converts": bool(r["converts"]),
            "list_unclear": None if r["lists_manual"] else
            classify_lists(r["title"], r["posting_text"] or "", None, cfg)[2]}


def _h1b_note(parts: dict, label: str | None, text: str, cfg: dict) -> str | None:
    h = parts["h1b"]
    if h["source"] == "posting":
        ph = hits(text, _sig(cfg, "h1b_yes"))
        return "H-1B: " + _sentence(text, ph[0]) if ph else "H-1B: mentioned in posting"
    if h["source"] == "uscis":
        return f"H-1B: {h['approvals']} approvals {label or ''}".strip()
    return None


def rank(conn: sqlite3.Connection, lst: str, profile: dict, cfg: dict, *, include_skipped: bool = False,
         limit: int | None = None, h1b_lookup=None, write: bool = True) -> list[Ranked]:
    """Every open opportunity in list `lst`, best first; skip results last (only with include_skipped).
    write=False only reads (the web page), so viewing never writes to the DB."""
    rows = conn.execute(
        "SELECT o.*, g.name AS org, g.type AS org_type, g.hires_international "
        "FROM opportunities o LEFT JOIN organizations g ON g.id = o.org_id "
        f"WHERE o.status NOT IN ({','.join('?' * len(_CLOSED))})", _CLOSED).fetchall()
    llm = {r["opportunity_id"]: r for r in conn.execute("SELECT * FROM llm_scores WHERE list = ?", (lst,))}
    pkey = prompt_key(lst, profile)
    if h1b_lookup is None:                     # default: public USCIS sponsor history (scout h1b-update)
        from . import h1b
        h1b_lookup = lambda name: h1b.approvals_for(conn, name)
    out: list[Ranked] = []
    for r in rows:
        row_lists = (r["lists"] or "summer").split(",")
        if lst not in row_lists:
            continue
        p = _row_post(r, cfg)
        h = h1b_lookup(p["org"]) if (h1b_lookup and p["org"]) else None
        approvals, label = (h[0], h[1]) if h else (None, None)

        # Screen per list; the stored column keeps the worst across the row's lists.
        screens = {L: screen(p, L, profile, cfg) for L in row_lists}
        worst_list = max(screens, key=lambda L: _ORDER[screens[L][0]])
        res, why, notes = screens[lst]
        score, parts = rule_score(p, lst, profile, cfg, approvals)
        parts["screen"] = {"result": res, "why": why, "notes": notes}

        old = json.loads(r["score_parts"]) if r["score_parts"] else {}
        old[lst] = parts
        l = llm.get(r["id"])
        # An LLM score counts only if the text, model, prompt and your priorities are unchanged since.
        fresh = (l is not None and l["score"] is not None and l["text_hash"] == text_hash(r["posting_text"])
                 and l["prompt_hash"] == pkey)
        final = float(l["score"]) if fresh else score
        fit = final if (lst == "summer" or "summer" not in row_lists) else r["fit_score"]
        kind = job_kind(r["title"], r["posting_text"] or "", cfg)   # always fresh: the text may have arrived since
        if write:
            tracker._set(conn, "opportunities", r["id"], tracker.OPP_FIELDS, {"kind": kind,
                "screen": screens[worst_list][0], "screen_why": screens[worst_list][1], "rule_score": score,
                "score_parts": json.dumps(old), "track": parts["track"]["name"], "fit_score": fit,
                "term": r["term"] or detect_term(f"{r['title']}\n{r['posting_text'] or ''}") or None})
        if res == "skip" and not include_skipped:
            continue
        out.append(Ranked(
            id=r["id"], org=p["org"], title=r["title"], location=p["location"], deadline=r["deadline"], lst=lst,
            screen=res, screen_why=why, notes=notes, track=parts["track"]["name"], rule_score=score,
            llm_score=float(l["score"]) if fresh else None, llm_track=l["track"] if fresh else None,
            llm_why=l["why"] if fresh else None, final=final, converts=bool(r["converts"]),
            dupe_of=r["dupe_of"], no_text=parts["no_text"],
            h1b_note=_h1b_note(parts, label, f"{p['title']}\n{p['text']}", cfg), kind=kind))
    if write:
        conn.commit()
    out.sort(key=lambda x: (x.screen == "skip", -x.final, x.id))
    return out[:limit] if limit else out


# ======================================================================
# Optional LLM pass: re-scores the rule top N plus every 'check' row, per list. Cached by text hash.
# ======================================================================
from datetime import datetime as _dt

from ..config import ROOT as _ROOT

_TRACKS = ("ai_for_good", "cv_robotics_research", "investigative", "other")


def prompt_key(lst: str, profile: dict) -> str:
    """Hash of what shapes an LLM score besides the posting: model, prompt file and your priorities."""
    from ..config import settings
    path = _ROOT / "prompts" / "scout" / f"score_{lst}.txt"
    template = path.read_text(encoding="utf-8") if path.exists() else ""
    model = settings.get("llm", {}).get("model", "")
    return text_hash(f"{model}\n{template}\n{profile.get('priorities', {}).get(lst, '')}")


def _parse_llm(reply: str) -> dict | None:
    m = re.search(r"\{.*\}", reply or "", re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
        score = max(0.0, min(10.0, float(d["score"])))
    except (ValueError, KeyError, TypeError):
        return None
    track = d.get("track") if d.get("track") in _TRACKS else "other"
    return {"score": round(score, 1), "track": track, "why": " ".join(str(d.get("why", "")).split())[:300]}


def llm_pass(conn: sqlite3.Connection, lst: str, profile: dict, cfg: dict, *, top_n: int, chat_fn=None) -> dict:
    from .. import llm
    from ..config import settings
    chat_fn = chat_fn or llm.chat
    model = settings.get("llm", {}).get("model", "")
    template = (_ROOT / "prompts" / "scout" / f"score_{lst}.txt").read_text(encoding="utf-8")
    pkey = prompt_key(lst, profile)
    ranked = rank(conn, lst, profile, cfg)
    by_rule = sorted([r for r in ranked if r.screen != "skip"], key=lambda r: -r.rule_score)
    targets = by_rule[:top_n] + [r for r in by_rule[top_n:] if r.screen == "check"]
    report = {"scored": 0, "cached": 0, "failed": 0, "unavailable": False}
    for t in targets:
        row = conn.execute("SELECT posting_text FROM opportunities WHERE id = ?", (t.id,)).fetchone()
        h = text_hash(row["posting_text"])
        old = conn.execute("SELECT text_hash, prompt_hash FROM llm_scores WHERE opportunity_id = ? AND list = ?",
                           (t.id, lst)).fetchone()
        if old is not None and old["text_hash"] == h and old["prompt_hash"] == pkey:
            report["cached"] += 1
            continue
        prompt = template.format(priorities=profile["priorities"][lst], title=t.title, org=t.org,
                                 location=t.location, text=(row["posting_text"] or "(no text)")[:6000])
        got = None
        try:
            for _attempt in range(2):          # one retry on invalid JSON
                got = _parse_llm(chat_fn([{"role": "user", "content": prompt}], model=model))
                if got:
                    break
        except llm.LLMUnavailable:
            report["unavailable"] = True
            break
        if not got:
            report["failed"] += 1
            continue
        conn.execute("INSERT OR REPLACE INTO llm_scores (opportunity_id, list, score, track, why, model, text_hash, at, "
                     "prompt_hash) VALUES (?,?,?,?,?,?,?,?,?)", (t.id, lst, got["score"], got["track"], got["why"], model, h,
                                                  _dt.now().isoformat(timespec="seconds"), pkey))
        conn.commit()
        report["scored"] += 1
    return report
