"""People finder source: OpenAlex (free scholarly API, no key). Finds authors of recent papers by topic or
by institution, and their affiliation history (country codes, used as warm-link evidence).

Requests go through scout_fetch.Fetcher (robots.txt, pacing, generic User-Agent). OpenAlex offers a faster
"polite pool" for requests that carry an email address; we never send one (nothing personal in requests).
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlencode

from .scout_fetch import Fetcher

API = "https://api.openalex.org"
# ISO country codes (OpenAlex) -> names the Scout's place lists know. A code missing here is outside Europe and
# North America, so it matches no location tier.
COUNTRY_NAMES = {
    "US": "United States", "CA": "Canada", "GB": "United Kingdom", "DE": "Germany", "FR": "France",
    "CH": "Switzerland", "NL": "Netherlands", "BE": "Belgium", "AT": "Austria", "IE": "Ireland", "DK": "Denmark",
    "SE": "Sweden", "NO": "Norway", "FI": "Finland", "LU": "Luxembourg", "ES": "Spain", "PT": "Portugal",
    "IT": "Italy", "PL": "Poland", "CZ": "Czech Republic", "HU": "Hungary", "GR": "Greece", "RO": "Romania",
    "BG": "Bulgaria", "EE": "Estonia", "LV": "Latvia", "LT": "Lithuania", "SI": "Slovenia", "HR": "Croatia",
    "RS": "Serbia", "SK": "Slovakia",
}


def country_name(code: str) -> str:
    code = (code or "").upper()
    # Not a bare code: "IN" (India) would read as Indiana in the Scout's "City, XX" US-state rule.
    return COUNTRY_NAMES.get(code) or (f"Other country ({code})" if code else "")
WORK_FIELDS = "id,title,doi,publication_year,authorships"


@dataclass
class Candidate:
    """A person found by a source, before they are stored in the pool."""
    name: str
    org: str
    role: str = ""
    email: str = ""
    bio: str = ""                 # text used for evidence and topic fit
    found_via: str = ""           # openalex | team_page | seed | manual
    found_url: str = ""           # page that confirms them
    openalex_id: str = ""
    countries: list[str] = field(default_factory=list)   # affiliation country codes (OpenAlex)
    paper_title: str = ""         # most recent work, verbatim (why-them evidence)
    paper_url: str = ""
    paper_year: int | None = None
    current_orgs: list[str] = field(default_factory=list)   # OpenAlex last known institutions
    current_countries: list[str] = field(default_factory=list)   # their country codes
    linkedin_url: str = ""        # linkedin.com/in link seen on a fetched page (never fetched itself)
    org_country: str = ""         # country code of the org they were found at (OpenAlex)


def clean_title(title: str) -> str:
    """Paper titles from OpenAlex can carry markup (<i>, <sub>, &amp;): plain text for the why-line."""
    t = html.unescape(re.sub(r"<[^>]+>", "", title or ""))
    return " ".join(t.split())


def _short_id(url_id: str) -> str:
    """'https://openalex.org/A123' -> 'A123'."""
    return (url_id or "").rstrip("/").rsplit("/", 1)[-1]


def _since(today: date | None, years: int) -> str:
    t = today or date.today()
    try:
        return t.replace(year=t.year - years).isoformat()
    except ValueError:                      # 29 February
        return t.replace(year=t.year - years, day=28).isoformat()


def _works(fetcher: Fetcher, filt: str, search: str | None, per_page: int) -> list[dict]:
    params = {"filter": filt, "sort": "publication_date:desc", "per-page": per_page, "select": WORK_FIELDS}
    if search:
        params["search"] = search
    return (fetcher.get_json(f"{API}/works?{urlencode(params)}") or {}).get("results", [])


def _candidates(works: list[dict], only_institution: str | None = None) -> list[Candidate]:
    """One Candidate per author with an institution (first time they appear: works are newest first)."""
    out: dict[str, Candidate] = {}
    for w in works:
        title = clean_title(w.get("title") or "")
        paper_url = w.get("doi") or w.get("id") or ""
        for a in w.get("authorships") or []:
            insts = a.get("institutions") or []
            if only_institution:
                insts = [i for i in insts if _short_id(i.get("id", "")) == only_institution]
            author = a.get("author") or {}
            aid = _short_id(author.get("id", ""))
            if not insts or not aid or aid in out or not author.get("display_name"):
                continue
            last = a.get("author_position") == "last"
            out[aid] = Candidate(
                name=author["display_name"].strip(), org=insts[0].get("display_name", "").strip(),
                role="Last author (likely PI)" if last else "Author", bio=title, found_via="openalex",
                found_url=f"https://openalex.org/{aid}", openalex_id=aid,
                countries=[i["country_code"] for i in insts if i.get("country_code")],
                paper_title=title, paper_url=paper_url, paper_year=w.get("publication_year"),
                org_country=(insts[0].get("country_code") or "").upper())
    return list(out.values())


def search_topic(fetcher: Fetcher, query: str, per_page: int = 25, years: int = 2,
                 today: date | None = None) -> list[Candidate]:
    """Authors of recent papers matching a topic query."""
    works = _works(fetcher, f"from_publication_date:{_since(today, years)}", query, per_page)
    return _candidates(works)


def search_institution(fetcher: Fetcher, name: str, per_page: int = 25, years: int = 2,
                       today: date | None = None) -> list[Candidate]:
    """Authors of recent papers at one institution (found by name)."""
    found = (fetcher.get_json(f"{API}/institutions?{urlencode({'search': name, 'per-page': 1})}") or {}).get("results", [])
    if not found:
        return []
    iid = _short_id(found[0]["id"])
    works = _works(fetcher, f"authorships.institutions.id:{iid},from_publication_date:{_since(today, years)}",
                   None, per_page)
    return _candidates(works, only_institution=iid)


def author_info(fetcher: Fetcher, openalex_id: str) -> dict:
    """{'countries': country codes of every institution in their history (unique, in order),
        'current': names of their last known institutions}."""
    d = fetcher.get_json(f"{API}/authors/{_short_id(openalex_id)}") or {}
    countries: list[str] = []
    for a in d.get("affiliations") or []:
        code = ((a.get("institution") or {}).get("country_code") or "").upper()
        if code and code not in countries:
            countries.append(code)
    last = d.get("last_known_institutions") or []
    current = [i.get("display_name", "") for i in last if i.get("display_name")]
    cur_codes = list(dict.fromkeys((i.get("country_code") or "").upper() for i in last if i.get("country_code")))
    return {"countries": countries, "current": current, "current_countries": cur_codes}


def institution_country(fetcher: Fetcher, name: str) -> str:
    """Country code of the OpenAlex institution named `name`, or '' when no result's name, acronym or
    alternative name matches it (a loose search hit is never trusted)."""
    from .people import org_matches          # local import: people imports this module
    d = fetcher.get_json(f"{API}/institutions?{urlencode({'search': name, 'per-page': 5})}") or {}
    for r in d.get("results") or []:
        names = [r.get("display_name") or ""] + list(r.get("display_name_acronyms") or []) \
            + list(r.get("display_name_alternatives") or [])
        if r.get("country_code") and any(org_matches(name, n) for n in names if n):
            return r["country_code"].upper()
    return ""


def affiliation_countries(fetcher: Fetcher, openalex_id: str) -> list[str]:
    return author_info(fetcher, openalex_id)["countries"]


def search_author(fetcher: Fetcher, name: str) -> list[dict]:
    """Authors matching a name, each {id, name, institutions: every past and current place,
    current: last known institutions only} (used to confirm leads: only `current` may confirm)."""
    d = fetcher.get_json(f"{API}/authors?{urlencode({'search': name, 'per-page': 5})}") or {}
    out = []
    for a in d.get("results") or []:
        current = [i.get("display_name", "") for i in a.get("last_known_institutions") or [] if i.get("display_name")]
        insts = [((x.get("institution") or {}).get("display_name") or "") for x in a.get("affiliations") or []]
        out.append({"id": _short_id(a.get("id", "")), "name": a.get("display_name", ""),
                    "institutions": [i for i in insts + current if i], "current": current})
    return out
