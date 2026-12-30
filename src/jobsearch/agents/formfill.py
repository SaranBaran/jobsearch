"""Stage 10, first half: fill in a Greenhouse or Ashby application form in a Chrome window, and stop there.

The owner reads the form, completes what is left and presses Submit herself: nothing here clicks a submit button or
presses Enter. Answers come only from data/answers.yaml (typed by the owner on /answers). "Motivation" / "why us?"
questions get the Why text the owner approved for that job on Today, and the page says to read it. Other long-text
questions, demographic questions and anything without a clear answer are left alone and outlined in orange.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from urllib.parse import urlparse

import yaml

from ..config import ROOT, settings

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


def forbids_ai(text: str | None) -> bool:
    """Does the posting ask applicants not to use AI? Errs towards yes (rule 1)."""
    return bool(_NO_AI.search(text or ""))


# ---------------------------------------------------------------- answers


def questions() -> list[dict]:
    return yaml.safe_load((ROOT / "config" / "form_questions.yaml").read_text(encoding="utf-8"))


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
    lab = _norm(label)
    found = set()
    for q in qs if qs is not None else questions():
        hit = lab in q.get("exact", []) or any(all(_has(p, lab) for p in m.split(" + ")) for m in q.get("match", []))
        if hit and not any(_has(n, lab) for n in q.get("not", [])):
            found.add(answers.get(q["id"]))
    return found.pop() if len(found) == 1 else None


_WHY = re.compile(r"(your )?motivation( letter| statement)?|what motivates you to (apply|join|work)\b.*"
                  r"|why (do|would) you (want|like) to (work|join|apply|intern|be)\b.*|why are you (interested|applying)\b.*"
                  r"|why (this|our) (role|job|position|internship|company|team)|why us")
_WHY_ORG = re.compile(r"^\s*Why [A-Z]\w*(?: [A-Z]\w*){0,2}\s*\?")          # "Why Org A?"
_MORE = re.compile(r"\b(and|also) (what|how|which|describe|tell|share|give|explain|list)\b|\?.*\w|\. \w")


def asks_why(label: str) -> bool:
    """Is this only "why this job / company"? A question that asks for something else too is the owner's."""
    text = re.sub(r"[*✱]", "", label or "").strip()
    return bool((_WHY.fullmatch(_norm(label or "")) or _WHY_ORG.match(text)) and not _MORE.search(text))


# ---------------------------------------------------------------- the browser

# Lists the form's questions and tags each control with data-js-field so it can be found again.
_SCAN = r"""() => {
  const out = [], seen = new Set();
  const text = e => (e ? e.innerText : "").replace(/\s+/g, " ").trim();
  const add = (el, label, kind, box) => {
    if (seen.has(el)) return; seen.add(el);
    el.setAttribute("data-js-field", out.length); (box || el).setAttribute("data-js-box", out.length);
    out.push({n: out.length, label, kind, id: el.id || ""});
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
      if (box.querySelector("input[type=radio], input[type=checkbox]")) { add(box, label, "choice", box); continue; }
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
    const box = el.closest(".field-wrapper") || el.parentElement;
    let label = text(el.labels && el.labels[0]);
    if (el.type === "file") label = {resume: "Resume", cover_letter: "Cover Letter"}[el.id]
      || text(box.querySelector("label:not(.visually-hidden), .label, legend"));
    if (["radio", "checkbox"].includes(el.type)) { add(el, label, "choice", box); continue; }
    add(el, label, kindOf(el), box);
  }
  return out;
}"""


def _pick(page, el, answer: str) -> bool:
    """Choose the option that says exactly the answer; close the list when there is none."""
    el.click()
    el.fill(answer)
    page.wait_for_timeout(700)
    for opt in page.locator("[role=option]:visible").all():
        if _norm(opt.inner_text()) == _norm(answer):
            opt.click()
            return True
    el.fill("")
    page.keyboard.press("Escape")
    return False


def _fill_one(page, f: dict, answers: dict, files: dict[str, Path], why: str) -> bool:
    el = page.locator(f'[data-js-field="{f["n"]}"]')
    if f["kind"] == "file":
        lab = _norm(f["label"])
        path = files["cv"] if lab in ("resume", "cv", "resume/cv") else files["letter"] if lab == "cover letter" else None
        if path:
            el.set_input_files(str(path))
        return bool(path)
    if why and f["kind"] in ("long", "text") and asks_why(f["label"]):
        if 0 < (el.evaluate("e => e.maxLength") or 0) < len(why):
            return False                       # too long for this box: never cut it
        el.fill(why)
        return True
    if f["kind"] in ("long", "choice"):
        return False
    answer = answer_for(f["label"], answers)
    if not answer:
        return False
    if f["kind"] == "yesno":
        btn = el.locator(f'button[data-option="{answer.lower()}"]') if answer.lower() in ("yes", "no") else None
        if btn is None:
            return False
        btn.click()
        return btn.get_attribute("aria-pressed") == "true"
    if f["kind"] == "combo":
        return _pick(page, el, answer)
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
  if (el && el.getAttribute("role") !== "combobox" && el.type !== "file") return !!(el.value || "").trim();
  if (el && el.getAttribute("role") === "combobox") return !!(el.value || el.dataset.chosen || box.querySelector("[class*=single-value]"));
  return /\\.docx/i.test(box.innerText);
}"""


def fill(page, answers: dict, files: dict[str, Path], why: str = "") -> dict:
    """Fill what is certain on the open page. {'filled', 'left', 'why' (got the Why text): [labels]}: only what the page still holds
    a moment later counts as filled (the page's own scripts can reset boxes while it loads)."""
    page.wait_for_selector("input[type=file]", state="attached", timeout=30_000)
    page.wait_for_timeout(1500)
    if forbids_ai(page.inner_text("body")):
        raise FormError("This form asks applicants not to use AI, so I left it alone.")
    fields = page.evaluate(_SCAN)
    todo, held = fields, set()
    for _ in range(2):
        tried = []
        for f in todo:
            try:
                if _fill_one(page, f, answers, files, why):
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
    for f in todo:
        page.evaluate("""n => { const b = document.querySelector(`[data-js-box="${n}"]`);
                                if (b) b.style.outline = "3px solid orange"; }""", f["n"])
    name = lambda f: f["label"] or "(no label)"
    return {"filled": [name(f) for f in fields if f["n"] in held], "left": [name(f) for f in todo],
            "why": [name(f) for f in fields if why and f["n"] in held and f["kind"] in ("long", "text") and asks_why(f["label"])]}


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
                j["report"](fill(page, answers, j["files"], j["why"]))
                waiting[page] = j
            except FormError as e:
                j["report"]({"error": str(e)})
            except Error:
                j["report"]({"error": "Couldn't find the application form on the page (it may be closed)."})
        for j in jobs:
            open_one(j)
        done: dict = {}                        # confirmed tab -> when to close it
        try:
            while tabs.pages:
                tabs.pages[0].wait_for_timeout(1000)
                for page in list(waiting):
                    try:
                        if page.is_closed() or not submitted(page):
                            if page.is_closed():
                                del waiting[page]
                            continue
                    except Error:              # between two pages: look again in a second
                        continue
                    waiting.pop(page)["report"]({"submitted": True})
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
