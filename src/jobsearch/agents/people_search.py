"""People search through the Tavily web-search API (rule 2 exception, owner decision 2026-12-28).

Runs only when you click "Search for people" on an applied job, or "Look up" (look_up). Three searches (team lead, people on the team,
Brown alumni), limited to linkedin.com results. The app reads Tavily's answer (title, link, snippet); it never
opens LinkedIn pages, never logs in, and nobody is added until you click "Use this person".
Free plan: 1,000 searches a month, so one click costs 2-3 of them. Key: macOS Keychain, service jobsearch-tavily.
"""
import json
import re
import subprocess
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass

from .. import keys
from ..config import ROOT
from .people import own_text, school_link, team_words
from .people_pages import LINKEDIN_IN

API = "https://api.tavily.com/search"
SERVICE = "jobsearch-tavily"
ADD_KEY = ("Add your Tavily key first: in the terminal run "
           "security add-generic-password -s jobsearch-tavily -a tavily -w   (then paste the key when asked)")
if keys.WINDOWS:
    ADD_KEY = "Add your Tavily key first: in the project folder run  .venv\\Scripts\\python.exe -m jobsearch.keys tavily"


class NoKey(Exception):
    pass


class SearchError(Exception):
    pass


@dataclass
class Hit:
    kind: str          # lead | team | alum
    name: str
    headline: str
    url: str
    snippet: str = ""      # the search API's short text about them (e.g. "senior at Brown University")


def get_key(run=subprocess.run) -> str:
    """The Tavily key from the Keychain. Captured, never printed; errors carry no secret."""
    key = keys.read(SERVICE, "tavily", run)
    if not key:
        raise NoKey(ADD_KEY)
    return key.strip()


def _post(url: str, body: str, headers: dict, timeout: int) -> dict:
    req = urllib.request.Request(url, data=body.encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        raise SearchError(f"Tavily said HTTP {e.code}" + (" (key not accepted)" if e.code == 401 else "")
                          + (" (monthly searches used up)" if e.code == 432 else "")) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise SearchError(f"search failed: {type(e).__name__}") from None


_SPLIT = re.compile(r"\s+[-–—|]\s+")


def parse_hit(r: dict, kind: str = "") -> Hit | None:
    """A linkedin.com/in result -> Hit. Title is usually "Name - Headline - Org | LinkedIn"."""
    url = (r.get("url") or "").strip()
    m = LINKEDIN_IN.match(url)
    if not m:
        return None
    title = re.sub(r"\s*[|\-–—]\s*LinkedIn\s*$", "", (r.get("title") or "").strip(), flags=re.IGNORECASE)
    parts = _SPLIT.split(title, maxsplit=1)
    name = parts[0].strip()
    if not name or name.lower() == "linkedin" or "://" in name or name.lower().startswith("www.") or len(name) > 60 or not re.search(r"[A-Za-z]", name):
        return None
    return Hit(kind, name, parts[1].strip() if len(parts) > 1 else "", m.group(0),
               re.sub(r"\s+", " ", f"{r.get('title') or ''} {r.get('content') or ''}").strip()[:1500])


def find_people(org: str, title: str, *, key_fn=get_key, http=_post, max_results: int = 8) -> list[Hit]:
    """Team lead, team and Brown-alumni searches for one org; hits that mention the org, no repeats."""
    key = key_fn()                                    # NoKey before any request
    team = team_words(title)
    queries = [("lead", f'"{org}" ' + (f'"{team}" ' if team else "") + "manager OR lead OR head OR director")]
    if team:
        queries.append(("team", f'"{org}" "{team}"'))
    queries.append(("alum", f'"{org}" "Brown University"'))
    return _search(org, queries, key, http, max_results)


def _search(org: str, queries: list[tuple[str, str]], key: str, http, max_results: int) -> list[Hit]:
    """One Tavily search per (kind, query); hits that mention the org, no repeats."""
    out, seen = [], set()
    for kind, q in queries:
        body = json.dumps({"query": q, "search_depth": "basic", "max_results": max_results,
                           "include_domains": ["linkedin.com"]})
        data = http(API, body, {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, 20)
        for r in data.get("results") or []:
            h = parse_hit(r, kind)
            if not h or h.url.lower() in seen:
                continue
            if org.lower() not in f"{r.get('title', '')} {r.get('content', '')}".lower():
                continue                              # someone at another company
            # "Camera Software Engineer - Lumen Optics" -> "Camera Software Engineer" (the org is known already)
            h.headline = re.sub(rf"(\s*[-–—|·@,]\s*|\s+at\s+){re.escape(org)}\b.*$", "", h.headline,
                                flags=re.IGNORECASE).strip(" -–—|·,")
            seen.add(h.url.lower())
            out.append(h)
    return out


def look_up(org: str, areas: list[str], *, key_fn=get_key, http=_post, max_results: int = 20) -> list[Hit]:
    """The Look up page's searches at one company or lab: people in the owner's areas, Brown alumni, recruiters."""
    key = key_fn()
    either = " OR ".join(f'"{a.rstrip("*")}"' for a in areas[:5])
    return _search(org, [("area", f'"{org}" ({either}) engineer OR researcher OR scientist'), ("alum", f'"{org}" "Brown University"'),
                         ("alum", f'Brown University alumni who work at "{org}"'), ("recruiter", f'"{org}" recruiter OR "talent acquisition" OR "university recruiting"')],
                   key, http, max_results)


def save_hits(conn, opportunity_id: int, hits: list[Hit], day: str) -> None:
    """Replace this job's stored hits with a fresh search."""
    conn.execute("DELETE FROM search_hits WHERE opportunity_id = ?", (opportunity_id,))
    for h in hits:
        conn.execute("""INSERT OR IGNORE INTO search_hits (opportunity_id, kind, name, headline, url, found_at, snippet)
                        VALUES (?, ?, ?, ?, ?, ?, ?)""", (opportunity_id, h.kind, h.name, h.headline, h.url, day,
                                                          h.snippet))
    conn.commit()


def hits_for(conn, opportunity_id: int) -> list:
    return conn.execute("SELECT * FROM search_hits WHERE opportunity_id = ? ORDER BY id", (opportunity_id,)).fetchall()


# ---------- why this person, and who first (built only from their search title and the posting: rule 3) ----------

_EXEC = re.compile(r"\b(ceo|cto|coo|cfo|chief|founder|co-founder|president)\b", re.IGNORECASE)
_MANAGER = re.compile(r"\b(vp|vice president|director|head|manager|lead|principal)\b", re.IGNORECASE)
_WORD = re.compile(r"[A-Za-z][A-Za-z+#-]{2,}")
_SKIP = {"and", "the", "for", "with", "ex", "engineer", "engineering", "senior", "staff", "process", "manager",
         "director", "head", "lead", "vp", "intern", "team", "company", "technology", "technologies", "module",
         "global", "operations", "business", "solutions", "products", "product", "innovation", "strategy"}


def _shared(headline: str, text: str) -> list[str]:
    """Words of their title that also appear in the job title or posting (case ignored), in title order."""
    low = text.lower()
    out = []
    for w in _WORD.findall(headline or ""):
        if w.lower() not in _SKIP and re.search(rf"\b{re.escape(w.lower())}\b", low) and w not in out:
            out.append(w)
    return out


def _brown(h: Hit) -> tuple[bool, str]:
    """(did they study at Brown, what to say about it), from their own profile text. That the alumni search returned them
    says nothing: a last name, a hospital or somebody else on the page also brings people up there."""
    link = school_link(own_text(f"{h.headline or ''} · {h.snippet}", h.name), "Brown University")
    return link == "studied", {"studied": "their profile says they studied at Brown University",
                               "named": "Brown University is on their profile, but it's not clear they studied there"}.get(link, "")


def why(h: Hit, org: str, title: str, posting: str) -> tuple[int, str]:
    """(rank, one sentence). Rank 0 same team, 1 manager in a matching area, 2 studied at Brown, 3 other, 4 executive."""
    job = title or "this role"
    team = team_words(title)
    head = h.headline or ""
    brown, tie = _brown(h)
    also = f"; {tie}." if tie else "."
    if team and team.lower() in head.lower():
        return 0, (f"Works on {team} at {org}, the same team as the {job} role" + also)
    shared = _shared(head, f"{title} {posting}")
    if brown and not _EXEC.search(head) and not (_MANAGER.search(head) and shared):
        return 2, f"A good person for a short chat{f' ({head})' if head else ''}; {tie}."
    if _EXEC.search(head):
        return 4, f"{head} of {org}: very senior, so write only if nobody closer to the team answers{also}"
    if _MANAGER.search(head) and shared:
        return 1, (f"Senior in {' '.join(shared[:2]).lower()} at {org} ({head}), so likely close to the people "
                   f"hiring for this role" + also)
    if shared:
        return 1 if h.kind == "team" else 3, f"Works in {' '.join(shared[:2]).lower()} at {org} ({head}){also}"
    return 3, f"Works at {org}" + (f" ({head})" if head else "") + f", outside this role's team{also}"


def _get(r, key: str) -> str:
    """A column from a stored row or a plain dict, "" when missing."""
    try:
        return r[key] or ""
    except (KeyError, IndexError):
        return ""


def _name_key(name: str) -> str:
    return re.sub(r"\s+", " ", name or "").strip().lower()


def suggestions(rows, org: str, title: str, posting: str) -> list[dict]:
    """Stored hits -> one entry per person (extra profile links kept), each with a why-sentence, best first."""
    merged: dict[str, dict] = {}
    for r in rows:
        k = _name_key(r["name"])
        if k in merged:
            if r["url"] not in (merged[k]["url"], *merged[k]["other_urls"]):
                merged[k]["other_urls"].append(r["url"])
            if not merged[k]["headline"] and r["headline"]:
                merged[k]["headline"] = r["headline"]
            if r["kind"] == "alum":
                merged[k]["kind"] = "alum"
            merged[k]["snippet"] = f"{merged[k]['snippet']} {_get(r, 'snippet')}".strip()
            continue
        merged[k] = {"kind": r["kind"], "name": r["name"], "headline": r["headline"] or "", "url": r["url"],
                     "other_urls": [], "snippet": _get(r, "snippet")}
    out = []
    for i, s in enumerate(merged.values()):
        s["rank"], s["why"] = why(Hit(s["kind"], s["name"], s["headline"], s["url"], s["snippet"]), org, title,
                                  posting)
        out.append((s["rank"], i, s))
    return [s for _, _, s in sorted(out, key=lambda t: (t[0], t[1]))]


RECRUITER = re.compile(r"\b(recruit(er|ing|ment)|talent|sourcer)\b", re.IGNORECASE)
_RUNS_IT = re.compile(rf"{_MANAGER.pattern}|\b(professor|principal investigator)\b", re.IGNORECASE)


def worth_knowing(hits: list[Hit], org: str, areas: list[str]) -> list[dict]:
    """People at a place, who to write to first: colleagues in the owner's areas and Brown alumni, then recruiters, then
    managers and professors, executives last. The why uses only their own search title and snippet (rule 3)."""
    out = []
    for i, h in enumerate(hits):
        head = h.headline or ""
        area = next((m.group(0).strip() for a in areas if (m := re.search(     # "research*" also finds "researcher"
            rf"\b{re.escape(a.rstrip('*'))}" + (r"\w*" if a.endswith("*") else r"\b"), head, re.IGNORECASE))), "")
        brown, tie = _brown(h)
        if _EXEC.search(head):
            rank, why_ = 6, "Very senior, so write only if nobody closer to the work answers"
        elif RECRUITER.search(head):
            rank, why_ = 3, f"Recruiter with {org} on their profile: good for asking about openings if they still work there"
        elif _RUNS_IT.search(head):
            rank, why_ = (4, f"Senior in {area}, so may decide who joins") if area else (5, "Senior there, area not clear")
        elif area:
            rank, why_ = (0 if brown else 1), f"Their headline says {area}, one of your areas"
        else:
            rank, why_ = (2, f"{org} is on their profile") if brown else (5, f"{org} is on their profile, area not clear")
        if brown:
            rank = min(rank, 4)
        why_ += f"; {tie}" if tie else ""
        out.append((rank, i, {"name": h.name, "headline": head, "url": h.url, "why": why_ + ".",
                              "recruiter": bool(RECRUITER.search(head))}))
    return [p for _, _, p in sorted(out, key=lambda t: t[:2])]


def save_lookup(conn, org_id: int, hits: list[Hit], day: str) -> None:
    conn.execute("INSERT INTO lookups (org_id, people_json, looked_at) VALUES (?, ?, ?) ON CONFLICT (org_id) DO UPDATE SET "
                 "people_json = excluded.people_json, looked_at = excluded.looked_at",
                 (org_id, json.dumps([asdict(h) for h in hits], ensure_ascii=False), day))
    conn.commit()


def lookup_hits(conn, org_id: int) -> list[Hit] | None:
    """The people of an earlier look-up, or None when the place was never looked up."""
    r = conn.execute("SELECT people_json FROM lookups WHERE org_id = ?", (org_id,)).fetchone()
    return [Hit(**h) for h in json.loads(r["people_json"])] if r else None


# ---------- what a company works on (for "I am interested in X, especially ..."; only on her click) ----------

def _grounded(phrase: str, text: str) -> bool:
    """Every longer word of the phrase is in the text (by its first five letters), so nothing is made up."""
    low = text.lower()
    return all(w[:5] in low for w in re.findall(r"[a-z0-9]{4,}", phrase.lower()))


def about_company(org: str, role: str, ask, *, key_fn=get_key, http=_post) -> tuple[str, str]:
    """(what the company works on, the page that says so), or ("", "") when nothing usable was found. ask(messages): the
    local model, which only picks words out of the search results. Never LinkedIn; one Tavily search."""
    key = key_fn()
    body = json.dumps({"query": f'"{org}" {role} what the organization works on'.replace("  ", " "), "search_depth": "basic",
                       "max_results": 5, "exclude_domains": ["linkedin.com"]})
    data = http(API, body, {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, 20)
    found = [(r.get("url") or "", f"{r.get('title') or ''}. {r.get('content') or ''}"[:1200]) for r in data.get("results") or []]
    found = [(u, t) for u, t in found if u.startswith("http") and org.lower() in t.lower()]
    if not found:
        return "", ""
    prompt = (ROOT / "prompts" / "company_interest.txt").read_text(encoding="utf-8")
    reply = ask([{"role": "system", "content": prompt},
                 {"role": "user", "content": f"Organization: {org}\n\n" + "\n\n".join("Result: " + t for _, t in found)}])
    m = re.search(r"^\W*(?:INTEREST:\s*)?(its\b.+)", reply or "", re.IGNORECASE | re.MULTILINE)
    phrase = m.group(1).strip().strip('."') if m else ""
    if not 3 <= len(phrase.split()) <= 18:
        return "", ""
    url = next((u for u, t in found if _grounded(phrase, t)), "")      # one page must say all of it
    return ("its" + phrase[3:], url) if url else ("", "")
