"""Public job lists as Scout sources: GitHub lists (SimplifyJobs, speedyapply, vanshb03, Jobdrop Europe),
ReliefWeb's jobs RSS and the 80,000 Hours job board.

The idea of using these lists is adapted from github.com/pqthangv/AutoInternshipClaude (MIT).
Summer lists are filtered to research / AI-for-good / vision / robotics / NGO titles; long-term
lists are all kept ("any field is fine"). Rows are never dropped for their location.
"""
from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin

from . import scout
from .scout_fetch import Blocked, FetchError, Posting, fetch_posting, html_to_text, is_linkedin, normalize_url
from .. import tracker

FETCH_LIMIT = 40          # posting pages fetched per run; later runs fill in the rest
RETRY_DAYS = 7            # a failed posting fetch is retried after this many days


def _iso(epoch) -> str | None:
    try:
        return datetime.fromtimestamp(int(epoch), tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def parse_simplify_json(data: list[dict], lists: str) -> list[Posting]:
    """SimplifyJobs / vanshb03 listings.json rows -> Postings (active and visible only)."""
    out = []
    for r in data:
        if not r.get("active") or not r.get("is_visible", True):
            continue
        if lists == "summer":
            terms = r.get("terms")
            season = r.get("season")
            if terms and "Summer 2027" not in terms:
                continue
            if season and season.lower() != "summer":
                continue
        out.append(Posting(
            org=(r.get("company_name") or "").strip(), title=(r.get("title") or "").strip(),
            location="; ".join(r.get("locations") or []), url=r.get("url") or "", source="list",
            lists_hint=lists, posted=_iso(r.get("date_posted")),
            sponsorship_hint=r.get("sponsorship") if r.get("sponsorship") not in (None, "", "Other") else None))
    return out


_TAG = re.compile(r"<[^>]+>")
_MDLINK = re.compile(r"\[([^\]]*)\]\(([^)]+)\)")
_HREF = re.compile(r"""href=["']([^"']+)["']""")


def _cell_text(cell: str) -> str:
    cell = _MDLINK.sub(lambda m: m.group(1), cell)
    cell = _TAG.sub("", cell)
    return " ".join(cell.replace("**", "").split())


def _cell_link(cell: str) -> str | None:
    m = _HREF.search(cell) or _MDLINK.search(cell)
    if not m:
        return None
    return m.group(1) if m.re is _HREF else m.group(2)


def parse_markdown_table(md: str, lists: str) -> list[Posting]:
    """Every table with Company and Position/Role columns. '↳' = same company as the row above;
    rows with no link or a lock (🔒) are closed and skipped."""
    out: list[Posting] = []
    cols: dict[str, int] | None = None
    last_company = ""
    for line in md.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            cols = None
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        low = [_cell_text(c).lower() for c in cells]
        if "company" in low and ({"position", "role"} & set(low)):
            cols = {name: i for i, name in enumerate(low)}
            continue
        if cols is None or set(s.replace("|", "").strip()) <= set("-: "):
            continue

        def get(*names):
            for n in names:
                if n in cols and cols[n] < len(cells):
                    return cells[cols[n]]
            return ""

        company = _cell_text(get("company"))
        if company in ("↳", ""):
            company = last_company
        last_company = company
        link_cell = get("posting", "application", "apply", "link")
        if "🔒" in link_cell or "🔒" in s:
            continue
        url = _cell_link(link_cell) or _cell_link(get("position", "role"))
        if not url:
            continue
        out.append(Posting(org=company, title=_cell_text(get("position", "role")),
                           location=_cell_text(get("location")), url=url, source="list", lists_hint=lists))
    return out


_TR = re.compile(r"<tr>(.*?)</tr>", re.S)
_TD = re.compile(r"<td>(.*?)</td>", re.S)
_TAG = re.compile(r"<[^>]+>")
# Emoji and flags Jobdrop puts around names: 🆕, 💼, 🎓, regional-indicator flags.
_DECOR = re.compile("[\U0001F100-\U0001F1FF\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]")


def _plain(cell: str) -> str:
    """Cell HTML -> text without tags, entities or decoration emoji."""
    return re.sub(r"\s+", " ", _DECOR.sub("", html.unescape(_TAG.sub(" ", cell)))).strip()


def parse_jobdrop_html(md: str, lists: str, today: date) -> list[Posting]:
    """Jobdrop's per-country file: an HTML table Company | Role | Location | Application | Age ("2d").
    A row whose Application cell has no link is closed and skipped."""
    out: list[Posting] = []
    for row in _TR.findall(md):
        cells = _TD.findall(row)
        if len(cells) < 5:
            continue                                   # header row (<th>) or odd row
        # The Apply link; Jobdrop's own promo link (jobdrop.email) is never a job.
        link = next((m for m in _HREF.finditer(cells[3]) if "jobdrop.email" not in m.group(1)), None)
        if not link:
            continue
        m = re.match(r"(\d+)d", _plain(cells[4]))
        posted = (today - timedelta(days=int(m.group(1)))).isoformat() if m else None
        out.append(Posting(org=_plain(cells[0]), title=_plain(cells[1]), location=_plain(cells[2]),
                           url=html.unescape(link.group(1)), source="list", lists_hint=lists, posted=posted))
    return out


_INTERN = re.compile(r"\bintern(ship)?s?\b", re.I)


def _feed_hint(title: str, internship: bool) -> str | None:
    """Internship -> summer. A title saying "summer" (e.g. a summer fellowship) is left to
    scout.classify_lists (None); everything else -> long."""
    if internship:
        return "summer"
    return None if re.search(r"\bsummer\b", title, re.I) else "long"


def _html_text(fragment: str) -> str:
    """HTML -> plain text, one line per block element."""
    t = re.sub(r"</(p|div|li|h\d)>|<br\s*/?>", "\n", fragment, flags=re.I)
    lines = (re.sub(r"[ \t]+", " ", ln).strip() for ln in html.unescape(_TAG.sub(" ", t)).splitlines())
    return "\n".join(ln for ln in lines if ln)


def parse_reliefweb_rss(xml_text: str) -> list[Posting]:
    """ReliefWeb jobs RSS (reliefweb.int/jobs/rss.xml?search=...). The description holds Country:,
    Organization:, Closing date: and the full posting. Empty or broken XML raises ValueError."""
    if not xml_text.strip():
        raise ValueError("empty answer (ReliefWeb sometimes answers 202 with no body; tried again next run)")
    try:
        channel = ET.fromstring(xml_text).find("channel")
    except ET.ParseError as e:
        raise ValueError(f"not RSS: {e}") from None
    if channel is None:
        raise ValueError("not RSS: no <channel>")
    out: list[Posting] = []
    for it in channel.findall("item"):
        title, url = (it.findtext("title") or "").strip(), (it.findtext("link") or "").strip()
        if not title or not url:
            continue
        text = _html_text(it.findtext("description") or "")

        def field(label):
            m = re.search(rf"^{label}:\s*(.+)$", text, re.M)
            return m.group(1).strip() if m else None

        deadline = posted = None
        if field("Closing date"):
            try:
                deadline = datetime.strptime(field("Closing date"), "%d %b %Y").date().isoformat()
            except ValueError:
                pass
        try:
            posted = datetime.strptime((it.findtext("pubDate") or "").strip(),
                                       "%a, %d %b %Y %H:%M:%S %z").date().isoformat()
        except ValueError:
            pass
        out.append(Posting(org=field("Organization") or (it.findtext("author") or "").strip(), title=title,
                           location=field("Country") or "", url=url, text=text, deadline=deadline,
                           source="list", posted=posted,
                           lists_hint=_feed_hint(title, bool(_INTERN.search(title)))))
    return out


def _k80_setting(page: str, key: str) -> str:
    m = re.search(rf'{key}\s*:\s*"([^"]+)"', page)
    if not m:
        raise ValueError(f"80,000 Hours page changed: search key not found ({key})")
    return m.group(1)


def fetch_80k(fetcher, page_url: str, query: dict) -> list[Posting]:
    """80,000 Hours job board. Its page loads jobs from a public search service (Algolia) with a read-only
    key printed in the page; we read the key from the page and ask the same service. Unofficial: if the
    page changes, this raises ValueError and the source is skipped for the run."""
    page = fetcher.get_text(page_url)
    app = _k80_setting(page, "algoliaApplicationId")
    key = _k80_setting(page, "algoliaApiKey")
    index = _k80_setting(page, "algoliaJobsIndex")
    url = (f"https://{app}-dsn.algolia.net/1/indexes/{index}/query"
           f"?x-algolia-application-id={app}&x-algolia-api-key={key}")
    body = {"query": "", "hitsPerPage": 1000, "facetFilters": query.get("facetFilters") or []}
    data = fetcher.get_json(url, method="POST", body=body)
    if not isinstance(data, dict):
        raise ValueError("80,000 Hours search changed: answer is not a JSON object")
    out: list[Posting] = []
    for h in data.get("hits") or []:
        if not isinstance(h, dict):
            continue
        title, link = (h.get("title") or "").strip(), (h.get("url_external") or "").strip()
        if not title or not link:
            continue
        out.append(Posting(org=(h.get("company_name") or "").strip(), title=title,
                           location=", ".join(h.get("card_locations") or []), url=link,
                           text=_html_text(h.get("description") or ""),
                           deadline=_iso(h.get("closes_at")), posted=_iso(h.get("posted_at")), source="list",
                           lists_hint=_feed_hint(title, "Internship" in (h.get("tags_role_type") or []))))
    return out


def parse_yc_jobs(page_html: str) -> list[Posting]:
    """Y Combinator job pages (/jobs/role/..., /internships). The page carries its data as HTML-escaped JSON in
    a data-page attribute. Unofficial: if the page changes, this raises ValueError and the source is skipped."""
    m = re.search(r'data-page="([^"]*)"', page_html)
    if not m:
        raise ValueError("YC page changed: no data-page attribute")
    try:
        jobs = json.loads(html.unescape(m.group(1)))["props"]["jobPostings"]
    except (ValueError, KeyError, TypeError):
        raise ValueError("YC page changed: no jobPostings in data-page")
    if not isinstance(jobs, list):
        raise ValueError("YC page changed: jobPostings is not a list")
    out: list[Posting] = []
    for j in jobs:
        if not isinstance(j, dict):
            continue
        title, path = (j.get("title") or "").strip(), (j.get("url") or "").strip()
        if not title or not path:
            continue
        exp = (j.get("minExperience") or "").strip()
        if "year" in exp:
            exp += " experience"                 # "6+ years experience": the form the Scout's years rule reads
        parts = [j.get("companyOneLiner"), ", ".join(j.get("skills") or []),
                 f"Minimum experience: {exp}" if exp else "", j.get("salaryRange")]
        visa = (j.get("visa") or "").strip()
        hint = f"Visa: {visa}" if visa else None
        if visa == "US citizen/visa only":
            hint += "; no visa sponsorship"      # wording the Scout's us_no_sponsor screen recognises
        out.append(Posting(org=(j.get("companyName") or "").strip(), title=title,
                           location=(j.get("location") or "").strip(),
                           url=urljoin("https://www.ycombinator.com", path),
                           text="\n".join(x for x in parts if x), source="list", sponsorship_hint=hint,
                           lists_hint="summer" if "Intern" in (j.get("type") or "") else "long"))
    return out


def fetch_arbeitnow(fetcher, url: str, src: dict, cfg: dict) -> list[Posting]:
    """Arbeitnow's free public job API (mostly Germany, newest first): jobs in src["place"] that can fit,
    from at most src["pages"] pages."""
    from .boards import fits
    out = []
    for page in range(1, int(src.get("pages", 1)) + 1):
        d = fetcher.get_json(f"{url}?page={page}")
        for j in d["data"]:
            lst = fits(j.get("title") or "", cfg)
            if lst and src["place"] in (j.get("location") or "").lower():
                out.append(Posting(org=(j.get("company_name") or "").strip(), title=j["title"].strip(), location=j["location"],
                                   text=html_to_text(html.unescape(j.get("description") or "")), url=j["url"],
                                   source="list", lists_hint=lst, posted=_iso(j.get("created_at"))))
        if not (d.get("links") or {}).get("next"):
            break
    return out


def keep_row(p: Posting, src: dict, cfg: dict, big_tech: list[str]) -> bool:
    """Which rows to save. Long-list rows: all. Summer rows: a track/research/NGO title, or a generic
    engineering title from a big_tech org or a source marked allow_generic."""
    if p.lists_hint != "summer":
        return True
    if scout.title_matches(p.title, cfg):
        return True
    if scout.job_kind(p.title, "", cfg) == "generic":
        return bool(src.get("allow_generic")) or scout.is_big_tech(p.org, {"big_tech": big_tech})
    return False


def import_lists(conn: sqlite3.Connection, fetcher, sources: list[dict], cfg: dict, *, days: int | None,
                 dry_run: bool, postings_dir: Path, fetch_limit: int = FETCH_LIMIT,
                 today: str | None = None, big_tech: list[str] = ()) -> dict:
    """Pull every source, keep the matching rows, save new ones (with posting text up to fetch_limit)."""
    since = None
    if days:
        since = (date.fromisoformat(today) if today else date.today()) - timedelta(days=days)
    report = {"per_source": {}, "failed": [], "sample": []}
    # Rows whose text fetch failed in the last week are not retried, so they can't use up the budget every run.
    now = datetime.now().isoformat(timespec="seconds")
    retry_after = (datetime.now() - timedelta(days=RETRY_DAYS)).isoformat(timespec="seconds")
    fetched = 0
    for src in sources:
        name, lists = src["name"], src.get("lists", "summer")
        stats = {"rows": 0, "kept": 0, "added": 0, "dupes": 0}
        report["per_source"][name] = stats
        try:
            fmt = src.get("format")
            if fmt == "simplify_json":
                rows = parse_simplify_json(fetcher.get_json(src["url"]), lists)
            elif fmt == "80k_algolia":
                rows = fetch_80k(fetcher, src["url"], src)
            elif fmt == "arbeitnow_api":
                rows = fetch_arbeitnow(fetcher, src["url"], src, cfg)
            elif fmt == "yc_jobs":
                rows = parse_yc_jobs(fetcher.get_text(src["url"]))
            elif fmt == "reliefweb_rss":
                rows = parse_reliefweb_rss(fetcher.get_text(src["url"]))
            elif fmt == "jobdrop_html":
                rows = parse_jobdrop_html(fetcher.get_text(src["url"]), lists,
                                          date.fromisoformat(today) if today else date.today())
            else:
                rows = parse_markdown_table(fetcher.get_text(src["url"]), lists)
        except (FetchError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as e:
            report["failed"].append(name)
            stats["error"] = str(e)
            continue
        stats["rows"] = len(rows)
        for p in rows:
            if since and p.posted and date.fromisoformat(p.posted) < since:
                continue
            if lists != "auto":
                p.lists_hint = lists
            if not keep_row(p, src, cfg, list(big_tech)):
                continue
            stats["kept"] += 1
            if len(report["sample"]) < 10:
                report["sample"].append(p)
            if dry_run:
                continue
            d = tracker.find_opportunity_dupes(conn, normalize_url(p.url) if p.url else None, None, None, None)
            old = d["hard"]
            has_text = old is not None and (old["posting_text"] or "").strip()
            failed_recently = old is not None and old["fetch_failed_at"] and old["fetch_failed_at"] >= retry_after
            failed = False
            # Feeds that carry the full posting (ReliefWeb, 80,000 Hours) need no page fetch.
            if not p.text.strip() and not has_text and not failed_recently and fetched < fetch_limit and p.url:
                try:
                    got = fetch_posting(p.url, fetcher)
                    fetched += 1
                    p.text, p.deadline = got.text, got.deadline or p.deadline
                except Blocked:
                    failed = True                  # refused before any request: uses no budget
                except FetchError:
                    fetched += 1
                    failed = True
            r = scout.save_posting(conn, p, postings_dir=postings_dir, cfg=cfg)
            if failed:
                tracker._set(conn, "opportunities", r.id, tracker.OPP_FIELDS, {"fetch_failed_at": now})
                conn.commit()
            if r.status in ("new", "possible_duplicate"):
                stats["added"] += 1
            else:
                stats["dupes"] += 1
    return report


def fetch_text_priority(conn: sqlite3.Connection, fetcher, profile: dict, cfg: dict, *, postings_dir: Path,
                        limit: int = FETCH_LIMIT) -> dict:
    """Fill in posting text for rows that have a link but no text, most promising first:
    summer before long, better location tier first (none last), target before generic,
    higher rule_score, then id. Same retry rule as import_lists (a failure waits RETRY_DAYS).
    Recomputes `kind` once the text is there."""
    geo = cfg.get("geo") or {}
    tiers = profile.get("location_tiers") or {}
    rows = conn.execute(
        "SELECT * FROM opportunities WHERE url IS NOT NULL AND url != '' "
        "AND coalesce(trim(posting_text), '') = '' AND status NOT IN ('rejected', 'offer')").fetchall()
    # LinkedIn links are never fetched; count them so the report can say so, but keep them out of the queue.
    linkedin = [r for r in rows if is_linkedin(r["url"])]
    rows = [r for r in rows if not is_linkedin(r["url"])]
    retry_after = (datetime.now() - timedelta(days=RETRY_DAYS)).isoformat(timespec="seconds")
    rep = {"fetched": 0, "failed": 0, "skipped_linkedin": len(linkedin), "blocked": 0}

    def key(r):
        summer = "summer" in (r["lists"] or "summer").split(",")
        tier = scout.location_tier(r["location"] or "", tiers.get("summer" if summer else "long") or [], geo)
        return (0 if summer else 1, tier if tier is not None else 99, 0 if r["kind"] == "target" else 1,
                -(r["rule_score"] or 0), r["id"])

    budget = limit
    for r in sorted(rows, key=key):
        if budget <= 0:
            break
        if r["fetch_failed_at"] and r["fetch_failed_at"] >= retry_after:
            continue
        failed = False
        try:
            got = fetch_posting(r["url"], fetcher)
            budget -= 1
        except Blocked:
            rep["blocked"] += 1                    # refused (robots.txt etc.) before any request: uses no budget
            continue
        except FetchError:
            budget -= 1
            failed = True
        if failed:
            rep["failed"] += 1
            tracker._set(conn, "opportunities", r["id"], tracker.OPP_FIELDS,
                         {"fetch_failed_at": datetime.now().isoformat(timespec="seconds")})
            conn.commit()
            continue
        fields = {"posting_text": got.text, "term": scout.detect_term(f"{r['title']}\n{got.text}"),
                  "kind": scout.job_kind(r["title"], got.text, cfg)}
        if got.deadline and not r["deadline"]:
            fields["deadline"] = got.deadline
        tracker._set(conn, "opportunities", r["id"], tracker.OPP_FIELDS, fields)
        conn.commit()
        org = conn.execute("SELECT name FROM organizations WHERE id = ?", (r["org_id"],)).fetchone()
        scout.write_posting_file(postings_dir, r["id"], Posting(org=org["name"] if org else "", title=r["title"], location=r["location"] or "",
                                                               url=r["url"], text=got.text))
        rep["fetched"] += 1
    return rep
