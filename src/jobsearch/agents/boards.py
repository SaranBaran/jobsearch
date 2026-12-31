"""Companies the owner flags on the Jobs page: paste a name or a link, the app finds their job board, saves the
jobs that can fit and looks again once a day.

Reads only the public job feeds of four hiring sites (Greenhouse, Lever, Ashby, Personio) and, for a company
website, that page and its careers pages, through the polite scout_fetch.Fetcher. LinkedIn is never opened.
"""
from __future__ import annotations

import re
import sqlite3
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from .. import tracker
from . import eligible, rundown, scout
from .scout_fetch import (FetchError, Posting, _slug_name, html_to_text, is_linkedin, links, parse_ashby,
                          parse_greenhouse, parse_lever)
from .scout_profile import load_profile

SOURCE = "board"
_SLUG = r"([A-Za-z0-9][\w.-]*)"
_BOARDS = [("greenhouse", re.compile(r"(?:job-)?boards(?:-api)?(?:\.eu)?\.greenhouse\.io/(?:v1/boards/|embed/job_board(?:/js)?\?for=)?" + _SLUG)),
           ("lever", re.compile(r"(?:jobs|api)\.lever\.co/(?:v0/postings/)?" + _SLUG)),
           ("ashby", re.compile(r"(?:jobs|api)\.ashbyhq\.com/(?:posting-api/job-board/)?" + _SLUG)),
           ("personio", re.compile(r"([a-z0-9][a-z0-9-]*)\.jobs\.personio\.(?:de|com)"))]
_CAREERS = re.compile(r"career|jobs?\b|karriere|join[ -]?us|work[ -]with|stellen|vacanc|openings", re.I)
_LEGAL = re.compile(r"\b(gmbh|ag|se|ug|kg|inc|llc|ltd|corp|co|e\.?v)\b\.?", re.I)
_STUDENT = re.compile(r"\bintern(?:ship)?s?\b|praktik(?:um|ant)|working student|werkstud|\bthesis\b|abschlussarbeit|\bco-op\b", re.I)


@dataclass
class Flagged:
    name: str
    site: str | None = None          # None = no job board found
    open: int = 0                    # jobs on the board
    added: int = 0                   # new ones saved
    places: str = ""                 # where the jobs are: lets the owner see a wrong company at once
    org_id: int | None = None


def fits(title: str, cfg: dict) -> str | None:
    """The list a job belongs to ('summer' for student jobs, else 'long'), or None: not worth saving."""
    if scout.hits(title, scout._scr(cfg, "senior_titles") + ["business developer"]):
        return None
    technical = scout.title_matches(title, cfg) or scout.hits(title, scout._sig(cfg, "generic"))
    if _STUDENT.search(title):
        return "summer" if technical or scout.hits(title, scout._sig(cfg, "tech")) else None
    if re.search(r"machine learning|\bdata scien|\bengineer(?:ing)?\b", title, re.I) and not scout.hits(title, ["sales"]):
        return "long"
    return "long" if technical else None


def _personio(xml: str, slug: str) -> list[Posting]:
    out = []
    for p in ET.fromstring(xml).iter("position"):
        offices = [o.text for o in p.iter("office") if o.text]
        text = "\n".join(html_to_text(f"{d.findtext('name') or ''}<br>{d.findtext('value') or ''}")
                         for d in p.iter("jobDescription"))
        out.append(Posting(org=p.findtext("subcompany") or "", title=(p.findtext("name") or "").strip(),
                           location="; ".join(dict.fromkeys(offices)), text=text, ats="personio",
                           url=f"https://{slug}.jobs.personio.de/job/{p.findtext('id')}",
                           external_id=f"{slug}/{p.findtext('id')}"))
    return out


def jobs_on(site: str, slug: str, fetcher) -> list[Posting]:
    """Every open job on one board. Raises FetchError when there is no such board."""
    try:
        if site == "greenhouse":
            d = fetcher.get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
            return [parse_greenhouse(j) for j in d["jobs"]]
        if site == "lever":
            return [parse_lever(j, slug) for j in fetcher.get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json")]
        if site == "ashby":
            d = fetcher.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
            return [parse_ashby({"jobs": [j]}, j["id"], slug) for j in d["jobs"]]
        return _personio(fetcher.get_text(f"https://{slug}.jobs.personio.de/xml"), slug)
    except (ET.ParseError, KeyError, TypeError, AttributeError):
        raise FetchError("the job board's answer had an unexpected shape") from None


def _board_in(text: str) -> tuple[str, str] | None:
    """The first job board address in a link or a page: (site, slug)."""
    for site, rx in _BOARDS:
        for m in rx.finditer(text):
            if m.group(1).lower() not in ("embed", "api", "v1", "www"):
                return site, m.group(1)
    return None


def _guess(name: str, fetcher) -> tuple[str, str, list[Posting]] | None:
    """Try the company's name as the board address on each hiring site; the board with the most jobs wins."""
    words = re.findall(r"[a-z0-9]+", _LEGAL.sub(" ", name.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")))
    found = []
    for slug in dict.fromkeys(("".join(words), "-".join(words))):
        for site in ("greenhouse", "ashby", "lever", "personio"):
            try:
                jobs = jobs_on(site, slug, fetcher) if slug else []
            except FetchError:
                continue
            if jobs:
                found.append((site, slug, jobs))
    return max(found, key=lambda f: len(f[2]), default=None)


def _from_website(url: str, fetcher) -> tuple[str, str] | None:
    """The board a company's own website links to: on that page, or on up to three of its careers pages."""
    page = fetcher.get_text(url)
    hit = _board_in(page)
    if hit:
        return hit
    seen = {url}
    for href, text in links(page, url):
        if len(seen) > 3:
            break
        if href in seen or is_linkedin(href) or not _CAREERS.search(f"{text} {href}"):
            continue
        seen.add(href)
        try:
            hit = _board_in(href) or _board_in(fetcher.get_text(href))
        except FetchError:
            continue
        if hit:
            return hit
    return None


def _save(conn, org: str, jobs: list[Posting], cfg: dict, postings_dir: Path) -> list[int]:
    """Save the jobs that can fit; returns the ids of the new ones."""
    new = []
    for p in jobs:
        p.lists_hint = fits(p.title, cfg)
        if p.lists_hint is None:
            continue
        p.org, p.source = org, SOURCE
        r = scout.save_posting(conn, p, postings_dir=postings_dir, cfg=cfg)
        if r.status in ("new", "possible_duplicate"):
            new.append(r.id)
    return new


def _to_today(conn, new: list[int], profile: dict, cfg: dict) -> None:
    """New summer jobs at a company she put first go on Today, unless something says she can't apply."""
    for i in new:
        o = conn.execute("SELECT title, location, lists, posting_text AS text FROM opportunities WHERE id = ?", (i,)).fetchone()
        if "summer" in o["lists"] and not eligible.warnings(dict(o), "summer", profile, cfg):
            rundown.add(conn, i, date.today())


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def flag(conn: sqlite3.Connection, text: str, fetcher, *, cfg: dict, postings_dir: Path) -> Flagged:
    """Flag the company in `text` (a name, its website, its job board or one of its postings) and save its jobs.
    ValueError: nothing the app may look up."""
    text = " ".join((text or "").split())
    if not text or len(text) > 200:
        raise ValueError("Paste a company name or a link to its website or job page.")
    is_link = bool(re.match(r"(?:https?://)?[\w-]+(?:\.[\w-]+)+(?:[/?#]\S*)?$", text, re.I))
    url = text if re.match(r"https?://", text, re.I) else f"https://{text}"
    if is_link and is_linkedin(url):
        raise ValueError("The app never opens LinkedIn. Paste the company's name or website instead.")

    name, found = text, None
    if is_link:
        host = (urlsplit(url).hostname or "").removeprefix("www.")
        name = _slug_name(host.split(".")[-2] if host.count(".") else host)
        try:
            hit = _board_in(url) or _from_website(url, fetcher)
            if hit:
                name = _slug_name(hit[1])
                found = (*hit, jobs_on(*hit, fetcher))
        except FetchError:
            pass                                     # try the name below; else the company is only flagged
    if not is_link:                                  # a company whose board is known: read that one, never guess again
        b = conn.execute("SELECT b.*, g.name FROM boards b JOIN organizations g ON g.id = b.org_id "
                         "WHERE lower(g.name) = lower(?) AND b.site IS NOT NULL", (name,)).fetchone()
        if b:
            try:
                found = (b["site"], b["slug"], jobs_on(b["site"], b["slug"], fetcher))
            except FetchError:                       # not answering now: the daily check tries again
                return Flagged(b["name"], b["site"], b["open_jobs"] or 0, 0, "", b["org_id"])
    found = found or _guess(name, fetcher)
    site, slug, jobs = found or (None, None, [])
    if is_link:                                      # a typed name stays as typed
        name = next((j.org for j in jobs if j.org), name)

    same = conn.execute("SELECT b.org_id, g.name FROM boards b JOIN organizations g ON g.id = b.org_id "
                        "WHERE b.site = ? AND b.slug = ?", (site, slug)).fetchone()
    if same:
        org_id, name = same["org_id"], same["name"]
    else:
        org_id = tracker.get_or_create_org(conn, name, in_tracker=1)
    conn.execute("INSERT INTO boards (org_id, site, slug, open_jobs, checked_at) VALUES (?, ?, ?, ?, ?) "
                 "ON CONFLICT (org_id) DO UPDATE SET site = coalesce(excluded.site, site), slug = coalesce(excluded.slug, slug), "
                 "open_jobs = excluded.open_jobs, checked_at = excluded.checked_at, error = NULL",
                 (org_id, site, slug, len(jobs), _now()))
    conn.commit()
    places = dict.fromkeys(x.strip() for j in jobs for x in j.location.split(";") if x.strip())
    return Flagged(name, site, len(jobs), len(_save(conn, name, jobs, cfg, postings_dir)), ", ".join(list(places)[:3]), org_id)


def flagged(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Every flagged company, by name, with how many of its jobs are saved."""
    return conn.execute("SELECT b.*, g.name, (SELECT count(*) FROM opportunities o WHERE o.org_id = b.org_id) AS saved "
                        "FROM boards b JOIN organizations g ON g.id = b.org_id ORDER BY lower(g.name)").fetchall()


def refresh(conn: sqlite3.Connection, fetcher, *, cfg: dict, postings_dir: Path, older_than_hours: int = 0,
            profile: dict | None = None) -> int:
    """Look at every flagged company's board again; returns how many new jobs were saved."""
    before = (datetime.now() - timedelta(hours=older_than_hours)).isoformat(timespec="seconds")
    added = 0
    for b in flagged(conn):
        if not b["site"] or (older_than_hours and (b["checked_at"] or "") > before):
            continue
        try:
            jobs = jobs_on(b["site"], b["slug"], fetcher)
        except FetchError as e:
            conn.execute("UPDATE boards SET checked_at = ?, error = ? WHERE id = ?", (_now(), str(e), b["id"]))
            conn.commit()
            continue
        conn.execute("UPDATE boards SET checked_at = ?, error = NULL, open_jobs = ? WHERE id = ?", (_now(), len(jobs), b["id"]))
        conn.commit()
        new = _save(conn, b["name"], jobs, cfg, postings_dir)
        added += len(new)
        if b["first"] and new:
            _to_today(conn, new, profile or load_profile(), cfg)
    return added


def toggle_first(conn: sqlite3.Connection, board_id: int) -> None:
    """Put a company's jobs on top of Today and the Jobs list (a referral there), or stop doing so."""
    conn.execute("UPDATE boards SET first = 1 - first WHERE id = ?", (board_id,))
    conn.commit()


def daily(conn: sqlite3.Connection) -> None:
    """The app's background check: boards not looked at in the last 20 hours."""
    from ..config import ROOT, settings
    from .scout_fetch import Fetcher
    cfg = settings.get("scout", {})
    refresh(conn, Fetcher(), cfg=cfg, postings_dir=ROOT / cfg.get("postings_dir", "data/postings"), older_than_hours=20)


def unflag(conn: sqlite3.Connection, board_id: int) -> None:
    """Stop following a company. Jobs the board brought in go too, unless something was done with them."""
    b = conn.execute("SELECT org_id FROM boards WHERE id = ?", (board_id,)).fetchone()
    if b is None:
        return
    conn.execute("DELETE FROM boards WHERE id = ?", (board_id,))
    conn.commit()
    for r in conn.execute("SELECT id FROM opportunities WHERE org_id = ? AND source = ? AND status = 'new'",
                          (b["org_id"], SOURCE)).fetchall():
        try:
            conn.execute("DELETE FROM opportunities WHERE id = ?", (r["id"],))
            conn.commit()
        except sqlite3.IntegrityError:               # on Today, in the history, ...: it stays
            conn.rollback()
