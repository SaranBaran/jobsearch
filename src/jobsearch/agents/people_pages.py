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
_HEADS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_SKIP = {"script", "style", "nav", "noscript", "svg", "head", "footer"}
_BLOCK = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "tr", "td", "span"}
# Headings that look like names but are page sections.
_NOT_NAMES = {"team", "people", "members", "member", "contact", "alumni", "news", "research", "publications",
              "about", "lab", "group", "staff", "students", "faculty", "our", "current", "former", "home", "us",
              "projects", "join", "events", "director", "directors", "board", "advisors", "partners"}
# A personal profile link found inside a page we fetched (never fetched itself). Company/school links don't match.
LINKEDIN_IN = re.compile(r"^https?://([a-z]{2,3}\.)?linkedin\.com/in/[^/?#\s]+", re.IGNORECASE)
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
        self.deferred: list[str] = []    # profile links inside a name heading: they belong to that name
        self.h_depth = 0                 # inside any h1-h6
        self.headings: set[int] = set()  # indexes of blocks that are heading text (find_email ends a block there)
        self.mail_text: dict[int, str] = {}   # mail block index -> the link's own text ("Ada Lovelace")
        self.mail_at: int | None = None       # inside a mailto link: index of its mail block
        self.mail_buf: list[str] = []

    def _flush(self):
        text = " ".join("".join(self.buf).split())
        self.buf = []
        if text:
            kind = "name" if self.name_depth and _looks_like_name(text) else "text"
            self.blocks.append((kind, text))
            if self.h_depth:
                self.headings.add(len(self.blocks) - 1)
            for url in self.deferred:
                self.blocks.append(("linkedin", url))
            self.deferred = []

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
        if tag in _HEADS:
            self.h_depth += 1
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if href.lower().startswith("mailto:"):
                self._flush()
                self.blocks.append(("mail", href[7:].split("?")[0].strip()))
                self.mail_at, self.mail_buf = len(self.blocks) - 1, []
            else:
                m = LINKEDIN_IN.match(href.strip())
                if m:
                    url = m.group(0)         # no query string or fragment
                    if self.name_depth:
                        self.deferred.append(url)
                    else:
                        self._flush()
                        self.blocks.append(("linkedin", url))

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
        if tag in _HEADS:
            self.h_depth = max(0, self.h_depth - 1)
        if tag == "a" and self.mail_at is not None:
            self.mail_text[self.mail_at] = " ".join("".join(self.mail_buf).split())
            self.mail_at, self.mail_buf = None, []

    def handle_data(self, data):
        if not self.skip:
            self.buf.append(data)
            if self.mail_at is not None:
                self.mail_buf.append(data)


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
        elif kind == "linkedin":
            if not cur.linkedin_url:
                cur.linkedin_url = text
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


_ADDR = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_TITLE = re.compile(r"<(title|h1)[^>]*>(.*?)</\1>", re.IGNORECASE | re.DOTALL)


def _is_their_page(html: str, name: str) -> bool:
    """The page's <title> or <h1> is this person's name (optionally with a suffix like "- Home")."""
    from .people import same_person
    for _tag, inner in _TITLE.findall(html):
        text = " ".join(re.sub(r"<[^>]+>", " ", inner).split())
        for part in re.split(r"\s+[-|:\u2013\u2014]\s+|\s*[|:]\s*", text):
            if part and same_person(part, name):
                return True
    return False


_OTHER_NAME = re.compile(r"[A-Z][a-z]+(?:\s+[A-Z]\.?)?\s+[A-Z][a-z]+")   # "Ada Lovelace": a person-like name in text


def _names_someone_else(text: str, name: str) -> bool:
    """Does the text name a person other than `name`? The person's own name (and its variants) is not a crowd."""
    from .people import same_person
    words = name.split()
    if words:
        text = re.sub(r"(?<!\w)" + r"\s+".join(map(re.escape, words)) + r"(?!\w)", " ", text, flags=re.IGNORECASE)
    return any(not same_person(m.group(0), name) for m in _OTHER_NAME.finditer(text))


def _local_matches(addr: str, name: str, strict: bool = False) -> bool:
    """The address's local part names this person: their first or last name, or first initial + last name.
    strict (a block that also names someone else): the last name or initial + last name; a first name alone
    could be the other person's ("ada@" next to "Ada Lovelace" is not Ada Smith's)."""
    import unicodedata
    plain = lambda t: unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    words = [w for w in re.split(r"[\s.]+", plain(name)) if w]
    if len(words) < 2:
        return False
    first, last = words[0], words[-1]
    local = plain(addr.split("@")[0])
    if (len(last) >= 3 and last in local) or first[0] + last in local:
        return True
    return not strict and len(first) >= 3 and first in local


def _addresses(kind: str, text: str, name: str, prev_text: str, link_text: str = "") -> list[str]:
    """Valid addresses in a block that are safe to call this person's. A plain-text address in a block that also
    names someone else counts only if the address itself names this person (last name); same for a mailto
    right after text that names someone else, or whose own link text names someone else."""
    from .outreach import valid_email
    if kind == "mail":
        found = [text]
        crowded = _names_someone_else(prev_text, name) or _names_someone_else(link_text, name)
    elif kind == "text":
        found, crowded = _ADDR.findall(text), _names_someone_else(_ADDR.sub(" ", text), name)
    else:
        return []
    return [a.strip() for a in found if valid_email(a) and (not crowded or _local_matches(a, name, strict=True))]


def find_email(fetcher, urls: list[str], name: str) -> str | None:
    """An address for `name` from pages we already have a URL for. Never LinkedIn, never guessed.
    Counts only an address inside the block that follows the person's name on a multi-person page
    (the block ends at the next heading of any kind), or on a page whose title/heading is that person's name."""
    from .people import same_person
    from .scout_fetch import is_linkedin
    seen = set()
    for url in urls:
        url = (url or "").strip()
        if not re.match(r"^https?://", url, re.IGNORECASE) or is_linkedin(url) or url in seen:
            continue
        seen.add(url)
        try:
            html = fetcher.get_text(url)
        except Exception:                     # noqa: BLE001 - FetchError, Blocked, OSError: try the next URL
            continue
        p = _Blocks()
        p.feed(html)
        p._flush()
        own = None                            # None: name not seen as a heading on this page
        prev = ""
        for i, (kind, text) in enumerate(p.blocks):
            if kind == "name":
                own, prev = same_person(text, name), ""
                continue
            if i in p.headings:               # any other heading (Contact, Alumni...) ends the block
                own, prev = (False if own is not None else own), ""
                continue
            if own:
                got = _addresses(kind, text, name, prev, p.mail_text.get(i, ""))
                if got:
                    return got[0]
            if kind == "text":
                prev = text
        if own is None and _is_their_page(html, name):
            prev = ""
            for i, (kind, text) in enumerate(p.blocks):
                got = _addresses(kind, text, name, prev, p.mail_text.get(i, ""))
                if got:
                    return got[0]
                if kind == "text":
                    prev = text
    return None
