"""Stage 10, first half: fill in a Greenhouse or Ashby application form in a Chrome window, and stop there.

The owner reads the form, completes what is left and presses Submit herself: nothing here clicks a submit button or
presses Enter. Answers come only from data/answers.yaml (typed by the owner on /answers). "Motivation" / "why us?"
questions get the Why text the owner approved for that job on Today, "biggest technical achievement" questions get one of
the owner's approved stories, and the page says to read both. Personal questions (gender, ethnicity...) get only what the
owner chose on the Answers page. Anything without a clear answer is left alone and outlined in orange. What the owner types there is remembered for the next form once it is submitted
(data/learned_answers.yaml), except personal questions and ones whose answer depends on the job.
"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import yaml

from ..config import ROOT, settings
from . import formrules

SITES = {"job-boards.greenhouse.io": "greenhouse", "boards.greenhouse.io": "greenhouse",
         "job-boards.eu.greenhouse.io": "greenhouse", "jobs.ashbyhq.com": "ashby"}
_AI = r"\b(AI|A\.I\.|artificial intelligence|ChatGPT|LLMs?|(large )?language models?)\b"
_NO = r"\b([Dd]o not|[Dd]on[’']t|not (allowed|permitted|accept\w*|be considered)|[Rr]efrain|prohibited|[Ww]ithout|disqualif\w+)\b"
_NO_AI = re.compile(rf"{_NO}[^.!?\n]{{0,80}}{_AI}|{_AI}[^.!?\n]{{0,80}}{_NO}")


class FormError(Exception):
    """Why a form cannot be filled in, as a sentence for the page."""


def site(url: str | None) -> str | None:
    """'greenhouse', 'ashby' or None (not a form this can fill)."""
    u = urlparse(url or "")
    return SITES.get((u.hostname or "").lower()) if u.scheme == "https" else None


def form_url(url: str) -> str:
    """The page with the form: Ashby keeps it at <posting>/application."""
    if site(url) != "ashby":
        return url
    base = url.split("?")[0].split("#")[0].rstrip("/")
    return base if base.endswith("/application") else base + "/application"


# "We don't treat AI as a demo", "We do not expect expertise in AI": about the company or the skills, not a ban.
_NOT_A_BAN = re.compile(r"\bwe (do not|don[’']t) (treat|see|view)\b"
                        r"|\bwe (do not|don[’']t) expect\b.*\b(expertise|experience|knowledge|background)\b", re.I)


def forbids_ai(text: str | None) -> bool:
    return bool(ai_rule(text))


def about_her_ai_use(label: str | None) -> bool:
    """A box where the owner states whether she used AI, or that the work is her own: only she can say that."""
    label = label or ""
    return forbids_ai(label) or bool(re.search(rf"\b(not|never|without|no|(did|have|has|was|were|do|does)n[’']t)\b(?! (need|have) to\b).{{0,60}}{_AI}", label, re.I)
                                     or re.search(r"\bmy own (work|words|writing)\b|\b(AI|artificial intelligence) (use|usage)? ?(policy|guidelines|rules|statement)\b"
                                               rf"|\b(did|have) you\b.{{0,40}}\bused?\b.{{0,40}}{_AI}.{{0,60}}\b(appl\w+|answers?|responses?|letter|resume|cv)\b", label, re.I))


def ai_rule(text: str | None) -> str:
    """The sentence in which a posting asks applicants not to use AI, or "". Errs towards finding one: it is shown to the
    owner, who decides (2026-12-31: the app still does the whole application). A sentence only about using it during
    interviews says nothing about the application; one that names any part of applying does."""
    text = text or ""
    for m in _NO_AI.finditer(text):
        start = max(text.rfind(c, 0, m.start()) for c in ".!?\n") + 1
        sentence = re.split(r"[.!?\n]", text[start:], maxsplit=1)[0]
        harmless = re.search(r"\b(during|in) ((the|an|any|our|your|live|video|phone|technical) )*interviews?\b", sentence, re.I) or (
            _NOT_A_BAN.search(sentence) and len(re.findall(_NO, sentence)) == 1)
        if not harmless or re.search(
                r"\b(appl(y|ying|ications?)|cover letters?|letters?|resumes?|cvs?|essays?|answers?|responses?|written|writing|process|stages?"
                r"|submissions?|submit\w*|assignments?|assessments?|take[- ]?home|statements?|motivation|materials|tests?|exercises?|challenges?)\b", sentence, re.I):
            return " ".join(sentence.split())[:240]
    return ""


# ---------------------------------------------------------------- answers


_read: dict = {}                               # the list as last read, and when the file was changed then


def questions() -> list[dict]:
    """config/form_questions.yaml; read again when it changes (a form asks for it once per question)."""
    p = ROOT / "config" / "form_questions.yaml"
    changed = p.stat().st_mtime_ns
    if _read.get("changed") != changed:
        _read.update(changed=changed, questions=yaml.safe_load(p.read_text(encoding="utf-8")))
    return _read["questions"]


def transcript_path() -> Path:
    return ROOT / settings.get("forms", {}).get("transcript", "data/transcript.pdf")


def answers_path() -> Path:
    return ROOT / settings.get("forms", {}).get("answers", "data/answers.yaml")


def load_answers(path: Path | None = None) -> dict[str, str]:
    p = Path(path or answers_path())
    raw = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}
    return {k: str(v).strip() for k, v in raw.items() if str(v or "").strip()}


def save_answers(new: dict[str, str], path: Path | None = None) -> None:
    p = Path(path or answers_path())
    known = {q["id"] for q in questions()}
    data = {k: v.strip() for k, v in new.items() if k in known and v.strip()}
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text("# Your answers for application forms. Edit them on the app's Answers page.\n"
                   + yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    tmp.replace(p)


def _norm(label: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*✱]|\((optional|required)\)", " ", label.lower())).strip(" :?.")


def _has(part: str, label: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(part.strip())}(?!\w)", label) is not None


def answer_for(label: str, answers: dict[str, str], qs: list[dict] | None = None) -> str | None:
    """The owner's answer to a form question, or None when there is none or it is not clear which one."""
    return _question(label, answers, qs)[0]


def _question(label: str, answers: dict[str, str], qs: list[dict] | None = None) -> tuple[str | None, dict]:
    """answer_for, and the entry of form_questions.yaml it came from."""
    if qs is None and (ruled := formrules.decide(re.sub(r"[*✱]", "", label or ""), answers)) is not None:
        return ruled if ruled[0] else (None, {})
    lab = _norm(label)
    found, entry, spare = set(), {}, {}
    for q in qs if qs is not None else questions():
        hit = lab in q.get("exact", []) or any(all(_has(p, lab) for p in m.split(" + ")) for m in q.get("match", []))
        if hit and not any(_has(n, lab) for n in q.get("not", [])):
            if q.get("fallback"):
                spare = q
                continue
            found.add(answers.get(q["id"]))
            entry = q
    if not found and spare:
        found, entry = {answers.get(spare["id"])}, spare
    if entry.get("all"):                       # when only one place can be chosen
        entry = {**entry, "order": answers.get("location_order", ""), "job_location": answers.get("job_location", "")}
    return (found.pop(), entry) if len(found) == 1 else (None, {})


def _label(f: dict) -> str:
    """A box called only "Phone" with "Yes - send me text messages" in it asks about messages."""
    label = str(f.get("label") or "")
    if f.get("tel"):
        return label if re.search(r"emergency|reference|extension|code|whatsapp|work|manager|parent", label, re.I) else "Phone"
    return f"{label} (sms)" if any(re.search(r"\b(sms|whatsapp|text messages)\b", str(o), re.I) for o in f.get("options") or []) else label


def says_enough(label: str, answer: str) -> bool:
    """A bare "Yes" or "No" in a text box only answers a yes/no question that asks for nothing more."""
    return answer.lower() not in ("yes", "no") or bool(
        re.search(r"(^|[.?!:,] )(are|is|do|does|did|will|would|can|could|have|has|may) (you|we|they|your)\b", (label or "").strip(), re.I)
        and not re.search(r"\b(if (yes|so)|explain|describe|specify|share|list|details?|which|how|what|why|when)\b", label, re.I))


def for_job(answers: dict[str, str], posting_text: str | None, about: dict[str, str] | None = None) -> dict[str, str]:
    """The answers for one job: the owner has several current places, and "current company" is the one that fits it.
    about: formrules.about_job, used only for an owner who has answered at least something."""
    answers = {**answers, **(about or {})} if answers else answers
    from . import coverletter, tailor
    hits = {k: tailor.keyword_count(posting_text or "", coverletter._PROJECT_KINDS[k]) for k in ("rights", "graphics")}
    kind = max(hits, key=hits.get)
    company = answers.get(f"company_{kind}") if hits[kind] >= 2 else None
    return {**answers, "company": company} if company else answers


PREFER_NOT = "Prefer not to answer"
# Countries that forms spell in more than one way.
_SAME_COUNTRY = [{"united states", "united states of america", "usa", "us", "u.s", "u.s.a", "american"}, {"czechia", "czech republic"},
                 {"turkey", "türkiye", "turkiye", "turkish"}, {"netherlands", "the netherlands"}, {"south korea", "korea, republic of"}]


def by_rule(q: dict) -> bool:
    """Is its option found by _matching, not only by the same words?"""
    return q.get("id") == "availability" or any(q.get(k) for k in ("options", "number", "pick", "month", "country", "yesno", "levels", "decimal", "messages", "or_other", "months", "all"))
_DECLINE = ["i prefer not", "prefer not", "decline", "i decline", "i don't wish", "i do not wish", "i don't want", "i do not want"]


def _matching(q: dict, value: str, offered: list[str]) -> list[int]:
    """Which offered options say this menu answer, in the form's own words ("Woman" -> "Female")."""
    said = [_norm(o).replace("\u2019", "'").replace("\u2013", "-") for o in offered]
    if (ruled := formrules.match(q, value, said)) is not None:
        return ruled
    if q.get("pick"):                          # the owner doesn't mind which, as long as it names no person or event
        ok = [i for i, o in enumerate(said) if o and not any(_has(w, o) for w in q["avoid"])]
        return next(([i] for w in [_norm(value), *q["pick"]] for i in ok if _has(w, said[i])), ok[:1])
    if q.get("country"):
        names = next((c for c in _SAME_COUNTRY if _norm(value) in c), {_norm(value)})
        hits = [i for i, o in enumerate(said) if o in names or names & {x.strip() for x in re.split(r"[()/]", o)}]
        return hits or [i for i, o in enumerate(said) if q.get("or_outside_eu") and re.match(r"(non-eu|outside (of )?(the )?eu)\b", o)]
    if q.get("month"):                         # "May 2030" is also "Spring 2030", or "2030" where only years are offered
        month, _, year = _norm(value).partition(" ")
        spring = month in ("march", "april", "may", "june")
        for fits in (lambda o: o == f"{month} {year}", lambda o: _has(month, o) and _has(year, o),
                     lambda o: spring and _has("spring", o) and _has(year, o), lambda o: o == year):
            if hits := [i for i, o in enumerate(said) if fits(o)]:
                return hits
        return formrules.in_months(month, year, said)
    if q.get("number") and value.isdigit():
        return [i for i, o in enumerate(said) if _in_range(int(value), o)]
    ways = _DECLINE if value == PREFER_NOT else q.get("options", {}).get(value, [value])
    hits = [i for i, o in enumerate(said) if any(re.match(re.escape(_norm(w)) + r"(?!\w)", o) for w in ways)]
    if not hits and value != PREFER_NOT:
        plain = {k: v for k, v in q.items() if k != "otherwise"}
        hits = next((h for other in q.get("otherwise", []) if (h := _matching(plain, other, offered))), [])
    return hits


def _in_range(n: int, option: str) -> bool:
    """Is 22 in "18-24", "under 30" or "22 or older"?"""
    if m := re.fullmatch(r"(\d+)\s*(?:-|to)\s*(\d+)( years.*)?", option):
        return int(m[1]) <= n <= int(m[2])
    if m := re.match(r"(?:under|below|less than|younger than) (\d+)", option):
        return n < int(m[1])
    if m := re.match(r"(?:over|above|older than) (\d+)", option):
        return n > int(m[1])
    m = re.match(r"(\d+)\s*(\+|or older|or over|and over|and older|or above)", option)
    return bool(m) and n >= int(m[1])


_WHY = re.compile(r"(your )?motivation( letter| statement)?|what motivates you to (apply|join|work)\b.*"
                  r"|why (do|would) you (want|like) to (work|join|apply|intern|be)\b.*|why are you (interested|applying)\b.*"
                  r"|why (this|our) (role|job|position|internship|company|team)|why us"
                  r"|what interests you (about|in) (?!our work)[^?]*")
_WHY_ORG = re.compile(r"^\s*Why [A-Z]\w*(?: [A-Z]\w*){0,2}\s*\?")          # "Why Org A?"
_MORE = re.compile(r"\b(and|also) (what|how|which|describe|tell|share|give|explain|list)\b|\?.*\w|\. \w")


def asks_why(label: str) -> bool:
    """Is this only "why this job / company"? A question that asks for something else too is the owner's."""
    text = re.sub(r"[*✱]", "", label or "").strip()
    return bool((_WHY.fullmatch(_norm(label or "")) or _WHY_ORG.match(text)) and not _MORE.search(text))


_ABOUT = re.compile(r"(please )?((tell us|write|share)( something| a little| a bit| a few words| more)*( about)?|introduce|describe) (you|yourself)|about (you|yourself)")


def asks_about_her(label: str) -> bool:
    """"Tell us about yourself": the Why begins with who she is and what drew her to the job. She reads it before sending."""
    return bool(_ABOUT.fullmatch(_norm(label or "")))


_PROJECT = re.compile(r"technical (achievement|accomplishment)"
                      r"|\b(describe|tell|share|provide|give|examples?|hearing|what is|what was|what's)\b.{0,60}\b(proud(est)?|impressive|extraordinary|exciting"
                      r"|significant|challenging|ambitious|biggest|favou?rite)\b"
                      r"|\b(project|something)\b.{0,60}\b(proud|impressive|exciting|built)\b", re.I | re.S)
_DONE = re.compile(r"\b(achievements?|accomplishments?|projects?|you(['’]ve| have)? (done|built|created|made))\b", re.I)
_ASKS_MORE = re.compile(r"\b(why|how|differently|learn(ed|t)?|conflict|team ?mates?|mistake|fail\w*|would you|with our team|publications?)\b", re.I)


def asks_project(label: str, hint: str = "") -> bool:
    """Is this only "tell us about something you built"? hint = the smaller text under the question. A question that
    also asks why, how, or what went wrong is the owner's."""
    text = f"{label or ''} {hint or ''}"
    return bool(_PROJECT.search(text) and _DONE.search(text) and not _ASKS_MORE.search(text))


def _word_limit(text: str) -> int | None:
    m = re.search(r"\b(\d{1,4})\s*(?:-\s*(\d{1,4})\s*)?words?\b", text)
    return int(m.group(2) or m.group(1)) if m else None


# ---------------------------------------------------------------- answers learned from the owner

_PERSONAL = re.compile(r"gender|sexual|orientation|transgender|pronoun|ethnic|\brace\b|racial|hispanic|latin[oax]|veteran|disab"
                       r"|religio|\bage\b|birth|marital|pregnan|communit|criminal|convict|health|salary history|passport|social security", re.I)
_PERMIT = re.compile(r"sponsor|authori[sz]|eligible to work|entitled to work|right to work|visa|work permit", re.I)
_COUNTRY = re.compile(r"\b(united states|u\.?s\.?a?|united kingdom|uk|canada|germany|france|switzerland|netherlands|eu|europe\w*)\b", re.I)
_THIS_JOB = re.compile(r"\b(office|in[- ]person|on[- ]?site|relocat\w*|location|located|timeline|available|availability|start(ing)? date|duration"
                       r"|\d+[- ](week|month)s?|this (role|position|job|internship)|same position|referr\w*)\b", re.I)


# Consent is a new promise each time; pay, how you heard and what excites you differ per company.
_EACH_TIME = re.compile(r"consent|certify|\bagree|confirm|acknowledge|\bterms\b|privacy|salary|compensation|\bpay\b|\bhear\b|\bappl(y|ied|ying)\b"
                        r"|\bour\b|motivat|excite|draws you|references?\b", re.I)


# Never kept, wherever it is typed: a promise is made anew each time, and numbers that identify her don't belong in a file.
_PROMISE = re.compile(r"consent|certify|\bagree|confirm|acknowledge|\bterms\b|privacy|signature", re.I)
_SECRET = re.compile(r"social security|\bssn\b|passport|national (id|insurance)|\btax (id|number)|\biban\b|bank|credit card|password", re.I)


def learned_path() -> Path:
    return ROOT / settings.get("forms", {}).get("learned", "data/learned_answers.yaml")


def _ask(label: str, org: str = "") -> str:
    """The question as it is remembered: "How did you hear about Example?" -> "how did you hear about us"."""
    first = (org or "").split()[:1]
    for name in (org, *(w for w in first if len(w) > 3)):
        if name:
            label = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "us", label or "", flags=re.I)
    return _norm(label or "")


def learnable(label: str, kind: str, org: str = "") -> str | None:
    """The key to remember this question under, or None: the answer changes from job to job."""
    if not _norm(label or "") or kind == "file" or _SECRET.search(label) or _THIS_JOB.search(label) \
            or _EACH_TIME.search(label) or asks_why(label):
        return None
    if _PERMIT.search(label) and not _COUNTRY.search(label):
        return None
    return _ask(label, org)


def _for_org(label: str, org: str) -> str:
    """The key of an answer that only fits one company."""
    return f"{_ask(label, org)} (for {org})"


def known(learned: dict, label: str, org: str = "") -> str | None:
    """The remembered answer to this question: the one for this company first."""
    return learned.get(_for_org(label, org)) or learned.get(_ask(label, org))


def remember(label: str, kind: str, answer: str, org: str, general: bool) -> None:
    """Keep an answer the app wrote, so the same box needs no model next time. Editable on the Answers page."""
    learn({(general and learnable(label, kind, org)) or _for_org(label, org): answer})


def to_keep(typed: list[dict], answers: dict, org: str = "") -> dict[str, str]:
    """What the owner typed or changed on a form ([{label, kind, value}]) as remembered answers. One that changes from job
    to job, names the company, or differs from her answer on the Answers page is kept for this company only. Not kept:
    why this job (each job has its own), promises, statements about AI, a work permit without its country."""
    out = {}
    for t in typed:
        label, kind, value = (str(t.get(k) or "").strip() for k in ("label", "kind", "value"))
        if not value or not _norm(label) or kind == "file" or asks_why(label) or about_her_ai_use(label) or _PROMISE.search(label) \
                or _SECRET.search(label) or (_PERMIT.search(label) and not _COUNTRY.search(label)):
            continue
        key = learnable(label, kind, org)
        if answer_for(label, answers) is not None or (kind == "long" and _ask(value, org) != _norm(value)):
            key = None
        if key or org:
            out[key or _for_org(label, org)] = value
    return out


_learned_lock = threading.RLock()     # answers are saved from several threads; Windows refuses to replace a file while it is read


def load_learned(path: Path | None = None) -> dict[str, str]:
    p = Path(path or learned_path())
    with _learned_lock:
        return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}


def learn(new: dict[str, str], path: Path | None = None, forget: bool = False) -> None:
    """Add or change remembered answers; with forget, an empty answer removes its question."""
    p = Path(path or learned_path())
    with _learned_lock:
        data = load_learned(p)
        for k, v in new.items():
            if str(v or "").strip():
                data[k] = str(v).strip()
            elif forget:
                data.pop(k, None)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text("# Answers you typed into application forms, used again for the same question. Edit on the Answers page.\n"
                       + yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
        tmp.replace(p)


# ---------------------------------------------------------------- the browser

# Lists the form's questions and tags each control with data-js-field so it can be found again.
_SCAN = r"""() => {
  const out = [], seen = new Set();
  const text = e => (e ? e.innerText : "").replace(/\s+/g, " ").trim();
  const add = (el, label, kind, box) => {
    if (seen.has(el)) return; seen.add(el);
    el.setAttribute("data-js-field", out.length); (box || el).setAttribute("data-js-box", out.length);
    const hint = box && box.querySelector(".ashby-application-form-question-description, [id$=-description]");
    const own = box && box.querySelector("label, legend");
    out.push({n: out.length, label, kind, id: el.id || "", hint: text(hint), tel: el.type === "tel", number: el.type === "number",
      required: /[*✱]/.test(label) || /required/i.test((own && own.className) || "") || !!el.required || el.getAttribute("aria-required") === "true"
        || !!(box && box.querySelector("[required], [aria-required=true]")),
      options: box ? [...box.querySelectorAll("input[type=radio], input[type=checkbox]")].map(e => text(e.labels && e.labels[0])) : []});
  };
  const kindOf = el => el.type === "file" ? "file" : el.tagName === "TEXTAREA" ? "long"
    : el.getAttribute("role") === "combobox" ? "combo" : "text";
  const ashby = document.querySelectorAll(
    ".ashby-application-form-field-entry, .ashby-application-form-input-checkbox-group, .ashby-application-form-input-radio-group");
  if (ashby.length) {
    for (const box of ashby) {
      const label = text(box.querySelector("label"));
      const yes = box.querySelector("button[data-option]");
      if (yes) { add(yes.parentElement, label, "yesno", box); continue; }
      const tel = box.querySelector("input[type=tel]");           // may share its box with "Yes - send me text messages"
      if (tel) add(tel, label, "text", tel);
      if (box.querySelector("input[type=radio], input[type=checkbox]")) { add(box, label, "choice", box); continue; }
      if (tel) continue;
      const el = box.querySelector("input, textarea");
      if (el) add(el, label, box.querySelector(".react-datepicker-wrapper") ? "date" : kindOf(el), box);
    }
    return out;
  }
  const form = document.querySelector("#application-form") || document.querySelector("form");
  if (!form) return out;
  for (const el of form.querySelectorAll("input, textarea")) {
    if (["hidden", "submit", "button"].includes(el.type) || el.getAttribute("aria-hidden") === "true" || !el.id) continue;
    if (el.closest(".phone-input") && el.type !== "tel") continue;      // the country list next to the phone number
    const box = el.closest(".field-wrapper, .select__container") || el.parentElement;
    let label = text(el.labels && el.labels[0]);
    if (el.type === "file") label = {resume: "Resume", cover_letter: "Cover Letter"}[el.id]
      || text(box.querySelector("label:not(.visually-hidden), .label, legend"));
    if (["radio", "checkbox"].includes(el.type)) {            // the question is in the legend, each label is one answer
      const group = el.closest("fieldset"), legend = group && text(group.querySelector("legend"));
      if (legend) add(group, legend, "choice", box); else add(el, label, "choice", box);
      continue;
    }
    add(el, label, kindOf(el), box);
  }
  return out;
}"""


def same_place(answer: str, option: str) -> bool:
    """"Springfield, RI, United States" is "Springfield, Rhode Island, United States"."""
    a, b = ([re.sub(r"^(usa|us|u\.s|u\.s\.a)$", "united states", _norm(x)) for x in s.split(",")] for s in (answer, option))
    if len(a) < 2 or len(a) != len(b):
        return False
    short = lambda x, y: len(x) == 2 and x == "".join(w[0] for w in y.split())
    return all(x == y or (0 < i and short(x, y)) for i, (x, y) in enumerate(zip(a, b)))


def _pick(page, el, answer: str) -> bool:
    """Choose the option that says the answer; close the list when there is none, or more than one."""
    el.click()
    el.fill(answer)
    for typed_city in (False, True):
        if typed_city:                         # some lists only know the city, typed key by key
            if "," not in answer:
                break
            el.fill("")
            el.press_sequentially(answer.split(",")[0], delay=40)
        for _ in range(3 if "," in answer and not typed_city else 10):     # long lists are searched on the site's server
            page.wait_for_timeout(500)
            options = [(o, o.inner_text()) for o in page.locator("[role=option]:visible").all()]
            hits = [o for o, t in options if _norm(t) == _norm(answer)] or [o for o, t in options if same_place(answer, t)]
            if len(hits) == 1:
                hits[0].click()
                return True
    el.fill("")
    page.keyboard.press("Escape")
    return False


def _pick_other(page, el) -> bool:
    """The "Other" of a long list (schools) that does not have the owner's."""
    for word in ("Other", "Autre"):
        el.click()
        el.fill(word)
        for _ in range(6):
            page.wait_for_timeout(500)
            hits = [o for o in page.locator("[role=option]:visible").all() if re.fullmatch(r"\W*(other|autre)\W*", o.inner_text().strip().lower())]
            if len(hits) == 1:
                hits[0].click()
                return True
    el.fill("")
    page.keyboard.press("Escape")
    return False


def _choose(el, wanted: list[str]) -> bool:
    """Tick exactly these options of a checkbox / radio question; nothing when one of them is not offered."""
    options = {_norm(o.evaluate("e => e.labels && e.labels[0] ? e.labels[0].innerText : ''")): o
               for o in el.locator("input[type=radio], input[type=checkbox]").all()}
    if not wanted or any(_norm(w) not in options for w in wanted):
        return False
    for w in wanted:
        options[_norm(w)].check(force=True)
    return True


def _choose_known(el, q: dict, answer: str) -> bool:
    """A radio / checkbox question from form_questions.yaml: every location, or a menu answer in the form's words.
    Nothing is ticked unless each answer has exactly one option."""
    boxes = el.locator("input[type=radio], input[type=checkbox]").all()
    names = [b.evaluate("e => e.labels && e.labels[0] ? e.labels[0].innerText : ''") for b in boxes]
    if q.get("messages"):
        picks = _matching(q, answer, names)
        picks = picks[:1] if boxes[0].get_attribute("type") == "radio" else picks
    elif q.get("all"):
        if answer.lower() != "yes":
            return False
        one = any(b.get_attribute("type") != "checkbox" for b in boxes)
        picks = _matching(q, answer, names) if one else [i for i, n in enumerate(names) if n and not re.match(r"(other|none|not)\b", _norm(n))]
    elif by_rule(q):
        hits = [_matching(q, v, names) for v in answer.split("; ")]
        picks = sorted({h[0] for h in hits}) if all(len(h) == 1 for h in hits) else []
        if len(picks) > 1 and boxes[0].get_attribute("type") == "radio":
            return False
    else:
        return _choose(el, [answer])
    for i in picks:
        boxes[i].check(force=True)
    return bool(picks)


def _fill_one(page, f: dict, answers: dict, files: dict[str, Path], why: str, project: str, learned: dict, org: str) -> bool:
    el = page.locator(f'[data-js-field="{f["n"]}"]')
    if about_her_ai_use(f["label"]):
        return False
    if f["kind"] == "file":
        path = files.get(formrules.file_for(f["label"]))
        if path:
            el.set_input_files(str(path))
        return bool(path)
    if why and (f["kind"] in ("long", "text") and asks_why(f["label"]) or f["kind"] == "long" and asks_about_her(f["label"]) and not known(learned, f["label"], org)):
        if 0 < (el.evaluate("e => e.maxLength") or 0) < len(why):
            return False                       # too long for this box: never cut it
        el.fill(why)
        return True
    known_ = known(learned, f["label"], org)
    answer, q = _question(_label(f), answers)
    if mine := learned.get(_for_org(f["label"], org)):     # what she typed for this company, word for word
        answer, q = None, {}
    if q.get("required") and not f.get("required"):
        return False
    if f["kind"] in ("text", "long") and answer and not says_enough(f["label"], answer):
        answer = None
    if f.get("number") and not mine:
        answer = formrules.as_number(f["label"], q, answer, answers)
    elif f["kind"] == "text":
        answer = formrules.in_words(q, answer, answers)
    if f["kind"] == "choice" and answer:
        return _choose_known(el, q, answer)
    if f["kind"] == "choice":
        return bool(known_) and _choose(el, known_.split("; "))
    if f["kind"] == "long":
        ask = f"{f['label']} {f.get('hint', '')}"
        text = known_ or answer or (project if asks_project(f["label"], f.get("hint", "")) else "")
        room = el.evaluate("e => e.maxLength") or 0
        if not text or 0 < room < len(text) or len(text.split()) > (_word_limit(ask) or 10_000):
            return False
        el.fill(text)
        return True
    answer = answer or known_
    if not answer:
        return False
    if f["kind"] == "yesno":
        btn = el.locator(f'button[data-option="{answer.lower()}"]') if answer.lower() in ("yes", "no") else None
        if btn is None:
            return False
        btn.click()
        return btn.get_attribute("aria-pressed") == "true"
    if f["kind"] == "combo" and by_rule(q) and not q.get("or_other"):     # a school is typed and searched for
        values = answer.split("; ")
        if len(values) > 1 and not el.evaluate("e => !!e.closest('[class*=is-multi]')"):
            return False                       # only one can be chosen here: the owner decides which
        for v in values:
            el.click()
            page.wait_for_timeout(500)
            offered = page.locator("[role=option]:visible").all()
            hits = _matching(q, v, [o.inner_text() for o in offered])
            if len(hits) != 1:
                page.keyboard.press("Escape")
                return False
            offered[hits[0]].click()
        return True
    if f["kind"] == "combo":
        return _pick(page, el, answer) or bool(q.get("or_other")) and _pick_other(page, el)
    if f["kind"] == "date" and q.get("month"):
        return False                           # it wants a day, and there is none
    el.fill(answer)
    if f["kind"] == "date":
        page.keyboard.press("Escape")          # closes the calendar
    return True                                # fill() checks what the page still holds, and tries again


# Is the control still holding something? (Greenhouse shows a chosen option or file next to the input, not in it.)
_HOLDS = """n => {
  const el = document.querySelector(`[data-js-field="${n}"]`), box = document.querySelector(`[data-js-box="${n}"]`);
  if (!box) return false;
  if (box.querySelector('button[aria-pressed="true"]')) return true;
  if (el && el.type === "file" && el.files.length) return true;
  if (el && el.type !== "file" && box.querySelector("input:checked")) return true;
  if (el && el.getAttribute("role") !== "combobox" && el.type !== "file") return !!(el.value || "").trim();
  if (el && el.getAttribute("role") === "combobox") return !!(el.value || el.dataset.chosen || box.querySelector("[class*=single-value], [class*=multi-value]"));
  return /\\.(docx|pdf)/i.test(box.innerText);
}"""

# What a question's box holds now, as text.
_VALUE = r"""const value = box => {
  const el = box.matches("[data-js-field]") ? box : box.querySelector("[data-js-field]") || box, text = e => (e ? e.innerText : "").replace(/\s+/g, " ").trim();
  const on = [...box.querySelectorAll("input:checked")].map(e => text(e.labels && e.labels[0])).filter(Boolean);
  const yes = box.querySelector('button[aria-pressed="true"]');
  return yes ? text(yes) : on.length ? on.join("; ")
    : el.getAttribute("role") === "combobox" ? text(box.querySelector("[class*=single-value], [class*=multi-value]")) || el.value || "" : el.value || "";
};"""
# Remember each question on its box, and what the app left in it.
_MARK = "fields => {" + _VALUE + r"""
  for (const f of fields) {
    const b = document.querySelector(`[data-js-box="${f.n}"]`);
    if (b) { b.setAttribute("data-js-kind", f.kind); b.setAttribute("data-js-label", f.label); b.setAttribute("data-js-was", value(b)); }
  }
}"""
# The boxes that hold something else now: [{label, kind, value}].
_TYPED = "() => {" + _VALUE + r"""
  return [...document.querySelectorAll("[data-js-was]")].map(b => ({label: b.getAttribute("data-js-label"), kind: b.getAttribute("data-js-kind"),
    value: value(b), was: b.getAttribute("data-js-was")})).filter(t => t.value.trim() !== t.was.trim());
}"""


def typed(page, org: str = "", answers: dict | None = None) -> dict[str, str]:
    """What the owner typed or changed on the open form, as answers to remember."""
    return to_keep(page.evaluate(_TYPED), answers or {}, org)


def _write_one(page, f: dict, write) -> bool:
    """Let the app write an answer for a box nothing fits: write(f with its limit) -> text or "". What the owner typed
    there meanwhile stays."""
    el = page.locator(f'[data-js-field="{f["n"]}"]')
    try:
        if f["kind"] in ("yesno", "choice", "combo"):      # "Do you have experience with Docker?": an approved fact says so
            text = write(f)
            return bool(text) and _fill_one(page, f, {}, {}, "", "", {_ask(f["label"]): text}, "")
        text = write({**f, "max": max(el.evaluate("e => e.maxLength || 0"), 0)}) if f["kind"] in ("long", "text") else ""
        if not text or el.input_value().strip():
            return False
        el.fill(text)
        # Blue = written by the app, to read.
        page.evaluate("""f => { const b = document.querySelector(`[data-js-box="${f.n}"]`); if (!b) return;
                                b.style.outline = "3px solid royalblue"; }""", f)
        return True
    except Exception:                          # noqa: BLE001 - the box stays hers
        return False


def fill(page, answers: dict, files: dict[str, Path], why: str = "", project: str = "", learned: dict | None = None,
         org: str = "", write=None) -> dict:
    """Fill what is certain on the open page. {'filled', 'left' (empty), 'must' (empty and required: orange), 'why' (long texts to read): [labels]}. project: a story for
    "your biggest achievement" questions; learned: load_learned(); write: see _write_one. Only what the page still holds a moment later counts as filled (the page's own scripts can reset boxes while it loads)."""
    page.wait_for_selector("input[type=file]", state="attached", timeout=30_000)
    page.wait_for_timeout(1500)
    no_ai = ai_rule(page.inner_text("body"))              # filled in all the same: the owner is told and checks
    project = answers.get("project") or project            # her own words from the Answers page win
    fields = formrules.surname(page.evaluate(_SCAN))
    todo, held = fields, set()
    for _ in range(2):
        tried = []
        for f in todo:
            try:
                if _fill_one(page, f, answers, files, why, project, learned or {}, org):
                    tried.append(f)
            except Exception:                  # noqa: BLE001 - one odd field must not stop the others
                pass
        page.wait_for_timeout(2500)
        for _ in range(12):                    # an upload can take a few seconds more
            if all(page.evaluate(_HOLDS, f["n"]) for f in tried if f["kind"] == "file"):
                break
            page.wait_for_timeout(1000)
        held |= {f["n"] for f in tried}
        held = {n for n in held if page.evaluate(_HOLDS, n)}
        todo = [f for f in fields if f["n"] not in held]
        if all(f["n"] in held for f in tried):
            break
    wrote = [f for f in todo if write and _write_one(page, f, write)]
    held |= {f["n"] for f in wrote}
    todo = [f for f in todo if f["n"] not in held]
    must = [f for f in todo if f["required"]]             # an empty box the form does not ask for may stay empty
    for f in must:
        page.evaluate("""f => { const b = document.querySelector(`[data-js-box="${f.n}"]`); if (!b) return;
                                b.style.outline = "3px solid orange"; }""", f)
    page.evaluate(_MARK, [f for f in fields if f["kind"] != "file"])
    name = lambda f: f["label"] or "(no label)"
    return {"no_ai": no_ai, "filled": [name(f) for f in fields if f["n"] in held], "left": [name(f) for f in todo], "must": [name(f) for f in must],
            "why": [name(f) for f in fields if f["n"] in held and (f["kind"] == "long" or f in wrote or (why and f["kind"] == "text" and asks_why(f["label"])))]}


KEEP_SECONDS = 20       # a submitted form's "thank you" page stays this long, then its tab closes
_RECEIVED = re.compile(r"thank(?:s| you) for (?:applying|your application|submitting)"
                       r"|application (?:has been|was) (?:successfully )?(?:submitted|received)|application submitted", re.I)


def submitted(page) -> bool:
    """Is this the "application received" page? Only once the form itself is gone (its text can promise a thank-you)."""
    return not page.query_selector("input[type=file], input[name=email]") and bool(_RECEIVED.search(page.inner_text("body")))


def open_and_fill(jobs: list[dict], answers: dict, more=None) -> None:
    """Open each job's form in its own tab of one new Chrome window, fill it in, and keep the window open until the
    owner closes it. A job is {'url', 'files', 'why', 'report'}; report(result) is called with what was filled in, or
    {'error': ...}, and again with {'submitted': True} when the owner pressed Submit and the site confirmed it.
    more() -> the next job or None: asked after each submit, so a new form takes the finished one's place.
    Blocks, so run it in a thread."""
    from playwright.sync_api import Error, sync_playwright
    with sync_playwright() as p:
        try:
            tabs = p.chromium.launch(channel="chrome", headless=False).new_context(no_viewport=True)
        except Error as e:
            raise FormError("Couldn't open Google Chrome.") from e
        waiting: dict = {}                     # tab -> its job, until the site confirms the application

        def open_one(j: dict) -> None:
            try:
                page = tabs.new_page()
                page.goto(form_url(j["url"]), wait_until="domcontentloaded", timeout=60_000)
                j["report"](fill(page, j.get("answers", answers), j["files"], j["why"], j.get("project", ""), load_learned(), j.get("org", ""), j.get("write")))
                waiting[page] = j
            except FormError as e:
                j["report"]({"error": str(e)})
            except Error:
                j["report"]({"error": "Couldn't find the application form on the page (it may be closed)."})
        for j in jobs:
            open_one(j)
        notes: dict = {}                       # tab -> what the owner typed there, as last seen
        done: dict = {}                        # confirmed tab -> when to close it

        def keep(page) -> None:                # closed without a confirmed submit: what she typed is kept all the same
            if notes.get(page):
                waiting[page]["report"]({"typed": notes.pop(page)})
        try:
            while tabs.pages:
                tabs.pages[0].wait_for_timeout(1000)
                for page in list(waiting):
                    try:
                        if page.is_closed() or not submitted(page):
                            if page.is_closed():
                                keep(page)
                                del waiting[page]
                            else:
                                j = waiting[page]
                                notes[page] = typed(page, j.get("org", ""), j.get("answers", answers)) or notes.get(page, {})
                            continue
                    except Error:              # between two pages: look again in a second
                        continue
                    waiting.pop(page)["report"]({"submitted": True, "typed": notes.pop(page, {})})
                    done[page] = time.monotonic() + KEEP_SECONDS
                    nxt = more() if more else None
                    if nxt:
                        open_one(nxt)
                for page in [p for p, t in done.items() if time.monotonic() > t]:
                    del done[page]
                    if not page.is_closed():
                        page.close()
        except Error:
            pass                               # the whole browser was closed
        for page in waiting:
            keep(page)
