"""Scout fetcher: polite HTTP, HTML to text, and job-site (ATS) parsers.

The ATS-fetch idea is adapted from github.com/pqthangv/AutoInternshipClaude (MIT).

Rules this module enforces (CLAUDE.md rule 2 and the stage 5 design):
- linkedin.com is refused in code, before any network call.
- robots.txt is obeyed, one request at a time, at least `min_interval` seconds per host.
- Generic User-Agent, nothing personal in any request.
It only reads public pages. It never posts forms or applies to anything.
"""
from __future__ import annotations

import html as htmllib
import re
import time
import urllib.robotparser
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx

USER_AGENT = "jobsearch-scout/0.1 (personal job search tool)"
TIMEOUT = 20.0
# Query parameters that identify a job and must survive URL normalization.
KEEP_PARAMS = {"gh_jid", "jobid", "id"}


@dataclass
class Posting:
    org: str
    title: str
    location: str = ""
    text: str = ""
    url: str = ""
    ats: str | None = None
    external_id: str | None = None
    deadline: str | None = None
    source: str = "paste"
    lists_hint: str | None = None          # "summer" / "long" when a public list says so
    sponsorship_hint: str | None = None    # e.g. "U.S. Citizenship is Required" from a list
    posted: str | None = None


class FetchError(Exception):
    """Any failure to get a page: network, HTTP status, empty text."""


class Blocked(FetchError):
    """Refused on purpose: LinkedIn, or robots.txt disallows the path."""


# Shared platforms: every company's site on them counts as one host for pacing, and some need more time
# between requests (Workday answers HTTP 429 across tenants at 1 request per second).
SHARED_DOMAINS = ("myworkdayjobs.com", "myworkdaysite.com", "greenhouse.io", "lever.co", "ashbyhq.com",
                  "oraclecloud.com", "eightfold.ai", "icims.com", "smartrecruiters.com")
SLOW_DOMAINS = {"myworkdayjobs.com": 3.0, "myworkdaysite.com": 3.0}


def pace_key(host: str) -> str:
    host = (host or "").lower()
    for d in SHARED_DOMAINS:
        if host == d or host.endswith("." + d):
            return d
    return host


def is_linkedin(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host == "linkedin.com" or host.endswith(".linkedin.com") or host == "lnkd.in"


class Fetcher:
    """One shared client with per-host pacing and a robots.txt cache."""

    def __init__(self, client: httpx.Client | None = None, min_interval: float = 1.0,
                 sleep=time.sleep, clock=time.monotonic):
        self.client = client or httpx.Client(timeout=TIMEOUT, follow_redirects=False,
                                             headers={"User-Agent": USER_AGENT})
        self.min_interval, self.sleep, self.clock = min_interval, sleep, clock
        self._last: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    def _wait(self, host: str) -> None:
        key = pace_key(host)
        interval = SLOW_DOMAINS.get(key, self.min_interval)
        last = self._last.get(key)
        if last is not None:
            gap = interval - (self.clock() - last)
            if gap > 0:
                self.sleep(gap)
        self._last[key] = self.clock()

    def _raw(self, method: str, url: str, **kw) -> httpx.Response:
        host = urlsplit(url).hostname or ""
        self._wait(host)
        try:
            r = self.client.request(method, url, headers={"User-Agent": USER_AGENT}, **kw)
        except httpx.HTTPError as e:
            raise FetchError(f"could not reach {host}: {e.__class__.__name__}") from None
        return r

    def _allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            rp = None
            try:
                r = self._raw("GET", base + "/robots.txt")
                if r.status_code == 200:
                    rp = urllib.robotparser.RobotFileParser()
                    rp.parse(r.text.splitlines())
            except FetchError:
                rp = None          # no robots.txt reachable: treat as allowed
            self._robots[base] = rp
        rp = self._robots[base]
        return rp is None or rp.can_fetch(USER_AGENT, url)

    def _get(self, url: str, method: str = "GET", **kw) -> httpx.Response:
        if is_linkedin(url):
            raise Blocked("LinkedIn is never fetched (project rule); open it yourself in the browser.")
        if not self._allowed(url):
            raise Blocked(f"robots.txt of {urlsplit(url).hostname} disallows {urlsplit(url).path}")
        r = self._raw(method, url, follow_redirects=False, **kw)
        for _hop in range(5):                  # follow redirects by hand: each hop is checked again
            if r.status_code not in (301, 302, 303, 307, 308) or "location" not in r.headers:
                break
            nxt = urljoin(url, r.headers["location"])
            if is_linkedin(nxt):
                raise Blocked("the link redirects to LinkedIn, which is never fetched (project rule).")
            if not self._allowed(nxt):
                raise Blocked(f"robots.txt of {urlsplit(nxt).hostname} disallows {urlsplit(nxt).path}")
            url = nxt
            r = self._raw("GET" if r.status_code == 303 else method, url, follow_redirects=False, **kw)
        if r.status_code >= 400:
            raise FetchError(f"{urlsplit(url).hostname} answered HTTP {r.status_code}")
        return r

    def get_text(self, url: str) -> str:
        return self._get(url).text

    def get_json(self, url: str, method: str = "GET", body: dict | None = None):
        kw = {"json": body} if body is not None else {}
        r = self._get(url, method, **kw)
        try:
            return r.json()
        except ValueError:
            raise FetchError(f"{urlsplit(url).hostname} did not return JSON") from None


# ---------- HTML to text ----------

_SKIP = {"script", "style", "nav", "noscript", "svg", "head", "footer"}
_BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section",
          "article", "table", "header", "blockquote"}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self.skip += 1
        elif tag in _BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_text(html: str) -> str:
    """Plain text: scripts, styles, nav and footer dropped; block tags become line breaks."""
    if "&lt;" in html and "<" not in html.replace("&lt;", ""):
        html = htmllib.unescape(html)          # Greenhouse sends escaped HTML
    p = _Text()
    p.feed(html)
    lines = [re.sub(r"[ \t\r\f\v\xa0]+", " ", ln).strip() for ln in "".join(p.out).split("\n")]
    return "\n".join(ln for ln in lines if ln)


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.href, self.buf = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href, self.buf = dict(attrs).get("href"), []

    def handle_data(self, data):
        if self.href is not None:
            self.buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href is not None:
            self.links.append((self.href, " ".join("".join(self.buf).split())))
            self.href = None


def links(html: str, base: str) -> list[tuple[str, str]]:
    p = _Links()
    p.feed(html)
    return [(urljoin(base, h), t) for h, t in p.links if h and not h.startswith(("#", "mailto:", "javascript:"))]


def normalize_url(url: str) -> str:
    """Same job, same string: lowercase host, no www., no tracking params, no fragment or trailing slash."""
    s = urlsplit(url.strip())
    host = (s.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    q = [(k, v) for k, v in parse_qsl(s.query) if k.lower() in KEEP_PARAMS]
    path = s.path.rstrip("/")
    return urlunsplit((s.scheme.lower() or "https", host, path, urlencode(q), ""))


# ---------- ATS detection and parsing ----------

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def detect_ats(url: str):
    s = urlsplit(url)
    host, path = (s.hostname or "").lower(), s.path
    q = dict(parse_qsl(s.query))
    if host.endswith("greenhouse.io"):
        m = re.match(r"/([^/]+)/jobs/(\d+)", path)
        if m:
            return "greenhouse", {"board": m.group(1), "id": m.group(2)}
        if "gh_jid" in q and q.get("for"):
            return "greenhouse", {"board": q["for"], "id": q["gh_jid"]}
    if host == "jobs.lever.co":
        m = re.match(rf"/([^/]+)/({_UUID})", path)
        if m:
            return "lever", {"company": m.group(1), "id": m.group(2)}
    if host == "jobs.ashbyhq.com":
        m = re.match(rf"/([^/]+)/({_UUID})", path)
        if m:
            return "ashby", {"board": m.group(1), "id": m.group(2)}
    m = re.match(r"([^.]+)\.wd\d+\.myworkdayjobs\.com$", host)
    if m:
        pm = re.match(r"(?:/[a-z]{2}-[A-Z]{2})?/([^/]+)(/job/.+)$", path)
        if pm:
            return "workday", {"tenant": m.group(1), "site": pm.group(1), "path": pm.group(2), "host": host}
    return None


def _slug_name(slug: str) -> str:
    return " ".join(w.capitalize() for w in re.split(r"[-_]+", slug) if w)


def parse_greenhouse(d: dict) -> Posting:
    return Posting(org=d.get("company_name") or "", title=d.get("title", ""),
                   location=(d.get("location") or {}).get("name", ""),
                   text=html_to_text(d.get("content") or ""), url=d.get("absolute_url", ""),
                   ats="greenhouse", external_id=str(d.get("id")), deadline=d.get("application_deadline"),
                   source="ats")


def parse_lever(d: dict, company: str = "") -> Posting:
    cat = d.get("categories") or {}
    locs = cat.get("allLocations") or ([cat["location"]] if cat.get("location") else [])
    parts = [d.get("descriptionPlain") or html_to_text(d.get("description") or "")]
    for lst in d.get("lists") or []:
        parts.append(lst.get("text", ""))
        parts.append(html_to_text(lst.get("content", "")))
    parts.append(d.get("additionalPlain") or "")
    text = "\n".join(p.strip() for p in parts if p and p.strip())
    if cat.get("commitment"):
        text = f"{cat['commitment']}\n{text}"
    return Posting(org=_slug_name(company), title=d.get("text", ""), location="; ".join(locs),
                   text=text, url=d.get("hostedUrl", ""), ats="lever", external_id=d.get("id"), source="ats")


def parse_ashby(d: dict, job_id: str, board: str = "") -> Posting:
    for j in d.get("jobs") or []:
        if j.get("id") == job_id:
            locs = [j.get("location") or ""] + [x.get("location", "") for x in j.get("secondaryLocations") or []]
            text = j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml") or "")
            if j.get("employmentType"):
                text = f"{j['employmentType']}\n{text}"
            return Posting(org=_slug_name(board), title=j.get("title", ""),
                           location="; ".join(x for x in locs if x), text=text,
                           url=j.get("jobUrl", ""), ats="ashby", external_id=job_id, source="ats")
    raise FetchError(f"job {job_id} is not on the {board} Ashby board (closed?)")


def parse_workday(d: dict) -> Posting:
    i = d.get("jobPostingInfo") or {}
    locs = [i.get("location") or ""] + list(i.get("additionalLocations") or [])
    text = html_to_text(i.get("jobDescription") or "")
    if i.get("timeType"):
        text = f"{i['timeType']}\n{text}"
    return Posting(org=(d.get("hiringOrganization") or {}).get("name", ""), title=i.get("title", ""),
                   location="; ".join(x for x in locs if x), text=text, url=i.get("externalUrl", ""),
                   ats="workday", external_id=i.get("jobReqId") or i.get("id"), source="ats")


def fetch_posting(url: str, fetcher: Fetcher) -> Posting:
    """Posting text from a link: the site's public job JSON for known ATSs, else the page itself."""
    if is_linkedin(url):
        raise Blocked("LinkedIn is never fetched (project rule); paste the text with --text instead.")
    try:
        p = _fetch_posting(url, fetcher)
    except (AttributeError, TypeError, KeyError, IndexError):
        raise FetchError("the job site's answer had an unexpected shape; paste the text with --text") from None
    if not p.text.strip():
        raise FetchError("the page had no readable text; paste it with --text instead")
    return p


def _names(url: str, title: str) -> tuple[str, str]:
    """(company, job title) from a page's title, on the sites with the extension's Apply button; else ("", the title)."""
    u = urlsplit(url)
    host, path = (u.hostname or "").lower(), u.path.strip("/").split("/")
    if host == "jobs.smartrecruiters.com":                 # "Org A Vision Intern | SmartRecruiters", at /OrgA/123
        title = re.sub(r"\s*\| SmartRecruiters$", "", title)
        slug, words = re.sub(r"\d+$", "", re.sub(r"[\W_]", "", path[0].lower())), title.split()
        for n in range(1, len(words)):
            if re.sub(r"[\W_]", "", "".join(words[:n]).lower()) == slug:
                return " ".join(words[:n]), " ".join(words[n:])
        return _slug_name(path[0]), title
    if host.endswith("amazon.jobs") or host == "atoz.amazon":                       # "Vision Intern - Job ID: 123 | Amazon.jobs"
        return "Amazon", title.split(" - Job ID:")[0]
    if re.search(r"\.jobs\.personio\.(com|de)$", host):    # "Vision Intern | Jobs at Org A"
        name, _, org = title.partition(" | Jobs at")
        return org.strip() or _slug_name(host.split(".")[0]), name
    if host == "www.ycombinator.com" and " at " in title:  # "Vision Intern at Org A | Y Combinator"
        name, _, org = title.removesuffix(" | Y Combinator").rpartition(" at ")
        return org, name
    return "", title


def _fetch_posting(url: str, fetcher: Fetcher) -> Posting:
    hit = detect_ats(url)
    if hit:
        name, k = hit
        if name == "greenhouse":
            p = parse_greenhouse(fetcher.get_json(
                f"https://boards-api.greenhouse.io/v1/boards/{k['board']}/jobs/{k['id']}"))
            p.org = p.org or _slug_name(k["board"])
        elif name == "lever":
            p = parse_lever(fetcher.get_json(f"https://api.lever.co/v0/postings/{k['company']}/{k['id']}"),
                            company=k["company"])
        elif name == "ashby":
            p = parse_ashby(fetcher.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{k['board']}"),
                            k["id"], board=k["board"])
        else:
            p = parse_workday(fetcher.get_json(
                f"https://{k['host']}/wday/cxs/{k['tenant']}/{k['site']}{k['path']}"))
            p.org = p.org or _slug_name(k["tenant"])
            # jobReqIds are only unique inside one company's Workday site.
            p.external_id = f"{k['tenant']}/{p.external_id}" if p.external_id else None
        p.url = p.url or url
    else:
        page = fetcher.get_text(url)
        title = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
        org, name = _names(url, " ".join(htmllib.unescape(title.group(1)).split()) if title else "")
        p = Posting(org=org, title=name, text=html_to_text(page), url=url, source="paste")
    return p
