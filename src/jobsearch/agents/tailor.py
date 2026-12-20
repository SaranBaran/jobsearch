"""Tailor (stage 3): build a one-page CV .docx for one job, from approved facts only.

Three steps, each usable on its own:

    plan = select(base, job_text)   # pick and order bullets for this job (keyword overlap)
    render(plan, out_path)          # write the .docx by cloning template paragraphs
    fit(plan, out_path)             # re-render, dropping weakest bullets, until it is 1 page

Rules this module enforces (hard rule 3, "no invented facts", and the Tailor rules):
  * Every line of text is an approved fact with "cv" in allowed_uses, copied verbatim.
    Only layout separators (spaces, "|", ",") are added. A self-check verifies this.
  * Formatting comes only from the template: each output paragraph is a deep copy of a template
    paragraph with its text replaced. This code never sets a font, size, spacing or margin.
  * Either/or groups (data/cv_base.yaml `either_or`) keep two versions of the same work out of
    one CV: e.g. a project as its own role OR as one bullet elsewhere, never both.
  * A bullet whose id starts with a role's family (role id minus "-role") must sit under that role,
    so a bullet can't be moved to an employer it doesn't belong to.

The plan is plain YAML so you can read and edit it before rendering. A citation file
(<cv>.facts.json) lists every fact id used, in order, for the Reviewer (stage 6).
"""
from __future__ import annotations

import copy
import fnmatch
import json
import math
import re
import tempfile
from pathlib import Path
from typing import Callable

import docx
import yaml
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml.ns import qn
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .. import facts as factbank
from ..config import ROOT, settings
from . import pagecheck
from .fontmetrics import text_width

# ---------------------------------------------------------------- plan model


class Entry(BaseModel):
    """One block under a heading. Exactly one of: edu, role, line, or bullets on their own."""
    model_config = ConfigDict(extra="forbid")

    edu: str | None = None            # education line fact, e.g. "School, Degree | Place | Dates"
    details: list[str] = []           # plain lines under an edu entry (coursework, GPA)
    role: str | None = None           # role line fact, "Org, Title | Location | Dates"
    line: str | None = None           # "Label: text" line (skills, languages)
    append: list[str] = []            # facts joined onto `line` with ", "
    bullets: list[str] = []           # bullet facts, best first
    max: int | None = None            # select(): keep at most this many bullets
    optional: bool = False            # fit(): may drop the whole entry if still too long

    @model_validator(mode="after")
    def _one_kind(self):
        kinds = [k for k in ("edu", "role", "line") if getattr(self, k)]
        if len(kinds) > 1:
            raise ValueError(f"entry has more than one of edu/role/line: {kinds}")
        if not kinds and not self.bullets:
            raise ValueError("entry needs edu, role, line or bullets")
        if self.details and not self.edu:
            raise ValueError("details only go under an edu entry")
        if self.append and not self.line:
            raise ValueError("append only goes with a line entry")
        return self

    def fact_ids(self) -> list[str]:
        head = [x for x in (self.edu, self.role, self.line) if x]
        return head + self.details + self.append + self.bullets


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")
    heading: str
    entries: list[Entry] = Field(min_length=1)


class EitherOr(BaseModel):
    """Use `use` when the job text matches any keyword, else `otherwise`. Never both in one CV.
    Ids may be glob patterns, e.g. "project-x-*"."""
    model_config = ConfigDict(extra="forbid")
    when_job_matches: list[str]
    use: list[str]
    otherwise: list[str]


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job: str = ""
    name: str = "profile-name"
    contact: str = "profile-contact-short"
    sections: list[Section] = Field(min_length=1)
    either_or: list[EitherOr] = []
    scores: dict[str, float] = {}     # filled by select(); fit() drops low scores first

    def fact_ids(self) -> list[str]:
        ids = [self.name, self.contact]
        for s in self.sections:
            for e in s.entries:
                ids += e.fact_ids()
        return ids


class TailorError(Exception):
    """A plan that would break a rule. The message says which fact and why."""


def load_plan(path: Path) -> Plan:
    try:
        return Plan.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {})
    except ValidationError as e:
        raise TailorError(f"{path}: {factbank._pretty(e)}") from e


def save_plan(plan: Plan, path: Path) -> None:
    data = plan.model_dump(exclude_defaults=True)
    Path(path).write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100), encoding="utf-8")


# ---------------------------------------------------------------- validation


def _matches(fact_id: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(fact_id, p) for p in patterns)


def validate(plan: Plan, facts_path: Path | None = None) -> dict[str, str]:
    """Check every rule. Returns {fact id: text} for the facts the plan uses."""
    usable = {f.id: f.text for f in factbank.approved_facts("cv", facts_path)}
    every = {f.id: f for f in factbank.load(facts_path).facts}
    problems = []

    ids = plan.fact_ids()
    for fid in ids:
        if fid not in every:
            problems.append(f"{fid}: no such fact")
        elif fid not in usable:
            f = every[fid]
            why = "not approved" if f.status != "approved" else "not allowed for cv"
            problems.append(f"{fid}: {why}")
    dupes = sorted({x for x in ids if ids.count(x) > 1})
    if dupes:
        problems.append(f"facts used twice: {', '.join(dupes)}")

    allowed = {h.casefold() for h in settings.get("tailor", {}).get("headings", [])}
    for s in plan.sections:
        if allowed and s.heading.casefold() not in allowed:
            problems.append(f"heading {s.heading!r} is not in [tailor] headings in config/settings.toml")

    for g in plan.either_or:
        a = [x for x in ids if _matches(x, g.use)]
        b = [x for x in ids if _matches(x, g.otherwise)]
        if a and b:
            problems.append(f"either/or broken: {', '.join(a)} and {', '.join(b)} in the same CV")

    # A bullet from a role's family must sit under that role.
    families = {}
    for s in plan.sections:
        for e in s.entries:
            if e.role and e.role.endswith("-role"):
                families[e.role[: -len("-role")]] = e.role
    for s in plan.sections:
        for e in s.entries:
            for b in e.bullets:
                fam = max((f for f in families if b.startswith(f + "-")), key=len, default=None)
                if fam and families[fam] != e.role:
                    problems.append(f"{b}: belongs under {families[fam]}, found under {e.role or 'no role'}")

    if problems:
        raise TailorError("plan rejected:\n  " + "\n  ".join(problems))
    return {fid: usable[fid] for fid in ids}


# ---------------------------------------------------------------- selection


_STOP = set("""a an and are as at be by for from has have in into is it its of on or that the this to
was were will with we you your our their they them who what which while using use used work working
role team job intern internship summer students student candidate experience ability strong""".split())


def _stems(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.casefold())
    return {w[:6] for w in words if len(w) > 2 and w not in _STOP}


def score(text: str, job_stems: set[str], weights: dict[str, float] | None = None) -> float:
    """Overlap between a bullet and the job, damped for long bullets so length alone doesn't win.
    `weights` (rarity across all candidate bullets) make "segmentation" count more than "research"."""
    s = _stems(text)
    w = weights or {}
    return sum(w.get(x, 1.0) for x in s & job_stems) / math.sqrt(max(len(s), 1))


def rarity_weights(texts: list[str]) -> dict[str, float]:
    """Inverse document frequency: a word found in every bullet tells us little about fit."""
    n = len(texts)
    df: dict[str, int] = {}
    for t in texts:
        for x in _stems(t):
            df[x] = df.get(x, 0) + 1
    return {x: 1.0 + math.log(n / c) for x, c in df.items()}


def keyword_hit(job_text: str, keywords: list[str]) -> bool:
    low = job_text.casefold()
    return any(re.search(r"\b" + re.escape(k.casefold()), low) for k in keywords)


SAME_ROLE_DECAY = 0.7


def select(base: Plan, job_text: str, facts_path: Path | None = None) -> Plan:
    """Make a plan for one job from the base plan (data/cv_base.yaml).

    Deterministic, no LLM: bullets are ranked by keyword overlap with the job text, each role keeps
    its top `max`, and either/or groups are resolved by keyword. The result is a draft for you to
    read; the LLM-assisted version can replace the scoring later without changing the rules.
    """
    plan = base.model_copy(deep=True)
    if not plan.job and job_text.strip():
        plan.job = job_text.strip().splitlines()[0][:80]     # first line of the posting as a label
    texts = {f.id: f.text for f in factbank.approved_facts("cv", facts_path)}
    job = _stems(job_text)
    candidates = [texts.get(b, "") for sec in plan.sections for e in sec.entries for b in e.bullets]
    weights = rarity_weights(candidates)

    # Either/or: drop the side we are not using.
    drop: list[str] = []
    for g in plan.either_or:
        drop += g.otherwise if keyword_hit(job_text, g.when_job_matches) else g.use

    for s in plan.sections:
        kept = []
        for e in s.entries:
            head = e.role or e.edu or e.line
            if head and _matches(head, drop):
                continue
            e.bullets = [b for b in e.bullets if not _matches(b, drop)]
            for b in e.bullets:
                plan.scores[b] = round(score(texts.get(b, ""), job, weights), 3)
            ranked = sorted(e.bullets, key=lambda b: -plan.scores[b])   # stable: ties keep base order
            # Each further bullet from the same role is worth less (1, 0.7, 0.49, ...), so fit()
            # trims a role that has many bullets before it takes the last bullets of another role.
            for rank, b in enumerate(ranked):
                plan.scores[b] = round(plan.scores[b] * SAME_ROLE_DECAY ** rank, 3)
            e.bullets = ranked[: e.max] if e.max else ranked
            if head or e.bullets:                      # a role with no bullets still shows its line
                kept.append(e)
        s.entries = kept
    plan.sections = [s for s in plan.sections if s.entries]
    return plan


# ---------------------------------------------------------------- template


# Template paragraph indexes (CV/template.docx, your template CV). _load_template checks each one
# looks like what we expect, so a different template fails loudly instead of rendering garbage.
_PROTO = {
    "name": 0, "contact": 1, "gap_small": 2, "heading": 3, "edu": 4, "detail": 5, "gap": 7,
    "role": 20, "role_org": 16, "role_title": 17, "bullet": 21, "subline": 32, "line": 37,
}
_USABLE_WIDTH_SAFETY_PT = 6.0   # leave ~2 spaces so Word/LibreOffice never wraps the dates line


def template_path() -> Path:
    return ROOT / settings.get("tailor", {}).get("template", "CV/template.docx")


def _load_template(path: Path):
    doc = docx.Document(str(path))
    ps = doc.paragraphs
    protos = {k: copy.deepcopy(ps[i]._p) for k, i in _PROTO.items()}

    def runs(el):
        return el.findall(qn("w:r"))

    checks = {
        "heading": ps[_PROTO["heading"]].style.name.lower().startswith("heading"),
        "bullet": ps[_PROTO["bullet"]]._p.pPr is not None and ps[_PROTO["bullet"]]._p.pPr.numPr is not None,
        "role": len(runs(protos["role"])) >= 4,
        "edu": len(runs(protos["edu"])) >= 3,
        "contact": protos["contact"].find(qn("w:hyperlink")) is not None,
        "line": len(runs(protos["line"])) >= 2,
    }
    bad = [k for k, ok in checks.items() if not ok]
    if bad:
        raise TailorError(f"{path}: template paragraphs not as expected for: {', '.join(bad)}")

    # Bookmarks would be duplicated by cloning; they carry no formatting.
    for el in protos.values():
        for tag in ("w:bookmarkStart", "w:bookmarkEnd"):
            for b in el.findall(qn(tag)):
                el.remove(b)

    sec = doc.sections[0]
    width_pt = (sec.page_width - sec.left_margin - sec.right_margin) / 12700   # EMU -> pt
    return doc, protos, width_pt


def _doc_default_size(doc) -> float:
    sz = doc.styles.element.find(qn("w:docDefaults"))
    el = sz.find(".//" + qn("w:sz")) if sz is not None else None
    return int(el.get(qn("w:val"))) / 2 if el is not None else 11.0


def _run_font(run, default_size: float) -> tuple[float, bool, bool]:
    rpr = run.find(qn("w:rPr"))
    size, bold, italic = default_size, False, False
    if rpr is not None:
        sz = rpr.find(qn("w:sz"))
        if sz is not None:
            size = int(sz.get(qn("w:val"))) / 2
        b, i = rpr.find(qn("w:b")), rpr.find(qn("w:i"))
        bold = b is not None and b.get(qn("w:val"), "1") not in ("0", "false")
        italic = i is not None and i.get(qn("w:val"), "1") not in ("0", "false")
    return size, bold, italic


def _set_text(run, text: str) -> None:
    t = run.find(qn("w:t"))
    if t is None:
        t = run.makeelement(qn("w:t"), {})
        run.append(t)
    t.text = text
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def _text_runs(el):
    """Runs that hold text in the template (skips empty formatting-only runs)."""
    return [r for r in el.findall(qn("w:r")) if r.find(qn("w:t")) is not None]


# ---------------------------------------------------------------- parsing fact text into pieces

_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DATE_TOKEN = re.compile(rf"^({_MONTH}|\d{{4}}[-–]?(\d{{4}})?|[-–/]|present|{_MONTH}[-–/]{_MONTH}|"
                         rf"{_MONTH}/{_MONTH})[,]?$", re.I)


def split_dates(text: str) -> tuple[str, str]:
    """'Apr 2026 – Present Mounting Putty, ...' -> ('Apr 2026 – Present', 'Mounting Putty, ...').
    The template prints trailing text after the dates as an italic line under the role."""
    words = text.split(" ")
    n = 0
    while n < len(words) and (words[n] == "" or _DATE_TOKEN.match(words[n])):
        n += 1
    return " ".join(words[:n]).strip(), " ".join(words[n:]).strip()


def parse_role(text: str) -> dict:
    parts = [p.strip() for p in text.split("|")]
    head = parts[0]
    loc, dates = ("", parts[1]) if len(parts) == 2 else (parts[1], " | ".join(parts[2:])) if len(parts) > 2 else ("", "")
    dates, sub = split_dates(dates)
    org, title = (head.rsplit(", ", 1) + [""])[:2] if ", " in head else (head, "")
    return {"org": org, "title": title, "loc": loc, "dates": dates, "sub": sub}


def parse_edu(text: str) -> dict:
    parts = [p.strip() for p in text.split("|")]
    school, degree = (parts[0].split(", ", 1) + [""])[:2] if ", " in parts[0] else (parts[0], "")
    return {"school": school, "degree": degree, "right": " | ".join(parts[1:])}


def _verbatim_ok(fact: str, rendered: str) -> bool:
    """Rendered text keeps every character of the fact, in order; only spaces and | may differ."""
    norm = lambda s: re.sub(r"[\s|]", "", s)
    return norm(fact) == norm(rendered)


# ---------------------------------------------------------------- rendering


class _Builder:
    def __init__(self, template: Path):
        self.doc, self.protos, self.width = _load_template(template)
        self.default_size = _doc_default_size(self.doc)
        self.body = self.doc.element.body
        for child in list(self.body):                    # keep only the section settings (margins)
            if child.tag != qn("w:sectPr"):
                self.body.remove(child)
        self.rendered: list[tuple[str, str]] = []      # (fact text, paragraph text) for the self-check

    def add(self, kind: str):
        el = copy.deepcopy(self.protos[kind])
        self.body.insert(len(self.body) - 1, el)        # before sectPr
        return el

    def width_of(self, run, text: str) -> float:
        size, bold, italic = _run_font(run, self.default_size)
        return text_width(text, size, bold, italic)

    def pad(self, used_pt: float, space_run) -> str | None:
        """Spaces that push the right-hand text to the margin; None if it doesn't fit on one line."""
        space = self.width_of(space_run, " ")
        gap = self.width - used_pt - _USABLE_WIDTH_SAFETY_PT
        if gap < 2 * space:
            return None
        return " " * int(gap // space)

    @staticmethod
    def _para_text(el) -> str:
        return "".join(t.text or "" for t in el.iter(qn("w:t")))

    # --- each paragraph kind

    def name(self, text):
        el = self.add("name")
        _set_text(_text_runs(el)[0], text)
        self.rendered.append((text, self._para_text(el)))

    def contact(self, text):
        el = self.add("contact")
        link_proto = copy.deepcopy(el.find(qn("w:hyperlink")))
        plain_proto = copy.deepcopy(_text_runs(el)[0])
        for child in list(el):
            if child.tag != qn("w:pPr"):
                el.remove(child)
        parts = [p.strip() for p in text.split("|")]
        for i, part in enumerate(parts):
            url = _url_for(part)
            if url:
                link = copy.deepcopy(link_proto)
                link.set(qn("r:id"), self.doc.part.relate_to(url, RT.HYPERLINK, is_external=True))
                _set_text(link.find(qn("w:r")), part)
                el.append(link)
            else:
                run = copy.deepcopy(plain_proto)
                _set_text(run, part)
                el.append(run)
            if i < len(parts) - 1:
                sep = copy.deepcopy(plain_proto)
                _set_text(sep, " | ")
                el.append(sep)
        self.rendered.append((text, self._para_text(el)))

    def heading(self, text):
        el = self.add("heading")
        _set_text(_text_runs(el)[0], text)

    def gap(self, kind="gap"):
        self.add(kind)

    def edu(self, text):
        p = parse_edu(text)
        el = self.add("edu")
        school, degree, right = _text_runs(el)[:3]
        _set_text(school, p["school"])
        _set_text(right, p["right"])
        mid = (", " + p["degree"]) if p["degree"] else ""
        used = self.width_of(school, p["school"]) + self.width_of(degree, mid) + self.width_of(right, p["right"])
        _set_text(degree, mid + (self.pad(used, degree) or " "))
        self.rendered.append((text, self._para_text(el)))

    def detail(self, text):
        el = self.add("detail")
        _set_text(_text_runs(el)[0], text)
        self.rendered.append((text, self._para_text(el)))

    def role(self, text):
        p = parse_role(text)
        right = " | ".join(x for x in (p["loc"], p["dates"]) if x)
        el = self.add("role")
        org, comma, title, loc, *rest = _text_runs(el)
        for r in rest:
            _set_text(r, "")                             # template's trailing spaces: not needed
        _set_text(org, p["org"])
        _set_text(comma, "," if p["title"] else "")
        title_text = (" " + p["title"]) if p["title"] else ""
        _set_text(loc, right)
        used = sum(self.width_of(r, t) for r, t in ((org, p["org"]), (comma, "," if p["title"] else ""),
                                                    (title, title_text), (loc, right)))
        spaces = self.pad(used, title)
        if spaces is not None:
            _set_text(title, title_text + spaces)
            shown = self._para_text(el)
        else:
            # Too long for one line: the template's two-line form (org line, then title + dates).
            self.body.remove(el)
            first = self.add("role_org")
            o, c = _text_runs(first)[:2]
            _set_text(o, p["org"])
            _set_text(c, "," if p["title"] else "")
            second = self.add("role_title")
            t, l, *rest = _text_runs(second)
            for r in rest:
                _set_text(r, "")
            _set_text(l, right)
            used = self.width_of(t, p["title"]) + self.width_of(l, right)
            _set_text(t, p["title"] + (self.pad(used, t) or " "))
            shown = self._para_text(first) + " " + self._para_text(second)
        if p["sub"]:
            sub = self.add("subline")
            _set_text(_text_runs(sub)[0], p["sub"])
            shown += " " + self._para_text(sub)
        self.rendered.append((text, shown))

    def bullet(self, text):
        el = self.add("bullet")
        _set_text(_text_runs(el)[0], text)
        self.rendered.append((text, self._para_text(el)))

    def line(self, text, extra: list[str]):
        full = ", ".join([text, *extra])
        label, rest = full.split(":", 1) if ":" in full else ("", full)
        el = self.add("line")
        a, b = _text_runs(el)[:2]
        _set_text(a, label + ":" if label else "")
        _set_text(b, rest)
        self.rendered.append((full, self._para_text(el)))


def _url_for(part: str) -> str | None:
    if re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]+", part, re.I):
        return "mailto:" + part
    if re.match(r"https?://", part):
        return part
    if re.match(r"www\.", part):
        return "http://" + part
    return None


def render(plan: Plan, out_path: Path, facts_path: Path | None = None, template: Path | None = None) -> dict:
    """Write the CV and its citation file. Returns the citation record."""
    text = validate(plan, facts_path)
    b = _Builder(Path(template or template_path()))
    b.name(text[plan.name])
    b.contact(text[plan.contact])
    b.gap("gap_small")
    for i, s in enumerate(plan.sections):
        b.heading(s.heading)
        for e in s.entries:
            if e.edu:
                b.edu(text[e.edu])
                for d in e.details:
                    b.detail(text[d])
            elif e.role:
                b.role(text[e.role])
            elif e.line:
                b.line(text[e.line], [text[x] for x in e.append])
            for bl in e.bullets:
                b.bullet(text[bl])
        if i < len(plan.sections) - 1:
            b.gap()

    bad = [f for f, shown in b.rendered if not _verbatim_ok(f, shown)]
    if bad:
        raise TailorError("internal: rendered text differs from facts:\n  " + "\n  ".join(bad))

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    b.doc.save(str(out_path))
    record = {"job": plan.job, "cv": out_path.name, "facts": plan.fact_ids()}
    _citations_path(out_path).write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return record


def _citations_path(cv: Path) -> Path:
    return cv.with_suffix(".facts.json")


# ---------------------------------------------------------------- fit to one page


def _drop_one(plan: Plan) -> str | None:
    """Remove the weakest thing: lowest-scored bullet in an entry that has more than one,
    else the last optional entry. Returns what was dropped, or None if nothing can go."""
    candidates = [(plan.scores.get(b, 0.0), -si, -ei, b, e)
                  for si, s in enumerate(plan.sections) for ei, e in enumerate(s.entries)
                  if len(e.bullets) > 1 for b in e.bullets]
    if candidates:
        _, _, _, b, e = min(candidates, key=lambda c: c[:3])
        e.bullets.remove(b)
        return b
    for s in reversed(plan.sections):
        for e in reversed(s.entries):
            if e.optional:
                s.entries.remove(e)
                if not s.entries:
                    plan.sections.remove(s)
                return (e.role or e.edu or e.line or "bullets") + " (whole entry)"
    return None


def fit(plan: Plan, out_path: Path, facts_path: Path | None = None, template: Path | None = None,
        counter: Callable[[list[Path]], list[int | None]] = pagecheck.page_counts, max_drops: int = 60) -> dict:
    """Write the fullest version of the plan that fits on one page.

    Builds the whole drop sequence first (full plan, minus weakest bullet, minus the next, ...),
    renders each to a temp folder, and counts pages of all of them in ONE LibreOffice run (its
    startup is the slow part). Keeps the first version that is one page.

    Returns the citation record plus `pages` (None = soffice missing, not checked) and `dropped`.
    """
    versions, dropped = [plan.model_copy(deep=True)], []
    while len(dropped) < max_drops:
        nxt = versions[-1].model_copy(deep=True)
        gone = _drop_one(nxt)
        if gone is None:
            break
        versions.append(nxt)
        dropped.append(gone)

    with tempfile.TemporaryDirectory() as tmp:
        paths = [Path(tmp) / f"v{i}.docx" for i in range(len(versions))]
        for v, path in zip(versions, paths):
            render(v, path, facts_path, template)
        pages = counter(paths)

    if pages[0] is None:                                     # soffice missing: keep everything
        k = 0
    else:
        k = next((i for i, n in enumerate(pages) if n is not None and n <= 1), len(versions) - 1)
    record = render(versions[k], out_path, facts_path, template)
    record.update(pages=pages[k], dropped=dropped[:k])
    _citations_path(Path(out_path)).write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    record["final_plan"] = versions[k]  # not in the json file; lets the caller save the fitted plan
    return record
