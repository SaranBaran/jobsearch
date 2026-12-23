"""Public GitHub job lists as a Scout source (SimplifyJobs, speedyapply, vanshb03).

The idea of using these lists is adapted from github.com/pqthangv/AutoInternshipClaude (MIT).
Summer lists are filtered to research / AI-for-good / vision / robotics / NGO titles; long-term
lists are all kept ("any field is fine"). Rows are never dropped for their location.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import scout
from .scout_fetch import Blocked, FetchError, Posting, fetch_posting, normalize_url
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


def _title_matches(title: str, cfg: dict) -> bool:
    words = [w for ws in (cfg.get("tracks") or {}).values() for w in ws]
    words += list((cfg.get("signals") or {}).get("research", [])) + list((cfg.get("signals") or {}).get("ngo", []))
    return bool(scout.hits(title, words))


def import_lists(conn: sqlite3.Connection, fetcher, sources: list[dict], cfg: dict, *, days: int | None,
                 dry_run: bool, postings_dir: Path, fetch_limit: int = FETCH_LIMIT,
                 today: str | None = None) -> dict:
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
            if src.get("format") == "simplify_json":
                rows = parse_simplify_json(fetcher.get_json(src["url"]), lists)
            else:
                rows = parse_markdown_table(fetcher.get_text(src["url"]), lists)
        except (FetchError, ValueError, TypeError, KeyError) as e:
            report["failed"].append(name)
            stats["error"] = str(e)
            continue
        stats["rows"] = len(rows)
        for p in rows:
            if since and p.posted and date.fromisoformat(p.posted) < since:
                continue
            if lists == "summer" and not _title_matches(p.title, cfg):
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
            if not has_text and not failed_recently and fetched < fetch_limit and p.url:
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
