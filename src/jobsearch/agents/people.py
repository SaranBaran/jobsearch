"""People finder (stage 5b): a growing pool of people to contact, ranked, and a daily list of 5 + 1 recruiter.

What this module does, top to bottom:
  * scoring (pure): role tier from a title, warm-link evidence from text, org fit, the pick score;
  * pool: adding found people to `people` without touching your contacts' own data, discovery;
  * daily pick: today's list, skips with replacement, mark sent.

Rules it keeps (CLAUDE.md + spec docs/superpowers/specs/2026-12-24-people-finder-design.md):
  * nothing is ever sent; drafts come from agents/outreach.py, which runs tracker.can_contact() first;
  * LinkedIn is never fetched: only Google `site:linkedin.com/in` search links are built;
  * warm links need evidence (a quote and where it came from); they are never guessed from a name;
  * warm-link tags are screen labels for you and are never passed to the drafter.

Your topics, orgs and warm-link words are in data/people.yaml (gitignored);
config/people.example.yaml shows the format.
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from ..config import ROOT, settings
from . import scout

EXAMPLE = ROOT / "config" / "people.example.yaml"


def _cfg() -> dict:
    return settings.get("people", {})


# ---------------------------------------------------------------- config (data/people.yaml)


def load_config(path: Path | None = None) -> dict:
    """Your people-finder settings with every key present (missing ones get safe defaults)."""
    path = Path(path) if path else ROOT / _cfg().get("config", "data/people.yaml")
    if not path.exists():
        print(f"People config {path} not found; using the example (config/people.example.yaml).")
        path = EXAMPLE
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    w = raw.get("weights") or {}
    warm = {}
    for name, sig in (raw.get("warm") or {}).items():
        sig = sig or {}
        warm[str(name)] = {"weight": float(sig.get("weight", 0.0)),
                           "keywords": [str(k) for k in sig.get("keywords") or []],
                           "countries": [str(c).upper() for c in sig.get("countries") or []],
                           "manual_only": bool(sig.get("manual_only", False)),
                           # only for people working OUTSIDE `countries` (their current institution)
                           "abroad_only": bool(sig.get("abroad_only", False))}
    orgs = []
    for o in raw.get("orgs") or []:
        orgs.append({"name": str(o.get("name", "")).strip(),
                     "team_pages": [str(u) for u in o.get("team_pages") or []],
                     "openalex_name": str(o.get("openalex_name") or "").strip()})
    return {"topics": [str(t) for t in raw.get("topics") or []],
            "orgs": [o for o in orgs if o["name"]],
            "weights": {"role": float(w.get("role", 1.0)), "fit": float(w.get("fit", 1.0))},
            "warm": warm,
            "warm_cap": float(raw.get("warm_cap", 2.5)),
            # warm links count only for people whose work fits your topics at least this much
            "warm_min_fit": float(raw.get("warm_min_fit", 0.3)),
            "topic_words": [str(t) for t in raw.get("topic_words") or []],
            # orgs you can't work at (e.g. agencies that need citizenship or a clearance): never picked
            "exclude_orgs": [str(t) for t in raw.get("exclude_orgs") or []],
            "seed": str(ROOT / str(raw.get("seed") or "data/seed_chat.txt"))}


# ---------------------------------------------------------------- scoring (pure)


def role_tier(title: str, tiers: list[dict] | None = None, default: float | None = None) -> tuple[float, str]:
    """(value, tier name): can this person bring you in? Earlier tiers win; whole words only."""
    tiers = tiers if tiers is not None else _cfg().get("role_tiers", [])
    for t in tiers:
        if scout.hits(title or "", list(t.get("words", []))):
            return float(t["value"]), str(t["name"])
    return float(default if default is not None else _cfg().get("role_default", 0.2)), "other"


def find_evidence(text: str, url: str | None, countries: list[str], cfg: dict) -> list[dict]:
    """Warm-link evidence from someone's own page text and their OpenAlex affiliation countries.

    Keywords are whole phrases (a school, a university) matched in page text; a person's name alone never
    matches anything. Signals marked manual_only (set only by you, with `people tag`) never fire here."""
    out = []
    codes = {c.upper() for c in countries or []}
    for name, sig in cfg.get("warm", {}).items():
        if sig.get("manual_only"):
            continue
        found = scout.hits(text or "", sig.get("keywords", []))
        if found:
            out.append({"signal": name, "quote": scout._sentence(text, found[0]), "url": url, "source": "page"})
            continue
        hit = [c for c in sig.get("countries", []) if c in codes]
        if hit:
            out.append({"signal": name, "quote": f"affiliation in {hit[0]}", "url": url, "source": "openalex"})
    return out


def warm_signals(evidence: list[dict], cfg: dict) -> dict[str, float]:
    """{signal: weight} for every configured signal with at least one evidence entry.
    An abroad_only signal is dropped when the person's current institution is in that signal's countries
    (latest 'current_country' evidence); unknown location keeps it."""
    warm = cfg.get("warm", {})
    current = [e for e in evidence or [] if e.get("signal") == "current_country"]
    here = {c.strip().upper() for c in (current[-1].get("quote", "") if current else "").split(",") if c.strip()}
    out = {}
    for e in evidence or []:
        s = e.get("signal")
        if s not in warm or s in out:
            continue
        if warm[s].get("abroad_only") and here & set(warm[s].get("countries", [])):
            continue
        out[s] = warm[s]["weight"]
    return out


def org_fit(conn, org_id: int | None, text: str, scout_profile: dict, scout_cfg: dict,
            cfg: dict) -> tuple[float, dict]:
    """0-1. The org's best Scout posting score if it has any; else topic words + place tier."""
    if org_id:
        best = conn.execute("SELECT max(rule_score) AS s FROM opportunities WHERE org_id = ? AND rule_score IS NOT NULL",
                            (org_id,)).fetchone()["s"]
        if best is not None:
            return min(float(best) / 10.0, 1.0), {"from": "postings", "best_posting_score": best}
    track, n_track = scout.best_track(text or "", scout_profile, scout_cfg)
    n_topic = len(scout.hits(text or "", cfg.get("topic_words", [])))
    topic = min((n_track + n_topic) / 3.0, 1.0) * 0.7
    place_text = _place_text(conn, org_id)
    tiers = (scout_profile.get("location_tiers") or {}).get("summer", [])
    tier = scout.location_tier(place_text, tiers, scout_cfg.get("geo", {})) if place_text and tiers else None
    place = 0.3 * (1 - (tier - 1) / len(tiers)) if tier else 0.0
    return min(topic + place, 1.0), {"from": "topic", "track": track, "track_words": n_track,
                                     "topic_words": n_topic, "location_tier": tier}


def _place_text(conn, org_id: int | None) -> str:
    """'Org name, Country' for location tiers (a city in the name, like 'TU Berlin', counts), '' if no country."""
    if not org_id:
        return ""
    row = conn.execute("SELECT name, country FROM organizations WHERE id = ?", (org_id,)).fetchone()
    return f"{row['name']}, {row['country']}" if row and row["country"] else ""


def exclusion(conn, org_id: int | None, cfg: dict, scout_profile: dict, scout_cfg: dict) -> str | None:
    """Why nobody at this org is ever picked, or None: an org on your exclude list, or a known country
    outside every location tier of both lists."""
    if not org_id:
        return None
    row = conn.execute("SELECT name, country FROM organizations WHERE id = ?", (org_id,)).fetchone()
    if row and scout.hits(row["name"] or "", cfg.get("exclude_orgs", [])):
        return "org on your exclude list (needs citizenship or a clearance)"
    place = _place_text(conn, org_id)
    if place:
        geo = scout_cfg.get("geo", {})
        tiers = scout_profile.get("location_tiers") or {}
        if all(scout.location_tier(place, tiers.get(k, []), geo) is None for k in ("summer", "long")):
            return f"outside your locations ({row['country']})"
    return None


def pick_score(role: float, fit: float, warm: dict[str, float], cfg: dict) -> tuple[float, dict]:
    """weights.role * role + weights.fit * fit + warm links (summed, capped)."""
    w = cfg.get("weights", {"role": 1.0, "fit": 1.0})
    # Warm links lift only people whose work fits your topics.
    relevant = fit >= cfg.get("warm_min_fit", 0.0)
    warm_total = min(sum(warm.values()), cfg.get("warm_cap", 2.5)) if relevant else 0.0
    total = w.get("role", 1.0) * role + w.get("fit", 1.0) * fit + warm_total
    return round(total, 4), {"role": role, "fit": fit, "warm": warm_total,
                             "warm_signals": dict(warm) if relevant else {},
                             "warm_ignored_low_fit": [] if relevant else sorted(warm)}


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


# ---------------------------------------------------------------- pool: storing found people

from datetime import date  # noqa: E402  (kept next to the code that uses it)
import re  # noqa: E402

from .. import tracker  # noqa: E402
from .people_openalex import Candidate  # noqa: E402
from . import people_openalex as oa  # noqa: E402
from . import people_pages as pages  # noqa: E402
from .scout_fetch import FetchError  # noqa: E402


_HONORIFICS = {"dr", "prof", "professor", "mr", "mrs", "ms", "mx", "sir"}


def _norm_name(name: str) -> list[str]:
    """Lowercase name words without honorifics ("Dr.") or a nickname in parentheses."""
    name = re.sub(r"\([^)]*\)", " ", name or "")
    words = [w for w in re.sub(r"[^\w\s]", " ", name.lower()).split() if w]
    while words and words[0] in _HONORIFICS:
        words = words[1:]
    return words


def name_variants(name: str) -> list[list[str]]:
    """The name, plus the nickname form: 'Ana (Annie) Example' -> [ana example], [annie example]."""
    base = _norm_name(name)
    out = [base] if base else []
    nick = re.search(r"\(([^)]+)\)", name or "")
    if nick and base:
        n = _norm_name(nick.group(1))
        if n:
            out.append(n + base[1:])
    return out


def org_matches(a: str, b: str) -> bool:
    """Same org name, or one contains the other as whole words ("MIT" is not in "Smithsonian")."""
    x, y = " ".join(_norm_name(a)), " ".join(_norm_name(b))
    if not x or not y:
        return False
    return x == y or re.search(rf"(?<!\w){re.escape(x)}(?!\w)", y) is not None \
        or re.search(rf"(?<!\w){re.escape(y)}(?!\w)", x) is not None


def same_person(a: str, b: str) -> bool:
    """Same first and last name, middle names and initials ignored: 'Ada M. Lopez' == 'Ada Lopez';
    a first initial matches the full name: 'A. Lopez' ~ 'Ada Lopez'."""
    for x in name_variants(a):
        for y in name_variants(b):
            if x[-1] != y[-1]:
                continue
            fx, fy = x[0], y[0]
            if fx == fy or ((len(fx) == 1 or len(fy) == 1) and fx[0] == fy[0]):
                return True
    return False


def _find_existing(conn, c: Candidate, org_id: int | None):
    if c.openalex_id:
        row = conn.execute("SELECT * FROM people WHERE openalex_id = ?", (c.openalex_id,)).fetchone()
        if row:
            return row
    rows = conn.execute("SELECT * FROM people WHERE coalesce(org_id, 0) = coalesce(?, 0)", (org_id,)).fetchall()
    for r in rows:
        if same_person(r["name"], c.name):
            return r
    return None


def _evidence_for(c: Candidate, cfg: dict) -> list[dict]:
    # A paper title is about the work, not the person: for OpenAlex authors only affiliation countries count
    # as warm evidence (a title like "... heritage ..." must not tag every coauthor).
    # Same for seed leads: an old chat is not the person's own page.
    text = "" if c.found_via in ("openalex", "seed") else c.bio
    ev = find_evidence(text, c.found_url or None, c.countries, cfg)
    if c.paper_title:
        ev.append({"signal": "paper", "quote": c.paper_title, "url": c.paper_url or c.found_url, "source": "openalex",
                   "org": c.org, "year": c.paper_year})
    if c.current_countries:
        ev.append({"signal": "current_country", "quote": ",".join(c.current_countries), "url": c.found_url,
                   "source": "openalex"})
    if c.current_orgs and not any(org_matches(c.org, x) for x in c.current_orgs):
        ev.append({"signal": "affiliation", "quote": f"OpenAlex now lists: {', '.join(c.current_orgs)}",
                   "url": c.found_url, "source": "openalex"})
    return ev


def _merge_evidence(old_json: str | None, new: list[dict]) -> str:
    old = json.loads(old_json or "[]")
    seen = {(e.get("signal"), e.get("quote")) for e in old}
    for e in new:
        if (e.get("signal"), e.get("quote")) not in seen:
            old.append(e)
            seen.add((e.get("signal"), e.get("quote")))
    return dumps(old)


def add_candidate(conn, c: Candidate, cfg: dict, *, pool: str = "ready", scout_profile: dict | None = None,
                  scout_cfg: dict | None = None, moved: bool = False) -> tuple[int, bool]:
    """Store a found person. Returns (person_id, created).

    An existing row only gets its EMPTY fields filled and new evidence appended. Your contacts' status,
    notes, visibility and pool state are never changed. A 'lead' found again by a confirming source
    (pool='ready') becomes ready."""
    org_row = conn.execute("SELECT id FROM organizations WHERE lower(name) = lower(?)", (c.org.strip(),)).fetchone()
    if org_row:
        org_id = org_row["id"]
    elif c.org.strip():
        org_id = tracker.get_or_create_org(conn, c.org, in_tracker=0)    # new org: hidden until picked
    else:
        org_id = None
    if org_id and c.org_country:
        # Country from OpenAlex, only for orgs the app found (never overwrites your own orgs' data).
        conn.execute("UPDATE organizations SET country = ? WHERE id = ? AND in_tracker = 0 AND coalesce(country, '') = ''",
                     (oa.country_name(c.org_country), org_id))
    ev = _evidence_for(c, cfg)
    row = _find_existing(conn, c, org_id)
    if row:
        fill = {k: v for k, v in (("email", c.email), ("role", c.role), ("found_url", c.found_url),
                                  ("openalex_id", c.openalex_id)) if v and not row[k]}
        if c.found_via == "seed" and row["pool"] is None:
            fill = {}                  # unverified chat text never goes into one of your contacts
        if moved and row["pool"] == "ready" and row["in_tracker"] == 0:
            fill["pool"] = "lead"      # an app-found person who moved waits for your confirmation
        if row["pool"] is not None and row["in_tracker"] == 0 and c.bio and not row["pasted_text"]:
            fill["pasted_text"] = c.bio
        if row["pool"] == "lead" and pool == "ready":
            fill["pool"] = "ready"
            fill["found_url"] = c.found_url or row["found_url"]
        fill["evidence_json"] = _merge_evidence(row["evidence_json"], ev)
        tracker._set(conn, "people", row["id"], tracker.PERSON_FIELDS, fill)
        pid, created = row["id"], False
    else:
        cur = conn.execute("INSERT INTO people (name, org_id) VALUES (?, ?)", (c.name.strip(), org_id))
        pid, created = cur.lastrowid, True
        tracker._set(conn, "people", pid, tracker.PERSON_FIELDS, {
            "role": c.role or None, "email": c.email or None, "pasted_text": c.bio or None,
            "pool": pool, "in_tracker": 0, "found_via": c.found_via or None, "found_url": c.found_url or None,
            "openalex_id": c.openalex_id or None, "evidence_json": dumps(ev)})
    conn.commit()
    rescore(conn, pid, cfg, scout_profile, scout_cfg)
    return pid, created


def _scout_defaults(scout_profile, scout_cfg):
    if scout_profile is None:
        from .scout_profile import load_profile
        scout_profile = load_profile()
    if scout_cfg is None:
        scout_cfg = settings.get("scout", {})
    return scout_profile, scout_cfg


def backfill_countries(conn, fetcher, cfg: dict, *, scout_profile: dict | None = None,
                       scout_cfg: dict | None = None) -> dict:
    """One-time fix for orgs the app found before it saved countries: look each one up on OpenAlex
    (institutions search, name must match), save the country, rescore its people so the location
    filter applies. Only app-found orgs (in_tracker = 0) with no country and people in the pool."""
    rows = conn.execute("""SELECT DISTINCT o.id, o.name FROM organizations o JOIN people p ON p.org_id = o.id
                           WHERE o.in_tracker = 0 AND coalesce(o.country, '') = ''
                             AND p.pool IS NOT NULL ORDER BY o.name""").fetchall()
    rep = {"filled": 0, "unknown": [], "failed": []}
    for r in rows:
        try:
            code = oa.institution_country(fetcher, r["name"])
        except FetchError as e:
            rep["failed"].append((r["name"], str(e)))
            continue
        if not code:
            rep["unknown"].append(r["name"])
            continue
        conn.execute("UPDATE organizations SET country = ? WHERE id = ?", (oa.country_name(code), r["id"]))
        rep["filled"] += 1
        for p in conn.execute("SELECT id FROM people WHERE org_id = ?", (r["id"],)).fetchall():
            rescore(conn, p["id"], cfg, scout_profile, scout_cfg)
    conn.commit()
    return rep


def rescore(conn, person_id: int, cfg: dict, scout_profile: dict | None = None,
            scout_cfg: dict | None = None) -> float:
    """Recompute and store pick_score / pick_parts for one person. Returns the score."""
    scout_profile, scout_cfg = _scout_defaults(scout_profile, scout_cfg)
    p = conn.execute("""SELECT p.*, o.name AS org_name, o.type AS org_type, o.notes AS org_notes
                        FROM people p LEFT JOIN organizations o ON o.id = p.org_id WHERE p.id = ?""",
                     (person_id,)).fetchone()
    evidence = json.loads(p["evidence_json"] or "[]")
    role, tier = role_tier(p["role"] or "")
    text = " ".join(x or "" for x in (p["role"], p["pasted_text"], p["notes"], p["org_name"], p["org_type"],
                                      p["org_notes"], " ".join(e.get("quote", "") for e in evidence
                                                               if e.get("signal") == "paper")))
    fit, fit_parts = org_fit(conn, p["org_id"], text, scout_profile, scout_cfg, cfg)
    warm = warm_signals(evidence, cfg)
    if p["pool"] is None and "contact" in cfg.get("warm", {}):
        warm["contact"] = cfg["warm"]["contact"]["weight"]          # already one of your contacts
    score, parts = pick_score(role, fit, warm, cfg)
    parts.update({"role_tier": tier, "fit_parts": fit_parts})
    why_not = exclusion(conn, p["org_id"], cfg, scout_profile, scout_cfg)
    if why_not:
        score, parts["excluded"] = 0.0, why_not
    conn.execute("UPDATE people SET pick_score = ?, pick_parts = ? WHERE id = ?", (score, dumps(parts), person_id))
    conn.commit()
    return score


def tag(conn, person_id: int, signal: str, note: str | None, cfg: dict) -> None:
    """You know a warm link yourself (no web page says it): stored as evidence from you."""
    if signal not in cfg.get("warm", {}):
        raise ValueError(f"unknown signal {signal!r}; use one of: {', '.join(cfg.get('warm', {}))}")
    row = conn.execute("SELECT evidence_json FROM people WHERE id = ?", (person_id,)).fetchone()
    if not row:
        raise ValueError(f"no person with id {person_id}")
    ev = json.loads(row["evidence_json"] or "[]")
    ev.append({"signal": signal, "quote": note or "", "url": None, "source": "candidate"})
    conn.execute("UPDATE people SET evidence_json = ? WHERE id = ?", (dumps(ev), person_id))
    conn.commit()


def add_recruiter(conn, name: str, org: str, url: str, cfg: dict) -> int:
    """A recruiter you found yourself (from the search links). Ready to be picked."""
    pid, _ = add_candidate(conn, Candidate(name=name, org=org, role="Recruiter", found_via="manual", found_url=url),
                           cfg)
    tracker._set(conn, "people", pid, tracker.PERSON_FIELDS, {"is_recruiter": 1, "profile_url": url})
    conn.commit()
    return pid


def dismiss(conn, person_id: int) -> None:
    conn.execute("UPDATE people SET pool = 'dismissed' WHERE id = ?", (person_id,))
    conn.commit()


def confirm(conn, person_id: int, url: str) -> None:
    """You checked a lead yourself: it becomes ready, with the page that confirms it."""
    conn.execute("UPDATE people SET pool = 'ready', found_url = ? WHERE id = ?", (url, person_id))
    conn.commit()


# ---------------------------------------------------------------- discovery


def _confirm_leads(conn, fetcher, cfg: dict, pages_html: dict[str, tuple[str, str]], use_openalex: bool) -> int:
    """Leads become ready when a real page ties their name to their org.
    pages_html: {url: (org name, html)} of team pages fetched this run."""
    n = 0
    leads = conn.execute("""SELECT p.id, p.name, o.name AS org FROM people p
                            LEFT JOIN organizations o ON o.id = p.org_id WHERE p.pool = 'lead'""").fetchall()
    for lead in leads:
        forms = [" ".join(v) for v in name_variants(lead["name"])]
        url = next((u for u, (org, html) in pages_html.items()
                    if lead["org"] and org.lower() == lead["org"].lower()
                    and any(pages.page_mentions(html, f) for f in forms)), None)
        if not url and use_openalex and lead["org"]:
            try:
                for a in oa.search_author(fetcher, lead["name"]):
                    if same_person(a["name"], lead["name"]) and any(
                            org_matches(lead["org"], i) for i in a.get("current", [])):   # a past job never confirms
                        url = f"https://openalex.org/{a['id']}"
                        break
            except FetchError:
                url = None
        if url:
            confirm(conn, lead["id"], url)
            n += 1
    return n


def discover(conn, fetcher, cfg: dict, *, sources: set[str], limit: int | None = None,
             today: date | None = None, scout_profile: dict | None = None, scout_cfg: dict | None = None,
             chat_fn=None) -> dict:
    """Add people from the chosen sources. A failing source is reported and skipped, never fatal."""
    scout_profile, scout_cfg = _scout_defaults(scout_profile, scout_cfg)
    rep = {"added": 0, "updated": 0, "failed": [], "leads_confirmed": 0}
    leads_before = {r[0] for r in conn.execute("SELECT id FROM people WHERE pool = 'lead'")}

    def store(c: Candidate):
        _, created = add_candidate(conn, c, cfg, scout_profile=scout_profile, scout_cfg=scout_cfg)
        rep["added" if created else "updated"] += 1

    if "seed" in sources:
        from . import people_seed
        path = Path(cfg.get("seed") or ROOT / "data" / "seed_chat.txt")
        if not path.exists():
            rep["failed"].append(("seed", str(path), "file not found: paste your old chat there"))
        else:
            for c in people_seed.extract_leads(path.read_text(encoding="utf-8"), chat_fn=chat_fn):
                _, created = add_candidate(conn, c, cfg, pool="lead", scout_profile=scout_profile,
                                           scout_cfg=scout_cfg)
                rep["added" if created else "updated"] += 1

    if "openalex" in sources:
        found: list[Candidate] = []
        for q in cfg.get("topics", []):
            try:
                found += oa.search_topic(fetcher, q, today=today)
            except FetchError as e:
                rep["failed"].append(("openalex", q, str(e)))
        for o in cfg.get("orgs", []):
            if o.get("openalex_name"):
                try:
                    found += oa.search_institution(fetcher, o["openalex_name"], today=today)
                except FetchError as e:
                    rep["failed"].append(("openalex", o["openalex_name"], str(e)))
        # The same lab under one name: OpenAlex institution names you configured become your org name.
        alias = {o["openalex_name"].lower(): o["name"] for o in cfg.get("orgs", []) if o.get("openalex_name")}
        institution = {}                      # the OpenAlex name, kept for the affiliation check
        for c in found:
            institution[id(c)] = c.org
            c.org = alias.get(c.org.lower(), c.org)
        # Affiliation history costs one request per author: only for the likeliest PIs.
        found.sort(key=lambda c: -role_tier(c.role)[0])
        for i, c in enumerate(found):
            if i < (limit or 40) and c.openalex_id:
                try:
                    info = oa.author_info(fetcher, c.openalex_id)
                    c.countries = list(dict.fromkeys(c.countries + info["countries"]))
                    c.current_orgs = info["current"]
                    c.current_countries = info["current_countries"]
                except FetchError as e:
                    rep["failed"].append(("openalex", c.openalex_id, str(e)))
            # Double-check the org: an author OpenAlex now lists elsewhere waits as a lead until you confirm.
            moved = c.current_orgs and not any(org_matches(c.org, x) or org_matches(institution[id(c)], x)
                                               for x in c.current_orgs)
            if moved:
                _, created = add_candidate(conn, c, cfg, pool="lead", scout_profile=scout_profile, scout_cfg=scout_cfg,
                                           moved=True)
                rep["added" if created else "updated"] += 1
            else:
                store(c)

    fetched: dict[str, tuple[str, str]] = {}
    if "teams" in sources:
        for o in cfg.get("orgs", []):
            for url in o.get("team_pages", []):
                try:
                    html = fetcher.get_text(url)
                except FetchError as e:
                    rep["failed"].append(("teams", url, str(e)))
                    continue
                fetched[url] = (o["name"], html)
                for c in pages.parse_team_page(html, url, o["name"]):
                    # A lead named on its own org's team page is confirmed by this very page.
                    store(c)

    if "contacts" in sources:
        for r in conn.execute("SELECT id FROM people WHERE pool IS NULL AND status = 'new'").fetchall():
            rescore(conn, r["id"], cfg, scout_profile, scout_cfg)
            rep["updated"] += 1

    if sources & {"openalex", "teams"}:
        _confirm_leads(conn, fetcher, cfg, fetched, "openalex" in sources)
    # Leads confirmed this run: by a team page while storing, or by the confirmation pass.
    ready_now = {r[0] for r in conn.execute("SELECT id FROM people WHERE pool = 'ready'")}
    rep["leads_confirmed"] = len(leads_before & ready_now)
    return rep


# ---------------------------------------------------------------- search links (built, never fetched)

from urllib.parse import quote_plus  # noqa: E402

GOOGLE = "https://www.google.com/search?q="


def linkedin_search_url(name: str, org: str) -> str:
    """A Google search for their LinkedIn profile. You open it; the app never visits LinkedIn."""
    q = f'site:linkedin.com/in "{name}"' + (f' "{org}"' if org else "")
    return GOOGLE + quote_plus(q)


def recruiter_search_urls(org: str) -> list[str]:
    return [GOOGLE + quote_plus(f'site:linkedin.com/in ("university recruiter" OR "campus recruiter") "{org}"'),
            GOOGLE + quote_plus(f'site:linkedin.com/in ("talent acquisition" OR "recruiter") "{org}"')]


# ---------------------------------------------------------------- daily list: 5 people + 1 recruiter

from datetime import timedelta  # noqa: E402

RECRUITER_SLOT = 6


def _today_rows(conn, day: str) -> list:
    """Current row of each slot for a day (a skipped pick's replacement is the newer row)."""
    return conn.execute("""SELECT * FROM daily_picks WHERE id IN
                             (SELECT max(id) FROM daily_picks WHERE date = ? GROUP BY slot)
                           ORDER BY slot""", (day,)).fetchall()


def _expire(conn, today: date) -> None:
    cutoff = (today - timedelta(days=int(_cfg().get("open_pick_days", 7)))).isoformat()
    conn.execute("UPDATE daily_picks SET status = 'expired' WHERE status = 'open' AND date <= ?", (cutoff,))
    conn.commit()


def _org_held(conn, org_id: int) -> bool:
    """An unsent pick of a person or recruiter holds its org (a "find a recruiter" task does not)."""
    return conn.execute("""SELECT 1 FROM daily_picks WHERE org_id = ? AND status = 'open'
                           AND kind IN ('person', 'recruiter')""", (org_id,)).fetchone() is not None


def open_earlier(conn, today: date) -> list:
    """Unsent picks from earlier days that have not expired yet (still waiting for Sent / skip)."""
    since = (today - timedelta(days=int(_cfg().get("open_pick_days", 7)))).isoformat()
    return conn.execute("""SELECT * FROM daily_picks WHERE status = 'open' AND kind IN ('person', 'recruiter')
                           AND date < ? AND date > ? ORDER BY date, slot""", (today.isoformat(), since)).fetchall()


def next_person(conn, cfg: dict, today: date, used_orgs: set, recruiter: bool = False):
    """Best eligible person, or None. Eligible: ready pool person or unmessaged contact, not dismissed, no open
    pick, not skipped/expired in the last not_now_days, org not used today and not holding an open pick,
    and tracker.can_contact() allows it (your 14-day org pacing)."""
    cutoff = (today - timedelta(days=int(_cfg().get("not_now_days", 30)))).isoformat()
    rows = conn.execute(
        """SELECT p.* FROM people p
           WHERE (p.pool = 'ready' OR p.pool IS NULL) AND p.status IN ('new', 'drafted') AND p.is_recruiter = ?
             AND NOT EXISTS (SELECT 1 FROM daily_picks d WHERE d.person_id = p.id
                             AND (d.status IN ('open', 'never', 'sent')
                                  OR (d.status IN ('not_now', 'expired') AND d.date > ?)))
           ORDER BY coalesce(p.pick_score, 0) DESC, p.id""", (1 if recruiter else 0, cutoff)).fetchall()
    for p in rows:
        org = p["org_id"]
        if "excluded" in json.loads(p["pick_parts"] or "{}"):
            continue                                   # outside your locations, or an org you can't work at
        if org and org in used_orgs:
            continue
        if org and _org_held(conn, org):
            continue
        if not tracker.can_contact(conn, org, p["id"], today).ok:
            continue
        return p
    return None


def next_recruiter(conn, cfg: dict, today: date, used_orgs: set):
    return next_person(conn, cfg, today, used_orgs, recruiter=True)


def _best_org_for_recruiter(conn, today: date, used_orgs: set):
    """Org for the "find a recruiter" task: the org of the best-scoring ready person or unmessaged contact
    that passes the org rules (not used today, no open pick, pacing)."""
    rows = conn.execute("""SELECT org_id, max(coalesce(pick_score, 0)) AS s FROM people
                           WHERE (pool = 'ready' OR (pool IS NULL AND status IN ('new', 'drafted')))
                             AND org_id IS NOT NULL AND coalesce(pick_score, 0) > 0
                             AND coalesce(pick_parts, '') NOT LIKE '%"excluded"%'
                           GROUP BY org_id ORDER BY s DESC""").fetchall()
    for r in rows:
        org = r["org_id"]
        if org in used_orgs:
            continue
        if _org_held(conn, org):
            continue
        if tracker.can_contact(conn, org, None, today).ok:
            return org
    return None


def tags(person) -> list[str]:
    """Labels for your screen only: role tier + warm links (never passed to the drafter)."""
    parts = json.loads(person["pick_parts"] or "{}")
    out = [parts["role_tier"]] if parts.get("role_tier") not in (None, "", "other") else []
    out += list((parts.get("warm_signals") or {}).keys())
    out += [e.get("signal") for e in json.loads(person["evidence_json"] or "[]")
            if e.get("signal") not in ("paper", "current_country")]
    return list(dict.fromkeys(t for t in out if t))


def _reason(person) -> str:
    parts = json.loads(person["pick_parts"] or "{}")
    bits = [f"{parts.get('role_tier', 'other')} ({person['role'] or 'role unknown'})"]
    if "fit" in parts:
        bits.append(f"fit {parts['fit']:.1f}")
    t = [x for x in tags(person) if x != parts.get("role_tier")]
    if t:
        bits.append(", ".join(t))
    return " · ".join(bits)


def _why_from_evidence(person, never_say: list[str], cfg: dict | None = None,
                       org_name: str = "") -> tuple[str | None, str]:
    """(why line, source). Uses the paper most relevant to your topics (newest on a tie), written at the
    person's current org, preferring titles with no never-say word."""
    from . import outreach
    from .people_openalex import clean_title
    papers = [e for e in json.loads(person["evidence_json"] or "[]") if e.get("signal") == "paper" and e.get("quote")]
    # Only papers from the org you are writing to (older evidence without an org is allowed).
    papers = [e for e in papers if not e.get("org") or not org_name or org_matches(e["org"], org_name)]
    if not papers:
        return None, "typed"
    tracks = settings.get("scout", {}).get("tracks", {}) or {}
    topic_words = list((cfg or {}).get("topic_words", []))
    track_words = [w for ws in tracks.values() for w in ws]

    def rank(i_e):
        # Your topic words first; the broader Scout track words (which include generic ones like
        # "research") only break ties; then the newest paper.
        i, e = i_e
        bad = 1 if outreach._never_hits(e["quote"], never_say) else 0
        return (bad, -len(scout.hits(e["quote"], topic_words)), -len(scout.hits(e["quote"], track_words)),
                -(e.get("year") or 0), i)
    best = sorted(enumerate(papers), key=rank)[0][1]
    return outreach.EVIDENCE_WHY.format(title=clean_title(best["quote"])), "evidence"


def _draft_pick(conn, pick_id: int, person, cfg: dict, draft_kw: dict, today: date) -> bool:
    """Draft one pick. False when the drafter blocked it (the caller refills the slot)."""
    from . import outreach
    profile = outreach.load_profile(draft_kw.get("profile_path"))
    channel = "email" if person["email"] else "linkedin"
    warm = warm_signals(json.loads(person["evidence_json"] or "[]"), cfg)
    shared = next((s for s, _ in sorted(warm.items(), key=lambda kv: -kv[1]) if s in profile.shared), None)
    org_row = conn.execute("SELECT name FROM organizations WHERE id = ?", (person["org_id"],)).fetchone() \
        if person["org_id"] else None
    why, why_source = _why_from_evidence(person, profile.never_say, cfg, org_row["name"] if org_row else "")
    r = outreach.draft(conn, person["id"], channel=channel, shared=shared, why=why, why_source=why_source,
                       today=today, **draft_kw)
    if r.blocked:
        return False
    org = conn.execute("SELECT name FROM organizations WHERE id = ?", (person["org_id"],)).fetchone() if person["org_id"] else None
    links = [] if person["email"] else [linkedin_search_url(person["name"], org["name"] if org else "")]
    conn.execute("UPDATE daily_picks SET draft_path = ?, links_json = ? WHERE id = ?",
                 (str(r.path), dumps(links), pick_id))
    conn.commit()
    tracker.show_in_tracker(conn, person["id"])
    # Reviewer (stage 6): check the draft now; the app fixes what it made, the rest waits for you.
    from . import reviewer_fix
    src = {k: draft_kw[k] for k in ("facts_path", "profile_path", "templates") if draft_kw.get(k)}
    reviewer_fix.safe_loop(conn, r.path, check_pages=False, suggest=False, **src)
    return True


def _fill_slot(conn, cfg: dict, day: date, slot: int, used_orgs: set, draft_kw: dict) -> None:
    """Add the slot's row: a drafted person or recruiter, else an 'empty' / 'find_recruiter' row."""
    recruiter = slot == RECRUITER_SLOT
    for _attempt in range(3):            # a pick the drafter blocks is dropped and the slot refilled
        p = next_person(conn, cfg, day, used_orgs, recruiter=recruiter)
        if p is None:
            break
        cur = conn.execute("""INSERT INTO daily_picks (date, slot, kind, person_id, org_id, reason)
                              VALUES (?, ?, ?, ?, ?, ?)""",
                           (day.isoformat(), slot, "recruiter" if recruiter else "person", p["id"], p["org_id"],
                            _reason(p)))
        conn.commit()
        try:
            ok = _draft_pick(conn, cur.lastrowid, p, cfg, draft_kw, day)
        except Exception:
            conn.execute("DELETE FROM daily_picks WHERE id = ?", (cur.lastrowid,))   # no half-made pick
            conn.commit()
            raise
        if ok:
            if p["org_id"]:
                used_orgs.add(p["org_id"])
            return
        conn.execute("DELETE FROM daily_picks WHERE id = ?", (cur.lastrowid,))
        conn.execute("""INSERT INTO daily_picks (date, slot, kind, person_id, org_id, status, reason)
                        VALUES (?, ?, ?, ?, ?, 'not_now', 'blocked by the drafter')""",
                     (day.isoformat(), 0, "person", p["id"], p["org_id"]))   # slot 0: history only
        conn.commit()
    if recruiter:
        org = _best_org_for_recruiter(conn, day, used_orgs)
        name = conn.execute("SELECT name FROM organizations WHERE id = ?", (org,)).fetchone()["name"] if org else ""
        conn.execute("""INSERT INTO daily_picks (date, slot, kind, org_id, reason, links_json)
                        VALUES (?, ?, 'find_recruiter', ?, ?, ?)""",
                     (day.isoformat(), slot, org,
                      f"find a recruiter at {name}, then: people add-recruiter" if org
                      else "pool empty: run people discover",
                      dumps(recruiter_search_urls(name) if org else [])))
    else:
        conn.execute("""INSERT INTO daily_picks (date, slot, kind, reason) VALUES (?, ?, 'empty',
                        'pool empty: run people discover')""", (day.isoformat(), slot))
    conn.commit()


def make_today(conn, cfg: dict, *, today: date | None = None, draft_kw: dict | None = None) -> list:
    """Today's list (made once per day; later calls return the same rows)."""
    day = today or date.today()
    draft_kw = draft_kw or {}
    _expire(conn, day)
    rows = [r for r in _today_rows(conn, day.isoformat()) if r["slot"] > 0]
    if rows:
        return rows
    used: set = set()
    for slot in range(1, int(_cfg().get("people_per_day", 5)) + 1):
        _fill_slot(conn, cfg, day, slot, used, draft_kw)
    _fill_slot(conn, cfg, day, RECRUITER_SLOT, used, draft_kw)
    return [r for r in _today_rows(conn, day.isoformat()) if r["slot"] > 0]


def skip(conn, pick_id: int, cfg: dict, *, never: bool = False, today: date | None = None,
         draft_kw: dict | None = None):
    """"Not now" (back to the pool, not picked for not_now_days) or "Never" (dismissed), then a replacement
    is drafted for the same slot right away. Returns the slot's new row."""
    pick = conn.execute("SELECT * FROM daily_picks WHERE id = ?", (pick_id,)).fetchone()
    if not pick:
        raise ValueError(f"no pick with id {pick_id}")
    newest = conn.execute("SELECT max(id) FROM daily_picks WHERE date = ? AND slot = ?",
                          (pick["date"], pick["slot"])).fetchone()[0]
    if pick["status"] != "open" or pick["id"] != newest or not pick["person_id"]:
        # Already handled (double click, re-submit, or sent): change nothing.
        return conn.execute("SELECT * FROM daily_picks WHERE id = ?", (newest,)).fetchone()
    conn.execute("UPDATE daily_picks SET status = ? WHERE id = ?", ("never" if never else "not_now", pick_id))
    if never and pick["person_id"]:
        dismiss(conn, pick["person_id"])
    conn.commit()
    day = date.fromisoformat(pick["date"])
    used = {r["org_id"] for r in _today_rows(conn, pick["date"]) if r["slot"] not in (pick["slot"], 0)
            and r["org_id"] and r["kind"] in ("person", "recruiter")}
    if pick["org_id"]:
        used.add(pick["org_id"])                       # not the same org again today
    _fill_slot(conn, cfg, day, pick["slot"], used, draft_kw or {})
    return conn.execute("SELECT * FROM daily_picks WHERE date = ? AND slot = ? ORDER BY id DESC LIMIT 1",
                        (pick["date"], pick["slot"])).fetchone()


def mark_sent(conn, pick_id: int, today: date | None = None) -> None:
    """You sent it yourself: logged through tracker.record_event (sets the follow-up reminder)."""
    pick = conn.execute("SELECT * FROM daily_picks WHERE id = ?", (pick_id,)).fetchone()
    if not pick or not pick["person_id"]:
        raise ValueError(f"pick {pick_id} has no person to mark")
    if pick["status"] != "open":
        return                                         # already marked (or skipped): log nothing twice
    tracker.record_event(conn, "sent", person_id=pick["person_id"], at=today or date.today())
    conn.execute("UPDATE daily_picks SET status = 'sent' WHERE id = ?", (pick_id,))
    conn.commit()
