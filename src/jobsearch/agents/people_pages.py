"""People finder source: public team / people pages of labs and organizations.

A person on a team page is a heading (h2-h5) or bold text of 2-4 capitalized words, followed by their role,
an optional mailto: link and an optional bio. Emails come only from mailto: links, never guessed.
Pages are fetched through scout_fetch.Fetcher, which refuses LinkedIn and obeys robots.txt.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

from .people_openalex import Candidate
from .scout_fetch import Fetcher, html_to_text

_NAME_TAGS = {"h2", "h3", "h4", "h5", "strong", "b"}
_SKIP = {"script", "style", "nav", "noscript", "svg", "head", "footer"}
_BLOCK = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "tr", "td", "span"}
# Headings that look like names but are page sections.
_NOT_NAMES = {"team", "people", "members", "member", "contact", "alumni", "news", "research", "publications",
              "about", "lab", "group", "staff", "students", "faculty", "our", "current", "former", "home", "us",
              "projects", "join", "events", "director", "directors", "board", "advisors", "partners"}
_NAME_WORD = re.compile(r"^[A-Z][a-zA-Z'\-\u00C0-\u024F]*\.?$")


def _looks_like_name(text: str) -> bool:
    words = text.split()
    if not 2 <= len(words) <= 4:
        return False
    if any(w.lower().strip(".,") in _NOT_NAMES for w in words):
        return False
    return all(_NAME_WORD.match(w) for w in words)


class _Blocks(HTMLParser):
    """Flattens the page into a list of (kind, text) blocks: kind is 'name', 'text' or 'mail'."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[str, str]] = []
        self.buf: list[str] = []
        self.skip = 0
        self.name_depth = 0

    def _flush(self):
        text = " ".join("".join(self.buf).split())
        self.buf = []
        if text:
            kind = "name" if self.name_depth and _looks_like_name(text) else "text"
            self.blocks.append((kind, text))

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        if tag in _NAME_TAGS or tag in _BLOCK:
            self._flush()
        if tag in _NAME_TAGS:
            self.name_depth += 1
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if href.lower().startswith("mailto:"):
                self._flush()
                self.blocks.append(("mail", href[7:].split("?")[0].strip()))

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in _NAME_TAGS or tag in _BLOCK:
            self._flush()
        if tag in _NAME_TAGS:
            self.name_depth = max(0, self.name_depth - 1)

    def handle_data(self, data):
        if not self.skip:
            self.buf.append(data)


def parse_team_page(html: str, url: str, org: str) -> list[Candidate]:
    p = _Blocks()
    p.feed(html)
    p._flush()
    out: list[Candidate] = []
    cur: Candidate | None = None
    for kind, text in p.blocks:
        if kind == "name":
            cur = Candidate(name=text, org=org, found_via="team_page", found_url=url)
            out.append(cur)
        elif cur is None:
            continue
        elif kind == "mail":
            if not cur.email and "@" in text:
                cur.email = text
        elif not cur.role and len(text.split()) <= 12 and text.lower() not in ("email", "website", "cv"):
            cur.role = text
        elif len(text.split()) > 3:
            cur.bio = f"{cur.bio} {text}".strip()
    return out


def page_mentions(html: str, name: str) -> bool:
    """Is this name visible text on the page (case and spacing ignored, whole words)?"""
    text = " ".join(html_to_text(html).split()).lower()
    want = " ".join(name.split()).lower()
    return bool(want) and re.search(r"(?<!\w)" + re.escape(want) + r"(?!\w)", text) is not None


def fetch_team_page(fetcher: Fetcher, url: str, org: str) -> list[Candidate]:
    return parse_team_page(fetcher.get_text(url), url, org)
