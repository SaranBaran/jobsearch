"""Watched program pages (labs, fellowships): shows what changed since the last check.

It never creates opportunities: program pages have no fixed format, so you read the change and
run `scout add` on what is worth adding. The list of pages lives in data/watch.yaml (personal).
"""
from __future__ import annotations

import difflib
import hashlib
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

from . import scout
from .scout_fetch import FetchError, html_to_text, is_linkedin, links

MAX_LINES = 30


def load_watch(path: Path) -> list[dict]:
    if not Path(path).exists():
        return []
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or []
    return [{"url": d["url"], "name": d.get("name") or d["url"]} for d in data if d.get("url")]


def add_watch(path: Path, url: str, name: str | None) -> None:
    if is_linkedin(url):
        raise ValueError("LinkedIn pages are never fetched (project rule).")
    pages = load_watch(path)
    if any(p["url"] == url for p in pages):
        return
    pages.append({"url": url, "name": name or url})
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(yaml.safe_dump(pages, sort_keys=False, allow_unicode=True), encoding="utf-8")


@dataclass
class WatchResult:
    url: str
    name: str
    first_run: bool = False
    changed: bool = False
    added_lines: list = field(default_factory=list)
    new_links: list = field(default_factory=list)
    error: str | None = None


def _snapshot(html: str, url: str) -> str:
    """Stored text: the page text, then its links (so new links can be told apart next time)."""
    ls = "\n".join(f"LINK {u} {t}" for u, t in links(html, url))
    return html_to_text(html) + "\n" + ls


def check_pages(conn: sqlite3.Connection, fetcher, pages: list[dict], keywords: list[str]) -> list[WatchResult]:
    out = []
    for pg in pages:
        url, name = pg["url"], pg.get("name") or pg["url"]
        res = WatchResult(url, name)
        try:
            html = fetcher.get_text(url)
        except FetchError as e:
            res.error = str(e)
            out.append(res)
            continue
        snap = _snapshot(html, url)
        h = hashlib.sha256(snap.encode()).hexdigest()
        row = conn.execute("SELECT last_hash, last_text FROM watch_pages WHERE url = ?", (url,)).fetchone()
        now = datetime.now().isoformat(timespec="seconds")
        if row is None:
            res.first_run = True
            conn.execute("INSERT INTO watch_pages (url, name, last_hash, last_text, checked_at) VALUES (?,?,?,?,?)",
                         (url, name, h, snap, now))
        else:
            if h != row["last_hash"]:
                res.changed = True
                old = (row["last_text"] or "").splitlines()
                added = [ln[1:] for ln in difflib.ndiff(old, snap.splitlines())
                         if ln.startswith("+ ") and ln[2:].strip()]
                added = [ln.strip() for ln in added]
                res.added_lines = [ln for ln in added if not ln.startswith("LINK ")][:MAX_LINES]
                old_links = {ln for ln in old if ln.startswith("LINK ")}
                for u, t in links(html, url):
                    if f"LINK {u} {t}" not in old_links and scout.hits(t, keywords):
                        res.new_links.append((u, t))
            conn.execute("UPDATE watch_pages SET last_hash = ?, last_text = ?, checked_at = ?, name = ? WHERE url = ?",
                         (h, snap, now, name, url))
        conn.commit()
        out.append(res)
    return out
