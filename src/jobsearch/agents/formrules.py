"""Form questions whose answer depends on their wording, on the job, or on the options offered: work permits per country,
languages, required "I agree" boxes, GPA and date ranges, and whom the owner knows at the company.

The owner's own answers come from data/answers.yaml like all others; with none there, nothing here answers. What to match
is in config/form_questions.yaml where plain words are enough."""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from math import asin, cos, radians, sin, sqrt

from ..config import settings

YESNO = {"yesno": True}

# ---------------------------------------------------------------- work permits

_ASKS_PERMIT = re.compile(r"\b(authori[sz]ed|authori[sz]ation|eligible|right|permitted|entitled|allowed|lawfully)\b.{0,60}\bwork\b"
                          r"|\bwork (authori[sz]ation|permit)\b", re.I)
_NOT_PERMIT = re.compile(r"(?<!without )\b(require|need)\b.{0,40}\b(sponsor|visa)|\bunable\b|\bnot (be )?authori[sz]ed\b|\bdetails\b", re.I)
_NO_LIMITS = re.compile(r"\bwithout\b.{0,40}\b(sponsor\w*|restrictions?|limitations?)|\b(today|now) and in the future\b|\bindefinite|\bpermanent", re.I)
_US = re.compile(r"\b(?i:united states)\b|\bU\.?S\.?A?\b")
_UK = re.compile(r"\b(?i:united kingdom|great britain|london)\b|\bUK\b")
_ELSEWHERE = re.compile(r"\b(?i:germany|berlin|france|paris|switzerland|zurich|zürich|netherlands|belgium|austria|ireland|denmark|sweden|norway|finland|spain"
                        r"|portugal|italy|poland|canada|singapore|hong kong|japan|china|india|israel|australia|dubai|european union|europe)\b|\bEU\b")
_LIVES = re.compile(r"\bcountry (where|in which) you (currently )?(live|reside)\b", re.I)


def _permit(label: str, answers: dict) -> str | None:
    """Which answer a work permit question asks for: "" = none is certain, None = not such a question."""
    if not _ASKS_PERMIT.search(label):
        return None
    if _NOT_PERMIT.search(label):              # about sponsorship, or both at once
        return None
    places = [k for k, rx in (("us", _US), ("uk", _UK), ("other", _ELSEWHERE)) if rx.search(label)]
    if len(places) > 1:
        return ""
    place = places[0] if places else "us" if _LIVES.search(label) else answers.get("job_country", "")
    if place == "us":
        return "us_unrestricted" if _NO_LIMITS.search(label) else "us_authorized"
    return {"uk": "uk_authorized", "other": "other_authorized"}.get(place, "")


def as_number(label: str, q: dict, answer: str | None, answers: dict) -> str | None:
    """The answer for a box that only takes a number: the yearly salary for the job's country, or the number an answer starts with."""
    if q.get("id") == "salary":
        if re.search(r"\b(hour|hourly|day|daily|week|weekly|month|monthly)\b", label, re.I):
            return None
        return answers.get({"us": "salary_us", "other": "salary_other"}.get(answers.get("job_country", ""), ""))
    m = re.match(r"\d+(\.\d+)?(?![\d/.-])", answer or "")
    return m[0] if m else None


def in_words(q: dict, answer: str | None, answers: dict) -> str | None:
    """A US GPA names its scale abroad: in Germany 1 is the best grade."""
    return f"{answer} out of 4.0 (US GPA)" if answer and q.get("id") == "gpa" and answers.get("job_country") == "other" else answer


def job_country(location: str | None) -> str:
    """"us", "other", or "" when the job is in several countries or the place is not known."""
    from . import scout
    geo = settings.get("scout", {}).get("geo", {})
    regions = [k for k in geo if k != "united_states" and not k.endswith("_codes")]
    found = set()
    for part in scout._parts(location or ""):
        if scout.is_us(part, geo):
            found.add("us")
        elif any(scout._region_hit(part, r, geo) for r in regions) or _UK.search(part) or _ELSEWHERE.search(part):
            found.add("other")
        else:
            found.add("")
    return found.pop() if len(found) == 1 else ""


# ---------------------------------------------------------------- which one place ("London; Paris; West Coast; closest to Chicago")

_CITIES = {  # name in a form (a pattern): latitude, longitude
    r"boston|cambridge, (ma|mass\w*)": (42.4, -71.1), r"providence": (41.8, -71.4), r"new york|nyc|manhattan|brooklyn": (40.7, -74.0),
    r"new haven": (41.3, -72.9), r"jersey city|newark": (40.7, -74.1), r"princeton": (40.4, -74.7), r"philadelphia": (40.0, -75.2),
    r"baltimore": (39.3, -76.6), r"washington,? d\.?c\b|arlington": (38.9, -77.0), r"pittsburgh": (40.4, -80.0), r"raleigh|durham": (35.8, -78.6),
    r"atlanta": (33.7, -84.4), r"miami": (25.8, -80.2), r"detroit|ann arbor": (42.3, -83.4), r"chicago": (41.9, -87.6), r"nashville": (36.2, -86.8),
    r"minneapolis": (45.0, -93.3), r"houston": (29.8, -95.4), r"dallas": (32.8, -96.8), r"austin": (30.3, -97.7), r"denver|boulder": (39.7, -105.0),
    r"salt lake city": (40.8, -111.9), r"phoenix": (33.4, -112.1), r"montreal|montréal": (45.5, -73.6), r"toronto": (43.7, -79.4), r"vancouver": (49.3, -123.1),
    r"dublin": (53.3, -6.3), r"edinburgh": (55.9, -3.2), r"bristol": (51.5, -2.6), r"london": (51.5, -0.1), r"cambridge, (uk|united kingdom|england)": (52.2, 0.1),
    r"paris": (48.9, 2.4), r"brussels": (50.8, 4.4), r"amsterdam": (52.4, 4.9), r"geneva": (46.2, 6.1), r"lausanne": (46.5, 6.6), r"zurich|zürich": (47.4, 8.5),
    r"zug": (47.2, 8.5), r"munich|münchen": (48.1, 11.6), r"berlin": (52.5, 13.4), r"copenhagen": (55.7, 12.6), r"stockholm": (59.3, 18.1), r"aarhus": (56.2, 10.2), r"wroclaw|wrocław": (51.1, 17.0), r"vienna": (48.2, 16.4),
    r"madrid": (40.4, -3.7), r"barcelona": (41.4, 2.2), r"lisbon": (38.7, -9.1), r"rome": (41.9, 12.5), r"milan": (45.5, 9.2), r"budapest": (47.5, 19.0),
    r"warsaw": (52.2, 21.0), r"tel aviv": (32.1, 34.8), r"dubai": (25.2, 55.3), r"bangalore|bengaluru": (13.0, 77.6), r"mumbai": (19.1, 72.9), r"singapore": (1.4, 103.8),
    r"hong kong": (22.3, 114.2), r"seoul": (37.6, 127.0), r"tokyo": (35.7, 139.7), r"sydney": (-33.9, 151.2)}
_WEST = {
    r"san francisco|sf|bay area": (37.8, -122.4), r"oakland|berkeley": (37.8, -122.3), r"palo alto|menlo park|stanford": (37.4, -122.2), r"san mateo|redwood city|foster city": (37.5, -122.3),
    r"mountain view|sunnyvale|cupertino|santa clara|san jose": (37.4, -122.0), r"los angeles|santa monica|el segundo|culver city": (34.0, -118.4), r"irvine": (33.7, -117.8),
    r"san diego": (32.7, -117.2), r"portland(?!, (me|maine))": (45.5, -122.7), r"seattle|bellevue|redmond|kirkland": (47.6, -122.3)}


def _place(option: str) -> tuple[tuple[float, float], bool] | None:
    """(where it is, is it on the US West Coast) for the city an option names."""
    for places in (_CITIES, _WEST):
        for name, at in places.items():
            if re.search(rf"\b({name})\b", option):
                return at, places is _WEST
    return None


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    (la, lo), (lb, lp) = ([radians(x) for x in p] for p in (a, b))
    return 12742 * asin(sqrt(sin((lb - la) / 2) ** 2 + cos(la) * cos(lb) * sin((lp - lo) / 2) ** 2))


def first_place(said: list[str], order: str, job_location: str = "") -> list[int]:
    """The one option that comes first in the owner's order; of several equal ones, the closest. [] when that is not certain.
    When the posting's own location names some of the options, only those count: the job is there."""
    steps = [s.strip().lower() for s in (order or "").split(";") if s.strip()]
    if not steps:
        return []
    known = {i: p for i, o in enumerate(said) if (p := _place(o))}
    parts = [p for x in re.split(r"[;|/]", (job_location or "").lower()) if (p := _place(x))]
    known = {i: p for i, p in known.items() if p in parts} or known
    unsure = any(i not in known and not _place(o) and not re.match(r"(remote|other|any|either|both|no preference|select)\b", o) for i, o in enumerate(said) if o)
    home = next((p[0] for s in steps if s.startswith("closest to ") and (p := _place(s))), None)
    near = lambda i: (_km(home, known[i][0]) if home else 0, i)
    for s in steps:
        if s.startswith("closest to "):
            return [min(known, key=near)] if known and home and not unsure else []
        hits = [i for i in known if (known[i][1] if s == "west coast" else known[i] == _place(s))]
        if hits:
            return [min(hits, key=near)]
    return []


# ---------------------------------------------------------------- languages ("English (C2), German (B1)")

_LANGUAGES = ("english german french dutch spanish italian portuguese arabic chinese mandarin cantonese russian turkish kurdish japanese korean "
              "polish swedish danish norwegian finnish hebrew hindi greek czech").split()
# How forms say a level, the most exact way first.
_LEVELS = {"c2": ["c2", "fluent", "full professional", "native/bilingual", "bilingual", "advanced", "proficient"], "c1": ["c1", "advanced", "fluent", "full professional"],
           "b2": ["b2", "upper intermediate", "intermediate", "professional working"], "b1": ["b1", "intermediate", "conversational", "limited working"],
           "a2": ["a2", "beginner", "elementary", "basic"], "a1": ["a1", "beginner", "basic"], "proficient": ["proficient", "advanced"],
           "native": ["native", "mother tongue", "native/bilingual", "c2", "fluent"], "none": ["none", "no knowledge", "not at all", "no proficiency", "a0", "a1", "beginner", "basic", "elementary"]}


def _language(label: str, answers: dict) -> tuple[str | None, dict] | None:
    lab = label.lower()
    named = [x for x in _LANGUAGES if re.search(rf"\b{x}\b", lab)]
    if not named or not answers.get("languages") or not re.search(r"\b(level|proficien\w*|fluen\w*|skills?|native|primary)\b", lab):
        return None
    if len(named) > 1 or re.search(r"\b(primary|first language|mother tongue)\b", lab):
        return None, {}
    level = {k.strip().lower(): v.strip().lower() for k, v in re.findall(r"([^,(]+)\(([^)]*)\)", answers["languages"])}.get(named[0], "none")
    if re.match(r"\W*(are|do) you\b", lab):
        return ("Yes" if level in ("native", "c2", "c1", "proficient", "fluent") else "No"), YESNO
    return level, {"levels": _LEVELS.get(level, [level])}


_TERM = re.compile(r"\b(spring|summer|fall|autumn|winter) (\d{4})", re.I)


def _done_by(label: str, answers: dict) -> tuple[str | None, dict] | None:
    """"I aim to complete my degree in Fall 2029 or Spring 2030": Yes when the graduation month is in a term it names."""
    terms = {(t.lower(), y) for t, y in _TERM.findall(label)}
    if not terms or not re.search(r"\b(complet|finish)\w* (my|your) (current )?degree\b", label, re.I):
        return None
    month, _, year = answers.get("graduation", "").partition(" ")
    n = _MONTH.get(month[:3].lower(), 0)
    mine = {"spring"} if 1 <= n <= 5 else {"summer"} if 6 <= n <= 8 else {"fall", "autumn"} if n else set()
    return ("Yes" if terms & {(t, year) for t in mine} else None), YESNO


def _links(label: str, answers: dict) -> str | None:
    """One box for all links: "Links" gets every one, "GitHub, LinkedIn or website" the first it names."""
    lab = re.sub(r"\W+", " ", label.lower()).strip()
    named = sorted((lab.find(k), k) for k in ("github", "linkedin", "website") if k in lab.split())
    if lab in ("links", "your links", "relevant links", "links to your work"):
        return ", ".join(dict.fromkeys(answers[k] for k in ("linkedin", "github", "website") if answers.get(k))) or None
    if len(named) > 1 and re.search(r"\b(or|url|urls|link|links)\b", lab):
        mine = list(dict.fromkeys(answers[k] for _, k in named if answers.get(k)))
        return (mine[0] if re.search(r"\bor\b", lab) else ", ".join(mine)) if mine else None
    return None


def surname(fields: list[dict]) -> list[dict]:
    """In a French form that also asks for the first name ("Prénom"), "Nom" is the last name, not the whole one."""
    plain = lambda f: re.sub(r"\W+", "", str(f.get("label") or "").lower())
    if any(plain(f) in ("prénom", "prénoms") for f in fields):
        for f in fields:
            if plain(f) == "nom":
                f["label"] = str(f["label"]).replace("Nom", "Nom (last name)").replace("NOM", "NOM (last name)")
    return fields


def decide(label: str, answers: dict) -> tuple[str | None, dict] | None:
    """(answer or None, how to find it among options), or None when form_questions.yaml should decide."""
    if links := _links(label or "", answers):
        return links, {"id": "links"}
    if (done := _done_by(label or "", answers)) is not None:
        return done
    if re.match(r"\W*will you in the future require (immigration|visa) sponsorship\b", label or "", re.I):
        return answers.get("sponsorship"), YESNO
    if re.match(r"\W*will you now require (immigration |visa )?sponsorship\b", label or "", re.I):
        return answers.get("sponsorship_now"), YESNO     # its examples name permits, so the rules below would skip it
    which = _permit(label or "", answers)
    if which is not None:
        answer = answers.get(which) or None
        if answer == "Yes" and which != "us_unrestricted" and _NO_LIMITS.search(label):
            answer = None                      # allowed, but maybe only with a visa
        return answer, {"id": which, **YESNO}
    return _language(label or "", answers)


# ---------------------------------------------------------------- finding the answer among the options (already in small letters)

_AGREE = re.compile(r"(yes\b|i (hereby )?(agree|accept|acknowledge|confirm|certify|consent|understand|have read)|agree\b|accept\b|acknowledge|confirm\b)")
_NEVER = re.compile(r"(no\b|never\b|i have never|i have not|i haven't|i do not (?!wish|want)|i don't (?!wish|want))")
_MONTH = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def match(q: dict, value: str, said: list[str]) -> list[int] | None:
    """The options that say this answer, or None when q has no rule of this kind."""
    if q.get("all"):                           # only one can be chosen (extension and form filler tick every box themselves)
        return first_place(said, q.get("order", ""), q.get("job_location", ""))
    if q.get("messages"):                      # one box for SMS, one for WhatsApp: every "yes"
        return [i for i, o in enumerate(said) if re.match(value.lower() + r"\b", o)]
    if q.get("agree"):
        return [i for i, o in enumerate(said) if _AGREE.match(o)] if value.lower() == "yes" else []
    if q.get("yesno"):
        if value.lower() != "yes":
            return [i for i, o in enumerate(said) if _NEVER.match(o)]
        # "Yes, I am local" says more than yes; "I need to relocate but can" is what the owner means then.
        plain = [i for i, o in enumerate(said) if re.match(r"yes\b", o) and not re.search(r"\b(local|locally|already live)\b", o)]
        return plain or [i for i, o in enumerate(said) if re.match(r"i (would )?need to relocate\b", o) and len(said) > 2]
    if q.get("or_other"):                      # a list of schools without hers: "Other"
        return [i for i, o in enumerate(said) if re.sub(r"\s*\([^)]*\)$", "", o) == value.lower()] or [i for i, o in enumerate(said) if re.match(r"\W*(other|autre)\b", o)]
    if q.get("levels"):
        for way in q["levels"]:
            if hits := [i for i, o in enumerate(said) if re.match(re.escape(way) + r"(?!\w)", o)]:
                return hits
        return []
    if q.get("months"):                        # 3.5 months: the longest offered that fits
        n = float((re.match(r"\d+(\.\d+)?", value) or ["0"])[0])
        offered = {i: int(m[1]) for i, o in enumerate(said) if (m := re.match(r"(?:at least (?:for )?)?(\d+) months?\b", o))}
        best = max((k for k in offered.values() if k <= n), default=None)
        return [i for i, k in offered.items() if k == best]
    if q.get("decimal"):
        return _decimal(float(value), said) if re.fullmatch(r"\d+(\.\d+)?", value) else []
    if q.get("id") == "availability":
        return later_than(said, value)
    return None


def _decimal(n: float, said: list[str]) -> list[int]:
    """3.92 in "3.9 +", "3.5 - 3.99", "3.0 or under", or a list of 4.0 / 3.9 / 3.8."""
    out = []
    for i, o in enumerate(said):
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", o)]
        if re.fullmatch(r"\d+(\.\d+)?( years?)?", o) and nums[0] == n:
            return [i]
        if len(nums) == 2:
            fits = min(nums) <= n <= max(nums)
        elif len(nums) != 1:
            fits = False
        elif re.search(r"\+|\b(or (higher|above|more)|above|over)\b", o):
            fits = n >= nums[0]
        elif re.search(r"\b(below|under|less|lower)\b", o):
            fits = n < nums[0]
        else:
            fits = nums[0] == int(n * 10) / 10
        if fits:
            out.append(i)
    return out


def in_months(month: str, year: str, said: list[str]) -> list[int]:
    """Options like "Jan - April 2030" with this month in them; without any, a plain "Other"."""
    want, out = (int(year), _MONTH.get(month[:3], 0)), []
    for i, o in enumerate(said):
        ends = re.findall(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*(\d{4})?", o)
        if len(ends) == 2 and ends[1][1]:
            (m1, y1), (m2, y2) = ends
            if (int(y1 or y2), _MONTH[m1]) <= want <= (int(y2), _MONTH[m2]):
                out.append(i)
    return out or [i for i, o in enumerate(said) if o == "other"]


def later_than(said: list[str], start: str, today: str | None = None) -> list[int]:
    """"More than 60 days after accepting", when the start date is further away than that."""
    for how in ("%m/%d/%Y", "%B %d, %Y"):
        try:
            days = (datetime.strptime(start.strip().title(), how).date() - (date.fromisoformat(today) if today else date.today())).days
            break
        except ValueError:
            days = 0
    return [i for i, o in enumerate(said) if (m := re.match(r"more than (\d+) days\b(?!.*\bwithin\b)", o.lower())) and days > int(m[1])]


# ---------------------------------------------------------------- files, and what the tracker knows about the job


def file_for(label: str) -> str | None:
    lab = (label or "").lower().strip(" *✱")
    if re.match(r"(resume|résumé|cv)\b", lab):
        return "cv"
    if lab.startswith(("cover letter", "lettre de motivation")):
        return "letter"
    return "transcript" if re.search(r"\btranscript\b", lab) and not re.match(r"(graduate|master)", lab) else None


def about_job(conn, opportunity_id: int) -> dict[str, str]:
    """Answers that differ per job: its country, an earlier application there, and whom the owner knows there. Someone
    counts when they answered a message, or are a Brown alum or earlier contact; one message without an answer doesn't."""
    r = conn.execute("SELECT o.org_id, o.location, g.name AS org FROM opportunities o LEFT JOIN organizations g ON g.id = o.org_id WHERE o.id = ?",
                     (opportunity_id,)).fetchone()
    out = {"job_country": job_country(r["location"]), "job_location": r["location"] or "", "applied_before": "No", "knows_someone": "No"}
    if conn.execute("SELECT 1 FROM opportunities WHERE org_id = ? AND id != ? AND status IN ('applied', 'interview', 'rejected', 'offer')",
                    (r["org_id"], opportunity_id)).fetchone():
        out["applied_before"] = "Yes"
    known = [p["name"] for p in conn.execute("SELECT * FROM people WHERE org_id = ? AND in_tracker = 1 ORDER BY id", (r["org_id"],))
             if p["name"].lower() != (r["org"] or "").lower()
             and (p["status"] in ("replied", "call booked") or re.search(r"brown|alum|previous", p["relationship"] or "", re.I)
                  or any(e.get("signal") == "brown" for e in json.loads(p["evidence_json"] or "[]")))]
    return out | ({"knows_someone": "Yes", "contact_name": ", ".join(known)} if known else {})
