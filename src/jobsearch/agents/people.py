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
import re
from dataclasses import dataclass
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
                           "studied_only": bool(sig.get("studied_only", False)),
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


# In a search result, everything after one of these is about other people.
_OTHERS = re.compile(r"(?:people (?:also|you may)|others? (?:also )?(?:named|viewed)|more profiles|similar profiles|explore more"
                     r"|[^.…#]*\b(?:liked|shared) by|recommended by|recommendations received)\b", re.IGNORECASE)   # a liked post comes before "Liked by"
_DEGREE = r"(?:sc\.? ?b|b\.? ?sc|b\.? ?[as]|a\.? ?b|m\.? ?sc?|sc\.? ?m|a\.? ?m|m\.? ?[ad]|ph\.? ?d|mba|bachelor(?:'?s)?|master(?:'?s)?|doctorate|degree)\b\.?"
_BEFORE = re.compile(rf"(\beducation\W{{1,4}}|\b(?:graduated|graduate|alum\w*) (?:from|of) |\bstud(?:ied|ying) [^.;|·#]{{0,50}}?\bat |\bstudied at "
                     rf"|\b(?:student|senior|junior|sophomore|freshman|undergrad\w*) at "
                     rf"|\b{_DEGREE}(?: (?:degree|candidate|student))?(?: (?:in|of) [^.;|·#]{{1,50}}?)?,? (?:from |at )?)$", re.IGNORECASE)
_AFTER = re.compile(rf"\W{{1,4}}(?:alum(?:n\w*)?\b|graduate\b(?! school)|grad\b|undergrad\w*|student\b(?! (?:affairs|life|services))|studying\b"
                    rf"|class of|\d\d\b(?!\d)|{_DEGREE})", re.IGNORECASE)
_NOT_THE_SCHOOL = re.compile(r"\W{1,2}(health|press|hospital|medical center|bookstore)\b", re.IGNORECASE)


def own_text(snippet: str, name: str) -> str:
    """The part of a search result that is about this person, without their name ("Pat Brown, University Recruiter")."""
    text = _OTHERS.split(snippet or "", maxsplit=1)[0]
    return re.sub(re.escape(name), "·", text, flags=re.IGNORECASE) if name else text


def school_link(text: str, school: str) -> str:
    """"studied" when the text says they studied at this school, "named" when it only names it (a job, a talk), else ""."""
    text = re.sub(r"\s+", " ", text or "")
    places = [m for m in re.finditer(rf"\b{re.escape(school)}\b", text) if not _NOT_THE_SCHOOL.match(text, m.end())]
    if any(_BEFORE.search(text[max(0, m.start() - 120):m.start()]) or _AFTER.match(text, m.end()) for m in places):
        return "studied"
    return "named" if places else ""


def find_evidence(text: str, url: str | None, countries: list[str], cfg: dict) -> list[dict]:
    """Warm-link evidence from someone's own page text and their OpenAlex affiliation countries.

    Keywords are whole phrases (a school, a university) matched in page text; a person's name alone never
    matches anything. studied_only: the text must say they studied there. Signals marked manual_only (set only by you, with `people tag`) never fire here."""
    out = []
    codes = {c.upper() for c in countries or []}
    for name, sig in cfg.get("warm", {}).items():
        if sig.get("manual_only"):
            continue
        found = scout.hits(text or "", sig.get("keywords", []))
        if sig.get("studied_only"):            # a school that is only named (a job there, a talk) is no link
            found = [k for k in found if school_link(text, k) == "studied"]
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
                                  ("openalex_id", c.openalex_id),
                                  ("profile_url", c.linkedin_url)) if v and not row[k]}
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
            "openalex_id": c.openalex_id or None, "profile_url": c.linkedin_url or None,
            "evidence_json": dumps(ev)})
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
    """"Never": out of the pool, and out of the LinkedIn flow (no waiting request, no stored message)."""
    conn.execute("UPDATE people SET pool = 'dismissed', li_request_at = NULL, li_accepted_at = NULL, "
                 "li_message_path = NULL WHERE id = ?", (person_id,))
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


# Words in a job title that say nothing about the team ("Camera Software Intern Summer 2027" -> "Camera Software").
_TITLE_NOISE = re.compile(r"\b(intern(ship)?s?|co-?op|summer|fall|winter|spring|student|phd|ms|bs|msc|undergrad(uate)?|"
                          r"graduate|20\d\d|remote|hybrid|part-time|full-time)\b", re.IGNORECASE)


def team_words(title: str) -> str:
    """The part of a job title that names the team, for search links. "" when nothing is left."""
    t = re.sub(r"\([^)]*\)", " ", title or "")
    t = _TITLE_NOISE.sub(" ", t)
    t = re.sub(r"[^\w,&/ ]+", " ", t)                       # drop dashes, quotes and other punctuation
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"\s*,\s*", ", ", t).strip(" ,")
    return re.sub(r"(, )+", ", ", t)


def dive_search_urls(org: str, title: str) -> list[str]:
    """Google searches for Dive Deeper when the app found nobody: team lead, people on the team, Brown alumni,
    then recruiters. You open them in your browser; the app never visits LinkedIn (rule 2)."""
    team = team_words(title)
    lead = '("manager" OR "lead" OR "head" OR "director")'
    urls = [GOOGLE + quote_plus(f'site:linkedin.com/in "{org}" ' + (f'"{team}" ' if team else "") + lead)]
    if team:
        urls.append(GOOGLE + quote_plus(f'site:linkedin.com/in "{org}" "{team}"'))
    urls.append(GOOGLE + quote_plus(f'site:linkedin.com/in "{org}" "Brown University"'))
    return urls + recruiter_search_urls(org)


def search_label(url: str) -> str:
    """What one search link looks for, for the page."""
    from urllib.parse import parse_qs, urlparse
    q = (parse_qs(urlparse(url).query).get("q") or [""])[0]
    if "recruiter" in q:
        return "Recruiters"
    if "Brown University" in q:
        return "Brown alumni"
    if '"manager"' in q:
        return "Team lead / manager"
    return "People on the team"


def add_found_person(conn, opportunity_id: int, name: str, role: str, url: str, cfg: dict) -> int:
    """Someone you found yourself (e.g. from the search links) at this job's org. You typed the name and role;
    a linkedin.com/in link is stored as their profile and never fetched. Ready to be picked."""
    from .people_pages import LINKEDIN_IN
    url = (url or "").strip()
    if not (name or "").strip():
        raise ValueError("a name is needed")
    if url and not re.match(r"^https?://", url, re.IGNORECASE):
        raise ValueError("the link must start with https://")
    opp = conn.execute("""SELECT g.name FROM opportunities o JOIN organizations g ON g.id = o.org_id
                          WHERE o.id = ?""", (opportunity_id,)).fetchone()
    if not opp:
        raise ValueError("this job has no organization")
    # A person picked from the people search: their stored search snippet becomes evidence (e.g. Brown).
    snip = conn.execute("SELECT snippet FROM search_hits WHERE opportunity_id = ? AND lower(url) = lower(?)",
                        (opportunity_id, url)).fetchone() if url else None
    return add_at_org(conn, opp["name"], name, role, url, snip["snippet"] if snip else "", cfg)


def add_at_org(conn, org: str, name: str, role: str, url: str, bio: str, cfg: dict) -> int:
    """Someone the owner chose at an organization; bio = what the search said about them."""
    from .people_pages import LINKEDIN_IN
    profile = url if LINKEDIN_IN.match(url) else ""
    pid, _ = add_candidate(conn, Candidate(name=name.strip(), org=org, role=(role or "").strip(), found_via="manual",
                                           found_url=url, linkedin_url=profile, bio=own_text(bio, name.strip())), cfg)
    if profile:
        conn.execute("UPDATE people SET profile_url = coalesce(nullif(profile_url, ''), ?) WHERE id = ?",
                     (profile, pid))
    conn.commit()
    return pid


LOOKUP_SLOT_BASE = 300        # Look up picks use slots from here up


def draft_for(conn, person_id: int, cfg: dict, today: date, draft_kw: dict) -> str:
    """Put a person chosen on the Look up page on Today with a drafted message. "" when done, else why not yet."""
    p = conn.execute("SELECT * FROM people WHERE id = ?", (person_id,)).fetchone()
    if conn.execute("SELECT 1 FROM daily_picks WHERE person_id = ? AND status = 'open'", (person_id,)).fetchone():
        return ""
    if p["pool"] == "dismissed":
        return "you chose Never for them before"
    if _org_held(conn, p["org_id"], today):
        return "another message to this place is still waiting"
    check = tracker.can_contact(conn, p["org_id"], person_id, today)
    if not check.ok:
        return check.reasons[0]
    slot = conn.execute("SELECT max(slot) FROM daily_picks WHERE date = ? AND slot >= ?",
                        (today.isoformat(), LOOKUP_SLOT_BASE)).fetchone()[0]
    pick = conn.execute("INSERT INTO daily_picks (date, slot, kind, person_id, org_id, reason, purpose) VALUES (?, ?, ?, ?, ?, ?, 'lookup')",
                        (today.isoformat(), LOOKUP_SLOT_BASE if slot is None else slot + 1,
                         "recruiter" if p["is_recruiter"] else "person", person_id, p["org_id"], "you chose them on Look up")).lastrowid
    conn.commit()
    ok = False
    try:
        ok = _draft_pick(conn, pick, p, cfg, draft_kw, today)
    finally:
        if not ok:                               # no half-made pick
            conn.execute("DELETE FROM daily_picks WHERE id = ?", (pick,))
            conn.commit()
    return "" if ok else "the drafter could not write to them yet"


# ---------------------------------------------------------------- daily list: 5 people + 1 recruiter

from datetime import timedelta  # noqa: E402

RECRUITER_SLOT = 6


def _today_rows(conn, day: str) -> list:
    """Current row of each slot for a day (a skipped pick's replacement is the newer row)."""
    return conn.execute("""SELECT * FROM daily_picks WHERE id IN
                             (SELECT max(id) FROM daily_picks WHERE date = ? AND purpose = 'daily' GROUP BY slot)
                           ORDER BY slot""", (day,)).fetchall()


def _expire(conn, today: date) -> None:
    cutoff = (today - timedelta(days=int(_cfg().get("open_pick_days", 7)))).isoformat()
    conn.execute("UPDATE daily_picks SET status = 'expired' WHERE status = 'open' AND date <= ?", (cutoff,))
    # A daily pick known only from a research paper is for one day (unless its LinkedIn request is out).
    conn.execute("""UPDATE daily_picks SET status = 'expired' WHERE status = 'open' AND purpose = 'daily' AND date < ?
                    AND person_id IN (SELECT id FROM people WHERE found_via = 'openalex' AND li_request_at IS NULL)""",
                 (today.isoformat(),))
    conn.commit()


def _org_held(conn, org_id: int, today: date | None = None, but: int = 0) -> bool:
    """An unsent pick of a person or recruiter holds its org (a "find a recruiter" task does not). So does a
    LinkedIn request that is still waiting (not accepted yet and under 21 days old), and an accepted request
    whose message is not sent yet, and a new connection with a message ready. Dismissed people ("Never") hold nothing.
    but: a person who does not count (nobody is held up by themselves)."""
    from .linkedin_flow import new_connections
    if any(p["org_id"] == org_id and p["id"] != but and p["li_message_path"] for p in new_connections(conn, today or date.today())):
        return True
    if conn.execute("""SELECT 1 FROM daily_picks WHERE org_id = ? AND status = 'open'
                       AND kind IN ('person', 'recruiter') AND coalesce(person_id, 0) != ?""", (org_id, but)).fetchone():
        return True
    cutoff = ((today or date.today()) - timedelta(days=21)).isoformat()
    return conn.execute("""SELECT 1 FROM people p WHERE p.org_id = ? AND p.id != ? AND coalesce(p.pool, '') != 'dismissed'
                           AND p.li_request_at IS NOT NULL AND p.skipped_at IS NULL
                           AND ((p.li_accepted_at IS NULL AND p.li_request_at > ?)
                                OR (p.li_accepted_at IS NOT NULL AND NOT EXISTS (
                                    SELECT 1 FROM events e WHERE e.person_id = p.id AND e.type = 'sent'
                                    AND e.at >= p.li_accepted_at)))""", (org_id, but, cutoff)).fetchone() is not None


def open_earlier(conn, today: date) -> list:
    """Unsent picks from earlier days that have not expired yet (still waiting for Sent / skip)."""
    _expire(conn, today)
    since = (today - timedelta(days=int(_cfg().get("open_pick_days", 7)))).isoformat()
    return conn.execute("""SELECT * FROM daily_picks WHERE status = 'open' AND kind IN ('person', 'recruiter')
                           AND date < ? AND date > ?
                           ORDER BY date, slot""", (today.isoformat(), since)).fetchall()


def _pool_rows(conn, today: date, recruiter: bool) -> list:
    """Pool people who could be picked, best score first (org and pacing rules are checked by the caller)."""
    cutoff = (today - timedelta(days=int(_cfg().get("not_now_days", 30)))).isoformat()
    rows = conn.execute(
        """SELECT p.* FROM people p
           WHERE (p.pool = 'ready' OR p.pool IS NULL) AND p.status IN ('new', 'drafted') AND p.is_recruiter = ?
             AND NOT EXISTS (SELECT 1 FROM daily_picks d WHERE d.person_id = p.id
                             AND (d.status IN ('open', 'never', 'sent')
                                  OR (d.status IN ('not_now', 'expired') AND d.date > ?)))
           ORDER BY coalesce(p.pick_score, 0) DESC, p.id""", (1 if recruiter else 0, cutoff)).fetchall()
    return [p for p in rows if "excluded" not in json.loads(p["pick_parts"] or "{}")]   # outside locations / no work auth


def _authors_full(conn, today: date) -> bool:
    """Has today's list its share of people known only from a research paper (mostly professors)?"""
    n = conn.execute("""SELECT count(*) FROM daily_picks d JOIN people p ON p.id = d.person_id WHERE d.date = ? AND d.slot > 0
                        AND d.purpose = 'daily' AND d.status IN ('open', 'sent') AND p.found_via = 'openalex'""",
                     (today.isoformat(),)).fetchone()[0]
    return n >= int(_cfg().get("paper_authors_per_day", 1))


def next_person(conn, cfg: dict, today: date, used_orgs: set, recruiter: bool = False):
    """Best eligible person, or None. Eligible: ready pool person or unmessaged contact, not dismissed, no open
    pick, not skipped/expired in the last not_now_days, org not used today and not holding an open pick,
    not an org you gave up on (follow-up chain), and tracker.can_contact() allows it (your 14-day org pacing)."""
    from . import chain
    given_up = chain.given_up_orgs(conn)
    no_authors = _authors_full(conn, today)
    for p in _pool_rows(conn, today, recruiter):
        org = p["org_id"]
        if no_authors and p["found_via"] == "openalex":
            continue
        if org and org in given_up:
            continue
        if org and org in used_orgs:
            continue
        if org and _org_held(conn, org, today):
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
                             AND coalesce(found_via, '') != 'openalex'      -- a paper author's university
                             AND coalesce(pick_parts, '') NOT LIKE '%"excluded"%'
                           GROUP BY org_id ORDER BY s DESC""").fetchall()
    for r in rows:
        org = r["org_id"]
        if org in used_orgs:
            continue
        if _org_held(conn, org, today):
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


def _draft_pick(conn, pick_id: int | None, person, cfg: dict, draft_kw: dict, today: date, *,
                channel: str | None = None, kind: str | None = None) -> bool:
    """Draft one pick. False when the drafter blocked it (the caller refills the slot). pick_id None: a message for a
    new connection, which has no pick. channel / kind: instead of what the person's email and role suggest."""
    from . import outreach
    profile = outreach.load_profile(draft_kw.get("profile_path"))
    channel = channel or ("email" if outreach.valid_email(person["email"]) else "linkedin")
    warm = warm_signals(json.loads(person["evidence_json"] or "[]"), cfg)
    shared = next((s for s, _ in sorted(warm.items(), key=lambda kv: -kv[1]) if s in profile.shared), None)
    org_row = conn.execute("SELECT name FROM organizations WHERE id = ?", (person["org_id"],)).fetchone() \
        if person["org_id"] else None
    why, why_source = _why_from_evidence(person, profile.never_say, cfg, org_row["name"] if org_row else "")
    applied_for, laidlaw = None, None                    # daily picks: no job; the org's summer list decides
    job = conn.execute("""SELECT o.title, o.laidlaw, o.lists FROM daily_picks d JOIN opportunities o ON o.id = d.opportunity_id
                          WHERE d.id = ? AND d.purpose = 'dive'""", (pick_id,)).fetchone()
    if job:                                              # Dive Deeper: you applied to this job
        applied_for = job["title"]
        laidlaw = bool(job["laidlaw"]) and "summer" in (job["lists"] or "").split(",")
    r = outreach.draft(conn, person["id"], kind=kind, channel=channel, shared=shared, why=why, why_source=why_source,
                       today=today, applied_for=applied_for, laidlaw=laidlaw, **draft_kw)
    if r.blocked:
        return False
    org = conn.execute("SELECT name FROM organizations WHERE id = ?", (person["org_id"],)).fetchone() if person["org_id"] else None
    rec = outreach.load_recipient(conn, person["id"])     # cleans spreadsheet text out of the email column
    profile = rec.profile_url
    if rec.email:
        links = []
    elif "linkedin.com/in/" in profile.lower():
        links = [profile]                      # a direct profile link found on a page; labelled "Profile"
    else:
        links = [linkedin_search_url(person["name"], org["name"] if org else "")]
    conn.execute("UPDATE daily_picks SET draft_path = ?, links_json = ? WHERE id = ?",
                 (str(r.path), dumps(links), pick_id))
    if channel == "linkedin":      # connect first; this message waits until they accept (linkedin_flow)
        conn.execute("UPDATE people SET li_message_path = ? WHERE id = ?", (str(r.path), person["id"]))
    conn.commit()
    tracker.show_in_tracker(conn, person["id"])
    # Reviewer (stage 6): check the draft now; the app fixes what it made, the rest waits for you.
    from . import reviewer_fix
    src = {k: draft_kw[k] for k in ("facts_path", "profile_path", "templates") if draft_kw.get(k)}
    reviewer_fix.safe_loop(conn, r.path, check_pages=False, suggest=False, **src)
    return True


def connection_blocked(conn, person, today: date) -> str:
    """Why a new connection gets no message now; "" when they can have one."""
    if person["org_id"] and _org_held(conn, person["org_id"], today, but=person["id"]):
        return "another message to this place is still waiting"
    check = tracker.can_contact(conn, person["org_id"], person["id"], today)
    return "" if check.ok else check.reasons[0]


def write_connection_messages(conn, cfg: dict, today: date, draft_kw: dict) -> None:
    """A drafted LinkedIn message for everyone connected who has none and may have one. Nothing is sent."""
    from .linkedin_flow import connected_back, new_connections
    for p in [*connected_back(conn), *new_connections(conn, today)]:
        if not p["li_message_path"] and not connection_blocked(conn, p, today):
            _draft_pick(conn, None, p, cfg, draft_kw, today, channel="linkedin",
                        kind=None if p["org_id"] else "informational")      # the other kinds name a company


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
    elif not _authors_full(conn, day):               # full: a shorter list, Look up finds the others
        conn.execute("""INSERT INTO daily_picks (date, slot, kind, reason) VALUES (?, ?, 'empty',
                        'pool empty: run people discover')""", (day.isoformat(), slot))
    conn.commit()


def make_today(conn, cfg: dict, *, today: date | None = None, draft_kw: dict | None = None,
               reply_check=None) -> list:
    """Today's list (made once per day; later calls return the same rows). Due follow-up chain steps are
    added as separate picks (purpose 'chain', slots from CHAIN_SLOT_BASE); reply_check is passed to the chain."""
    day = today or date.today()
    draft_kw = draft_kw or {}
    _expire(conn, day)
    rows = [r for r in _today_rows(conn, day.isoformat()) if r["slot"] > 0]
    if not rows:
        used: set = set()
        for slot in range(1, int(_cfg().get("people_per_day", 5)) + 1):
            _fill_slot(conn, cfg, day, slot, used, draft_kw)
        _fill_slot(conn, cfg, day, RECRUITER_SLOT, used, draft_kw)
        rows = [r for r in _today_rows(conn, day.isoformat()) if r["slot"] > 0]
    add_chain_steps(conn, cfg, day, draft_kw, reply_check)
    return rows


CHAIN_SLOT_BASE = 200         # chain picks use slots from here up (daily 1-6, dive 100+)


def purpose_rows(conn, day: date, purpose: str) -> list:
    """Today's picks of one purpose ('dive' or 'chain'), in slot order."""
    return conn.execute("SELECT * FROM daily_picks WHERE purpose = ? AND date = ? AND slot > 0 ORDER BY slot",
                        (purpose, day.isoformat())).fetchall()


def add_chain_steps(conn, cfg: dict, day: date, draft_kw: dict, reply_check=None) -> None:
    """For each active chain: the due step becomes a drafted pick. One open chain pick per org, and an org
    already handled today is not picked twice. A new_contact step with nobody left pauses the chain."""
    from . import chain
    for ch in conn.execute("SELECT org_id FROM org_chains WHERE status = 'active' ORDER BY org_id").fetchall():
        org_id = ch["org_id"]
        if conn.execute("""SELECT 1 FROM daily_picks WHERE purpose = 'chain' AND org_id = ?
                           AND (status = 'open' OR date = ?)""", (org_id, day.isoformat())).fetchone():
            continue
        step = chain.next_step(conn, org_id, day, reply_check=reply_check)
        if step is None:
            continue
        if step.kind == "followup":
            person = conn.execute("SELECT * FROM people WHERE id = ?", (step.person_id,)).fetchone()
            reason = f"follow-up due {step.due.isoformat()}"
        else:
            cands, why_not = _dive_candidates(conn, org_id, day)
            if not cands:
                if not why_not:
                    name = conn.execute("SELECT name FROM organizations WHERE id = ?", (org_id,)).fetchone()["name"]
                    chain._set(conn, org_id, "paused", day, note=f"nobody left at {name}: run people discover")
                continue
            person = sorted(cands, key=lambda p: _dive_rank(p, cfg, ""))[0]
            reason = f"next person at the org: {_reason(person)}"
        used = {r["slot"] for r in conn.execute("SELECT slot FROM daily_picks WHERE date = ? AND slot >= ?",
                                                (day.isoformat(), CHAIN_SLOT_BASE))}
        slot = max(used | {CHAIN_SLOT_BASE - 1}) + 1
        cur = conn.execute("""INSERT INTO daily_picks (date, slot, kind, person_id, org_id, reason, purpose)
                              VALUES (?, ?, 'person', ?, ?, ?, 'chain')""",
                           (day.isoformat(), slot, person["id"], org_id, reason))
        conn.commit()
        try:
            ok = _draft_pick(conn, cur.lastrowid, person, cfg, draft_kw, day)
        except Exception:
            conn.execute("DELETE FROM daily_picks WHERE id = ?", (cur.lastrowid,))
            conn.commit()
            raise
        if not ok:
            conn.execute("DELETE FROM daily_picks WHERE id = ?", (cur.lastrowid,))   # drafter blocked it
            conn.commit()


def skip(conn, pick_id: int, cfg: dict, *, never: bool = False, today: date | None = None,
         draft_kw: dict | None = None):
    """"Not now" (back to the pool, not picked for not_now_days) or "Never" (dismissed), then a replacement
    is drafted for the same slot right away. Returns the slot's new row."""
    pick = conn.execute("SELECT * FROM daily_picks WHERE id = ?", (pick_id,)).fetchone()
    if not pick:
        raise ValueError(f"no pick with id {pick_id}")
    newest = conn.execute("SELECT max(id) FROM daily_picks WHERE date = ? AND slot = ?",
                          (pick["date"], pick["slot"])).fetchone()[0]
    if pick["status"] == "open" and not pick["person_id"]:      # a task ("find a recruiter at X"): only closed
        conn.execute("UPDATE daily_picks SET status = 'not_now' WHERE id = ?", (pick_id,))
        conn.commit()
        return conn.execute("SELECT * FROM daily_picks WHERE id = ?", (pick_id,)).fetchone()
    if pick["status"] != "open" or pick["id"] != newest:
        # Already handled (double click, re-submit, or sent): change nothing.
        return conn.execute("SELECT * FROM daily_picks WHERE id = ?", (newest,)).fetchone()
    conn.execute("UPDATE daily_picks SET status = ? WHERE id = ?", ("never" if never else "not_now", pick_id))
    if never and pick["person_id"]:
        dismiss(conn, pick["person_id"])
    conn.commit()
    if pick["purpose"] != "daily":                     # a Dive Deeper / chain pick has no daily slot to refill
        return conn.execute("SELECT * FROM daily_picks WHERE id = ?", (pick_id,)).fetchone()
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


def look_for_email(conn, person_id: int, fetcher) -> str | None:
    """Look for this person's address on pages we already stored for them (found_url, evidence URLs).
    Never LinkedIn, never guessed. A found address is saved to people.email and returned."""
    from .people_pages import find_email
    p = conn.execute("SELECT * FROM people WHERE id = ?", (person_id,)).fetchone()
    if not p:
        return None
    urls = [p["found_url"] or ""]
    try:
        urls += [e.get("url") or "" for e in json.loads(p["evidence_json"] or "[]") if isinstance(e, dict)]
    except ValueError:
        pass
    addr = find_email(fetcher, urls, p["name"])
    if addr:
        save_email(conn, person_id, addr)
    return addr


def save_email(conn, person_id: int, addr: str) -> None:
    """Save an address found or typed for this person (by id, never by name). A person with an email is no
    longer a LinkedIn pick: any request, acceptance and stored LinkedIn message are dropped."""
    conn.execute("UPDATE people SET email = ?, li_request_at = NULL, li_accepted_at = NULL, "
                 "li_message_path = NULL WHERE id = ?", (addr, person_id))
    conn.commit()


# ---------------------------------------------------------------- applied + Dive Deeper

DIVE_SLOT_BASE = 100          # dive picks use slots from here up, so they never touch the daily 1-6
WARM_FOR_DIVE = ("brown", "robert_college", "laidlaw")
_STOP = {"with", "this", "that", "from", "have", "will", "your", "team", "work", "role", "about", "their"}


def mark_applied(conn, opportunity_id: int, today: date) -> None:
    """You applied to this job yourself: logged through tracker.record_event (status becomes 'applied')."""
    tracker.record_event(conn, "applied", opportunity_id=opportunity_id, at=today)


def job_fit(person, posting_text: str) -> float:
    """0-1: share of the person's role / bio / evidence words that also appear in the posting."""
    bits = [person["role"] or ""]
    bits += [e.get("quote", "") for e in json.loads(person["evidence_json"] or "[]")
             if e.get("signal") not in ("current_country",)]
    words = []
    for w in re.findall(r"[A-Za-z][A-Za-z\-]{3,}", " ".join(bits)):
        if w.lower() not in _STOP and w.lower() not in (x.lower() for x in words):
            words.append(w)
    if not words:
        return 0.0
    return len(scout.hits(posting_text or "", words)) / len(words)


def is_applied(conn, opportunity_id: int) -> bool:
    """You marked this job applied (status at or past 'applied', or an 'applied' event)."""
    o = conn.execute("SELECT status FROM opportunities WHERE id = ?", (opportunity_id,)).fetchone()
    if not o:
        return False
    return tracker.RANK.get(o["status"], 0) >= tracker.RANK["applied"] or bool(conn.execute(
        "SELECT 1 FROM events WHERE type = 'applied' AND opportunity_id = ?", (opportunity_id,)).fetchone())


@dataclass
class DiveResult:
    pick_id: int | None
    reason: str
    links: list[str]


def _dive_candidates(conn, org_id: int, today: date):
    """(eligible people at the org, why none if empty). Same rules as next_person except the used-today rule."""
    out, blocked = [], []
    if _org_held(conn, org_id, today):
        return [], "an unsent pick already holds this org"
    for p in _pool_rows(conn, today, False):
        if p["org_id"] != org_id:
            continue
        check = tracker.can_contact(conn, org_id, p["id"], today)
        if check.ok:
            out.append(p)
        else:
            blocked += check.reasons
    return out, (blocked[0] if blocked else "")


def _dive_rank(p, cfg: dict, posting: str):
    """Sort key, best first: named in the posting, lead tier, warm link, pick score * (0.5 + job fit)."""
    parts = json.loads(p["pick_parts"] or "{}")
    tier = parts.get("role_tier") or role_tier(p["role"] or "", cfg.get("role_tiers"))[1]
    named = bool(scout.hits(posting, [p["name"]]))
    warm = set(warm_signals(json.loads(p["evidence_json"] or "[]"), cfg)) & set(WARM_FOR_DIVE)
    score = float(p["pick_score"] or 0) * (0.5 + job_fit(p, posting))
    return (0 if named else 1, 0 if tier in ("lead", "pi") else 1, 0 if warm else 1, -score, p["id"])


def dive(conn, opportunity_id: int, cfg: dict, *, today: date, draft_kw: dict, discover_fn=None,
         prefer_id: int | None = None) -> DiveResult:
    """Dive Deeper: one person at this job's org, drafted. Only for a job marked applied (else no pick and the
    reason). Never invents a person: with nobody found, no pick and search links instead (team lead, team, Brown
    alumni, recruiters). A second click returns the pick that is already open. prefer_id: someone you added
    yourself for this job goes first if they can be contacted."""
    opp = conn.execute("""SELECT o.*, g.name AS org_name FROM opportunities o
                          LEFT JOIN organizations g ON g.id = o.org_id WHERE o.id = ?""", (opportunity_id,)).fetchone()
    if not opp:
        raise ValueError(f"no opportunity with id {opportunity_id}")
    # Rule 3: the draft says "I recently applied for <title>", so the job must be marked applied first.
    if not is_applied(conn, opportunity_id):
        return DiveResult(None, "Dive Deeper is for jobs you applied to: click \"I applied\" first", [])
    org_id, org_name = opp["org_id"], opp["org_name"] or ""
    if not org_id:
        return DiveResult(None, "this job has no organization", [])
    old = conn.execute("""SELECT id, links_json FROM daily_picks WHERE purpose = 'dive' AND opportunity_id = ?
                          AND status = 'open' ORDER BY id LIMIT 1""", (opportunity_id,)).fetchone()
    if old:
        return DiveResult(old["id"], "already picked", json.loads(old["links_json"]))
    posting = f"{opp['title']} {opp['posting_text'] or opp['notes'] or ''}"

    cands, why_not = _dive_candidates(conn, org_id, today)
    if not cands and not why_not:
        (discover_fn or _default_discover)(conn, org_name)           # once, then look again
        cands, why_not = _dive_candidates(conn, org_id, today)
    links = dive_search_urls(org_name, opp["title"] or "")
    if not cands:
        if why_not:
            return DiveResult(None, f"no one can be picked at {org_name}: {why_not}", links)
        return DiveResult(None, f"nobody found at {org_name}", links)

    for p in sorted(cands, key=lambda p: (p["id"] != prefer_id, _dive_rank(p, cfg, posting))):
        used = {r["slot"] for r in conn.execute("SELECT slot FROM daily_picks WHERE date = ? AND slot >= ?",
                                                (today.isoformat(), DIVE_SLOT_BASE))}
        slot = max(used | {DIVE_SLOT_BASE - 1}) + 1
        cur = conn.execute("""INSERT INTO daily_picks (date, slot, kind, person_id, org_id, reason, purpose, opportunity_id)
                              VALUES (?, ?, 'person', ?, ?, ?, 'dive', ?)""",
                           (today.isoformat(), slot, p["id"], org_id, _reason(p), opportunity_id))
        conn.commit()
        try:
            ok = _draft_pick(conn, cur.lastrowid, p, cfg, draft_kw, today)
        except Exception:
            conn.execute("DELETE FROM daily_picks WHERE id = ?", (cur.lastrowid,))
            conn.commit()
            raise
        if ok:
            return DiveResult(cur.lastrowid, _reason(p), [])
        conn.execute("DELETE FROM daily_picks WHERE id = ?", (cur.lastrowid,))   # drafter blocked: try the next
        conn.commit()
    return DiveResult(None, f"the drafter blocked everyone at {org_name}", links)


def _default_discover(conn, org_name: str) -> None:
    """Look for people at one org: its team pages and OpenAlex institution only (no topics, seed chat or mail)."""
    from .scout_fetch import Fetcher
    cfg = load_config()
    cfg = {**cfg, "topics": [], "orgs": [o for o in cfg.get("orgs", []) if org_matches(o.get("name", ""), org_name)]}
    discover(conn, Fetcher(), cfg, sources={"teams", "openalex"})
