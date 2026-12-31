"""Form questions whose answer depends on their wording, on the job, or on the options offered: work permits per country,
languages, required "I agree" boxes, GPA and date ranges, and whom the owner knows at the company.

The owner's own answers come from data/answers.yaml like all others; with none there, nothing here answers. What to match
is in config/form_questions.yaml where plain words are enough."""
from __future__ import annotations

import json
import re
from datetime import date, datetime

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


# ---------------------------------------------------------------- languages ("English (C2), German (B1)")

_LANGUAGES = ("english german french dutch spanish italian portuguese arabic chinese mandarin cantonese russian turkish kurdish japanese korean "
              "polish swedish danish norwegian finnish hebrew hindi greek czech").split()
# How forms say a level, the most exact way first.
_LEVELS = {"c2": ["c2", "fluent", "full professional", "native/bilingual", "bilingual", "advanced", "proficient"], "c1": ["c1", "advanced", "fluent", "full professional"],
           "b2": ["b2", "upper intermediate", "intermediate", "professional working"], "b1": ["b1", "intermediate", "conversational", "limited working"],
           "a2": ["a2", "beginner", "elementary", "basic"], "a1": ["a1", "beginner", "basic"], "proficient": ["proficient", "advanced"],
           "native": ["native", "mother tongue", "native/bilingual", "c2", "fluent"], "none": ["none", "no knowledge", "not at all", "no proficiency"]}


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


def decide(label: str, answers: dict) -> tuple[str | None, dict] | None:
    """(answer or None, how to find it among options), or None when form_questions.yaml should decide."""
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
        return [i for i, o in enumerate(said) if re.sub(r"\s*\([^)]*\)$", "", o) == value.lower()] or [i for i, o in enumerate(said) if re.match(r"other\b", o)]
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
    out = {"job_country": job_country(r["location"]), "applied_before": "No", "knows_someone": "No"}
    if conn.execute("SELECT 1 FROM opportunities WHERE org_id = ? AND id != ? AND status IN ('applied', 'interview', 'rejected', 'offer')",
                    (r["org_id"], opportunity_id)).fetchone():
        out["applied_before"] = "Yes"
    known = [p["name"] for p in conn.execute("SELECT * FROM people WHERE org_id = ? AND in_tracker = 1 ORDER BY id", (r["org_id"],))
             if p["name"].lower() != (r["org"] or "").lower()
             and (p["status"] in ("replied", "call booked") or re.search(r"brown|alum|previous", p["relationship"] or "", re.I)
                  or any(e.get("signal") == "brown" for e in json.loads(p["evidence_json"] or "[]")))]
    return out | ({"knows_someone": "Yes", "contact_name": ", ".join(known)} if known else {})
