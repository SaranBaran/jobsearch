"""The app's side of the Chrome extension (folder extension/): it fills in forms the app does not open itself (Workday,
Lever, Amazon, Personio, SmartRecruiters), in the owner's own Chrome, while the owner signs in, checks and presses Submit.

The extension sends the questions it sees; every answer is decided here, with the same rules as formfill (rule 1: only
approved answers, no guessing). The extension never gets the whole list of answers, only those a page asks for."""
from __future__ import annotations

import re
from urllib.parse import unquote, urlparse

from . import formfill as ff, formrules

ORIGIN = "chrome-extension://aeceolgkmoighjmggbcmfgejlainnffa"      # set by "key" in extension/manifest.json
SITES = ("myworkdayjobs.com", "myworkdaysite.com", "amazon.jobs", "lever.co", "jobs.personio.com", "jobs.personio.de", "jobs.smartrecruiters.com")


def _site(url: str) -> str | None:
    host = (urlparse(url or "").hostname or "").lower()
    if host in ("atoz.amazon", "atoz.amazon.work"):      # where amazon.jobs moved: the postings, and the form after signing in
        return "amazon.jobs"
    return next((s for s in SITES if host == s or host.endswith("." + s)), None)


def amazon_id(url: str) -> str:
    """The job's number in any Amazon address: /en/jobs/123/title, /jobs/123/apply, /jobs/job/123, /applications/123/apply."""
    m = re.search(r"/(?:jobs|job|applications)/(\d+)(?=/|$)", urlparse(url).path)
    return m[1] if m else ""


def works_on(url: str | None) -> bool:
    return bool(_site(url or ""))


def by_hand(url: str | None) -> str | None:
    """A site where the Apply button makes the CV and letter but the owner fills in the form: it is behind a login."""
    host = (urlparse(url or "").hostname or "").lower()
    return "Y Combinator" if host in ("ycombinator.com", "www.ycombinator.com") else None


def same_job(stored: str | None, page: str) -> bool:
    """Is the open page this job's application? Same site, and the posting's own id is a part of the page's path."""
    if not stored or _site(stored) is None or _site(stored) != _site(page):
        return False
    if re.search("workday|personio", _site(stored)) and urlparse(stored).hostname.lower() != (urlparse(page).hostname or "").lower():
        return False                                     # two companies can use the same number
    if _site(stored) == "amazon.jobs":
        return bool(amazon_id(stored)) and amazon_id(stored) == amazon_id(page)
    parts = lambda u: [unquote(p) for p in urlparse(u).path.split("/") if p]
    ids = [p for p in parts(stored) if p not in ("apply", "application") and re.search(r"\d", p)]
    return bool(ids) and ids[-1] in parts(page)


def _choose(f: dict, q: dict, answer: str, options: list[str], country: str = "") -> list[int]:
    """Which options to choose; [] unless every answer has exactly one."""
    multi = bool(f.get("multi"))
    if f.get("searched"):
        q = {**q, "or_other": False}
    if q.get("messages"):
        picks = ff._matching(q, answer, options)
        return picks if multi else picks[:1]
    if q.get("all"):
        if answer.lower() != "yes":
            return []
        if not multi:
            return ff._matching(q, answer, options)
        return [i for i, n in enumerate(options) if n and not re.match(r"(other|none|not)\b", ff._norm(n))]
    if q.get("id") == "location":
        hits = [[i for i, o in enumerate(options) if ff._norm(o) == ff._norm(answer) or ff.same_place(answer, o)]
                or ff._matching({"country": True}, country, options)]
    elif q.get("id") == "phone_code":                       # "+1" is several countries: only the one the owner lives in
        code = re.compile(rf"{re.escape(answer)}(?!\d)")
        hits = [[i for i, o in enumerate(options) if code.search(o) and country and country.lower() in o.lower()]]
    elif ff.by_rule(q):
        hits = [ff._matching(q, v, options) for v in answer.split("; ")]
    else:
        hits = [[i for i, o in enumerate(options) if ff._norm(o) == ff._norm(v)] for v in answer.split("; ")]
    picks = sorted({h[0] for h in hits}) if all(len(h) == 1 for h in hits) else []
    return picks if multi or len(picks) == 1 else []


def code_apart(fields: list[dict]) -> bool:
    """Does this page ask for the phone's country code in a box of its own?"""
    return any(ff.answer_for(str(f.get("label") or ""), {"phone_code": "yes"}) for f in fields)


def reply(f: dict, answers: dict[str, str], *, learned: dict[str, str], why: str, project: str, org: str,
          code_apart: bool = False) -> dict | None:
    """What to do with one question {label, kind, hint, max, multi, options}: {"text"}, {"pick": [option numbers]},
    {"file": "cv" | "letter"}, {"search": what to type}, {"open": True} (open the menu and send its options), or None: it is the owner's.
    code_apart: the page has its own box for the phone's country code, so the number goes in without it."""
    label, kind = str(f.get("label") or ""), f.get("kind")
    if ff.about_her_ai_use(label):
        return None
    if kind == "search":                                  # type, then choose from the list: country, school, place, how they heard
        asked = ff._question(label, answers)[1].get("id")
        if asked == "heard" and answers.get("heard"):
            return {"search": ""}                         # nothing to type: the list opens by itself
        words = answers.get({"phone_code": "country", "country": "country", "school": "school", "citizenship": "citizenship",
                             "location": "city"}.get(asked, ""))
        return {"search": words} if words else None
    if kind not in ("text", "long", "date", "menu", "choice", "file"):
        return None
    if kind == "file":
        which = formrules.file_for(label)
        return {"file": which} if which else None
    room = int(f.get("max") or 0)
    fits = lambda text: not 0 < room < len(text)
    if why and (kind in ("long", "text") and ff.asks_why(label) or kind == "long" and ff.asks_about_her(label) and not ff.known(learned, label, org)):
        return {"text": why} if fits(why) else None
    known = ff.known(learned, label, org)
    answer, q = ff._question(ff._label(f), answers)
    if mine := learned.get(ff._for_org(label, org)):      # what she typed for this company, word for word
        answer, q = None, {}
    if q.get("required") and not f.get("required"):
        return None                                       # an agreement the form does not insist on is the owner's
    if kind in ("menu", "choice"):
        answer = answer or known
        if not answer:
            return None
        if f.get("options") is None:
            return {"open": True}
        picks = _choose(f, q, answer, [str(o) for o in f["options"]], answers.get("country", ""))
        return {"pick": picks} if picks else None
    if answer and not ff.says_enough(label, answer):
        answer = None
    if f.get("number") and not mine:
        answer = formrules.as_number(label, q, answer, answers)
    elif kind == "text":
        answer = formrules.in_words(q, answer, answers)
    if kind == "long":
        hint = str(f.get("hint") or "")
        text = known or answer or ((answers.get("project") or project) if ff.asks_project(label, hint) else "")
        if len((text or "").split()) > (ff._word_limit(f"{label} {hint}") or 10_000):
            return None
    else:
        text = answer or known
        if code_apart and text and q.get("id") == "phone":
            text = re.sub(r"\D", "", text.removeprefix(answers.get("phone_code", "")))
    if kind == "date" and text and q.get("month"):        # "May 2030" -> no day: that box, if there is one, is the owner's
        month, _, year = text.partition(" ")
        months = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
        text = f"{months.index(month[:3].lower()) + 1:02d}//{year}" if month[:3].lower() in months else ""
    return {"text": text} if text and fits(text) else None
