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
import hashlib
import json
import math
import re
import tempfile
from pathlib import Path
from statistics import quantiles
from typing import Callable, Literal

import docx
import yaml
import docx.text.paragraph
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.oxml.ns import qn
from docx.shared import Inches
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
    group: str | None = None          # order "match": entries sharing a group stay next to each other
    only_if_strong: bool = False      # like Section.only_if_strong, for entries mixed into another section:
                                      # of a section's flagged entries only the best stays, and only if strong

    topics: list[str] = []            # cover letters: a job naming two or more of these puts this role first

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
    keep: int | None = None           # select(): keep only the N entries that match the job best
    trim_first: bool = False          # fit(): trim this section's bullets before other sections'
    # select(): "base" keeps the base order; "best_first" moves the best-matching entry to the top
    # (experience); "match" orders all entries by match, keeping each group together (projects).
    order: Literal["base", "best_first", "match"] = "base"
    only_if_strong: bool = False      # keep only its best entry, and only if it matches as well as
                                      # the top quarter of the CV's other entries


class EitherOr(BaseModel):
    """Use `use` when the job text matches any keyword, else `otherwise`. Never both in one CV.
    Ids may be glob patterns, e.g. "project-x-*"."""
    model_config = ConfigDict(extra="forbid")
    when_job_matches: list[str]
    use: list[str]
    otherwise: list[str]
    min_hits: int = 1                 # how many different keywords the job must name to pick `use`


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job: str = ""
    name: str = "profile-name"
    contact: str = "profile-contact-short"
    sections: list[Section] = Field(min_length=1)
    either_or: list[EitherOr] = []
    scores: dict[str, float] = {}     # filled by select(); fit() drops low scores first
    drafts: bool = False              # may use pending (drafted) facts; they are listed for your approval
    items: dict[str, list[str]] = {}  # filled by select(): skills reordered / courses picked, per fact id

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


def _usable(plan: Plan, facts_path: Path | None = None) -> dict[str, str]:
    """Facts a CV may use: approved ones, plus pending (drafted) ones when plan.drafts is on."""
    return {f.id: f.text for f in factbank.load(facts_path).facts if "cv" in f.allowed_uses
            and (f.status == "approved" or (plan.drafts and f.status == "pending"))}


def pending_used(plan: Plan, facts_path: Path | None = None) -> list:
    every = {f.id: f for f in factbank.load(facts_path).facts}
    return [every[x] for x in plan.fact_ids() if x in every and every[x].status == "pending"]


def validate(plan: Plan, facts_path: Path | None = None) -> dict[str, str]:
    """Check every rule. Returns {fact id: text} for the facts the plan uses."""
    usable = _usable(plan, facts_path)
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


def keyword_count(job_text: str, keywords: list[str]) -> int:
    """How many different keywords appear in the job text."""
    low = job_text.casefold()
    return sum(1 for k in keywords if re.search(r"\b" + re.escape(k.casefold()), low))


def topic_count(job_text: str, keywords: list[str]) -> int:
    """Like keyword_count, but a word inside a longer match is not counted again: "game development", named once in a
    list of areas, is one hit for "game develop" and none for "game"."""
    low, hits = job_text.casefold(), 0
    for k in sorted(keywords, key=len, reverse=True):
        low, n = re.subn(r"\b" + re.escape(k.casefold()), "\0", low)
        hits += n > 0
    return hits


def _entry_key(e: "Entry") -> str:
    """Key for an entry's score in Plan.scores: its head fact, else its first bullet."""
    return "entry:" + (e.role or e.edu or e.line or (e.bullets[0] if e.bullets else ""))


SAME_ROLE_DECAY = 0.7
MAX_BULLETS = 3            # the owner's rule: at most 3 bullets per entry
BEST_FIRST_MARGIN = 1.5    # order "best_first": how much better the best match must score to lead
LINE_WIDTH_PT = 7.7 * 72 - 6.0   # one full-width line in her CV format, minus a safety margin
BULLET_WIDTH_PT = 7.4 * 72       # usable bullet width (her rule: measure against 7.4")
COURSES_PT = 9.0                 # the Relevant Courses line is 9pt
SKILLS_LABEL, COURSES_LABEL = "technical skills", "relevant courses"


def split_items(text: str) -> tuple[str, list[str]]:
    """'Label: a, b (c, d), e' -> ('Label', ['a', 'b (c, d)', 'e']): commas inside brackets don't split."""
    label, rest = text.split(":", 1) if ":" in text else ("", text)
    items, depth, cur = [], 0, ""
    for ch in rest:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            items.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        items.append(cur.strip())
    return label.strip(), items


def _item_hit(item: str, job_text: str) -> bool:
    core, _, inner = item.partition(" (")
    names = [core] + split_items(inner.rstrip(")"))[1] if inner else [core]
    return any(re.search(r"(?<!\w)" + re.escape(n) + r"(?!\w)", job_text, re.I) for n in names if n)


def _job_items(label: str, items: list[str], job_text: str) -> list[str]:
    """Items the job names come first (stable). Courses: as many as fit one 9pt line."""
    ordered = sorted(items, key=lambda x: not _item_hit(x, job_text))
    if label.casefold() == COURSES_LABEL:
        while len(ordered) > 1 and text_width(f"{label}: " + ", ".join(ordered), COURSES_PT) > LINE_WIDTH_PT:
            ordered.pop()
    return ordered


def line_fill(text: str, size: float = 10.0, width: float = BULLET_WIDTH_PT) -> tuple[float, int]:
    """(how many lines' worth of width the text takes, words on its last line) at `size` pt."""
    ratio = text_width(text, size) / width
    last: list[str] = []
    for w in text.split():
        trial = " ".join(last + [w])
        if last and text_width(trial, size) > width:
            last = [w]
        else:
            last.append(w)
    return ratio, len(last)


# The title (first line of the posting) names a postdoc / faculty role ...
_PHD_TITLE = [r"\bpost-?doc(toral)?\b", r"\bfaculty\b", r"\bprofessor\b", r"\btenure[- ]track\b", r"\blecturer\b"]
# ... or the text requires a PhD of the applicant (not "no PhD required", not "PhD students welcome").
_PHD_BODY = [r"\bph\.?\s?d\.?\s+(is\s+|degree\s+)?required", r"\brequires?\s+(a\s+)?ph\.?\s?d\b",
             r"enrolled in a ph\.?\s?d", r"\bfaculty position\b", r"\bpostdoctoral (position|fellowship)\b"]
_NEGATION = re.compile(r"\b(no|not|n't|without)\b[^.\n]{0,30}$", re.I)


def is_phd_level(job_text: str) -> bool:
    """A PhD-level or faculty posting (the owner's rule: no CV for those). Context counts: 'No PhD required',
    'work alongside postdocs' or 'supervised by Assistant Professor X' don't make a posting PhD-level."""
    lines = job_text.strip().splitlines()
    title = lines[0] if lines else ""
    if any(re.search(p, title, re.I) for p in _PHD_TITLE):
        return True
    for p in _PHD_BODY:
        for m in re.finditer(p, job_text, re.I):
            if not _NEGATION.search(job_text[max(0, m.start() - 40):m.start()]):
                return True
    return False


def is_cs_job(job_text: str, scout_cfg: dict, kind: str | None = None, track: str | None = None) -> bool:
    """CS-oriented job: a plain engineering ('generic') job, a CV/robotics/graphics job, or a posting
    with at least 3 different tech words (Scout settings: signals.tech)."""
    if kind == "generic" or track == "cv_robotics_research":
        return True
    from . import scout
    words = (scout_cfg.get("signals") or {}).get("tech", [])
    return len(scout.hits(job_text, words)) >= 3


def choose_base(job_text: str, tailor_cfg: dict, scout_cfg: dict, *, layout: str | None = None,
                kind: str | None = None, track: str | None = None) -> tuple[Path, str, str | None]:
    """(base plan file, 'cs' | 'default', a note to print or None). `layout` forces one of them;
    a missing CS file falls back to the default layout."""
    default = Path(tailor_cfg.get("base", "data/cv_base.yaml"))
    cs = Path(tailor_cfg.get("base_cs", "data/cv_base_cs.yaml"))
    default, cs = (p if p.is_absolute() else ROOT / p for p in (default, cs))
    want = layout or ("cs" if is_cs_job(job_text, scout_cfg, kind, track) else "default")
    if want == "cs":
        if cs.exists():
            return cs, "cs", None
        return default, "default", f"{cs.name} not found: using the default CV layout"
    return default, "default", None


def select(base: Plan, job_text: str, facts_path: Path | None = None) -> Plan:
    """Make a plan for one job from the base plan (data/cv_base.yaml).

    Deterministic, no LLM: bullets are ranked by keyword overlap with the job text, each role keeps
    its top `max`, and either/or groups are resolved by keyword. The result is a draft for you to
    read; the LLM-assisted version can replace the scoring later without changing the rules.
    """
    plan = base.model_copy(deep=True)
    if not plan.job and job_text.strip():
        plan.job = job_text.strip().splitlines()[0][:80]     # first line of the posting as a label
    texts = _usable(plan, facts_path)
    job = _stems(job_text)
    candidates = [texts.get(b, "") for sec in plan.sections for e in sec.entries for b in e.bullets]
    weights = rarity_weights(candidates)

    # Either/or: drop the side we are not using.
    drop: list[str] = []
    for g in plan.either_or:
        drop += g.otherwise if topic_count(job_text, g.when_job_matches) >= g.min_hits else g.use

    for s in plan.sections:
        kept = []
        for e in s.entries:
            head = e.role or e.edu or e.line
            if head and _matches(head, drop):
                continue
            e.bullets = [b for b in e.bullets if not _matches(b, drop)]
            for b in e.bullets:
                plan.scores[b] = round(score(texts.get(b, ""), job, weights), 3)
            # How well the whole entry matches: its best bullet (before the same-role decay below).
            plan.scores[_entry_key(e)] = max((plan.scores[b] for b in e.bullets), default=0.0)
            ranked = sorted(e.bullets, key=lambda b: -plan.scores[b])   # stable: ties keep base order
            # Each further bullet from the same role is worth less (1, 0.7, 0.49, ...), so fit()
            # trims a role that has many bullets before it takes the last bullets of another role.
            for rank, b in enumerate(ranked):
                plan.scores[b] = round(plan.scores[b] * SAME_ROLE_DECAY ** rank, 3)
            e.bullets = ranked[: e.max] if e.max else ranked
            if head or e.bullets:                      # a role with no bullets still shows its line
                kept.append(e)
        if s.keep is not None and len(kept) > s.keep:
            # Keep the best-matching entries (ties: earlier first), shown in their base order.
            best = sorted(range(len(kept)), key=lambda i: (-plan.scores[_entry_key(kept[i])], i))[: s.keep]
            kept = [kept[i] for i in sorted(best)]
        kept = _more_bullets_first(_order(kept, s.order, plan.scores))
        _cap_bullets(kept, plan.scores)
        s.entries = kept
    _only_if_strong(plan)
    plan.items = {}
    for s in plan.sections:
        for e in s.entries:
            for fid in ([e.line] if e.line else []) + e.details:
                label, items = split_items(texts.get(fid, ""))
                if label.casefold() in (SKILLS_LABEL, COURSES_LABEL) and items:
                    plan.items[fid] = _job_items(label, items, job_text)
    plan.sections = [s for s in plan.sections if s.entries]
    return plan


def _order(entries: list[Entry], how: str, scores: dict) -> list[Entry]:
    sc = lambda e: scores.get(_entry_key(e), 0.0)
    if how == "best_first" and entries:
        # The best match leads only when it clearly beats the entry that leads in the base order:
        # keyword scores are rough, and near-ties keep the order the owner chose.
        best = min(range(len(entries)), key=lambda i: (-sc(entries[i]), i))
        if sc(entries[best]) < BEST_FIRST_MARGIN * sc(entries[0]):
            return entries
        return [entries[best]] + entries[:best] + entries[best + 1:]
    if how == "match":
        groups: dict[str, list[int]] = {}
        for i, e in enumerate(entries):
            groups.setdefault(e.group or f"#{i}", []).append(i)
        ranked = sorted(groups.values(), key=lambda g: (-max(sc(entries[i]) for i in g), g[0]))
        return [entries[i] for g in ranked for i in sorted(g, key=lambda i: (-sc(entries[i]), i))]
    return entries


def _more_bullets_first(entries: list[Entry]) -> list[Entry]:
    """The owner's rule: bullet counts never increase going down a section. Entries with more bullets
    (up to MAX_BULLETS) go first; within the same count the order above is kept."""
    return sorted(entries, key=lambda e: -min(len(e.bullets), MAX_BULLETS))


def _cap_bullets(entries: list[Entry], scores: dict) -> None:
    """At most MAX_BULLETS per entry, and never more than the entry above it (entries without bullets
    don't count). Bullets are already best-first, so the cut drops the weakest."""
    limit = MAX_BULLETS
    for e in entries:
        if not e.bullets:
            continue
        e.bullets = e.bullets[:limit]
        limit = len(e.bullets)


def _is_strong_only(s: Section, e: Entry) -> bool:
    return s.only_if_strong or e.only_if_strong


def _only_if_strong(plan: Plan) -> None:
    """Strong-only entries (a whole only_if_strong section, or flagged entries): per section, keep only the
    best, and only if it matches at least as well as the top quarter of the CV's other entries."""
    others = [plan.scores.get(_entry_key(e), 0.0) for s in plan.sections for e in s.entries
              if (e.role or e.bullets) and not _is_strong_only(s, e)]
    bar = quantiles(others, n=4)[2] if len(others) >= 2 else (others[0] if others else None)
    for s in plan.sections:
        pool = [e for e in s.entries if _is_strong_only(s, e)]
        if not pool:
            continue
        best = min(pool, key=lambda e: -plan.scores.get(_entry_key(e), 0.0))
        keep = bar is not None and plan.scores.get(_entry_key(best), 0.0) >= bar
        if keep:
            best.optional = True                     # fit() drops it before any other whole entry
        s.entries = [e for e in s.entries if e not in pool or (keep and e is best)]


# ---------------------------------------------------------------- template


# Template paragraph indexes in the Brown resume template (resources/, page 2 of the docx: page 1
# is Brown's instruction page and is never copied). _load_template checks each one looks like what
# we expect, so a different template fails loudly instead of rendering garbage.
#   heading: "EDUCATION" (Heading 2, rule under it)     edu: "Brown University, B.A. ... | Expected ..."
#   detail:  "Relevant Courses: ..."                    gap: empty line between sections
#   role:    "Employer, Role <tab> City, State | Dates"  bullet: 10pt bullet
#   line:    "Technical Skills: ..."
# Name and contact are not body paragraphs: the template keeps them in the page header.
_PROTO = {"heading": 3, "edu": 4, "detail": 5, "gap": 8, "role": 10, "bullet": 11, "line": 44}
_USABLE_WIDTH_SAFETY_PT = 6.0   # leave ~2 spaces so Word/LibreOffice never wraps the dates line


def template_path(allow_own: bool | None = None) -> Path:
    """The owner's own CV format ([tailor] own_template, gitignored) when present, else Brown's template.
    Under unittest the owner's file is never used (tests render with public or synthetic templates)."""
    import sys
    if allow_own is None:
        allow_own = "unittest" not in sys.modules
    cfg = settings.get("tailor", {})
    own = cfg.get("own_template", "")
    if allow_own and own and (ROOT / own).exists():
        return ROOT / own
    return ROOT / cfg.get("template", "resources/Brown Fillable Resume Template -- MAKE A COPY!(1).docx")


_TAB_STOP_IN = 7.7              # "tab" shape: the right tab stop that holds "City | Dates"
SLACK_LINES = 4                 # fit(): spare lines kept as a Google Docs margin (owner, 2026-12-27: keep 4)


def _has_right_stop(p) -> bool:
    return any(t.alignment == WD_TAB_ALIGNMENT.RIGHT and abs(t.position.inches - _TAB_STOP_IN) < 0.05
               for t in p.paragraph_format.tab_stops)


def template_shape(doc) -> str:
    """'brown': Brown's template (name/contact in the page header, dates pushed right by spaces).
    'tab': the owner's own CV format (name/contact are the first body paragraphs, dates on a right tab stop)."""
    header_text = "".join(p.text for p in doc.sections[0].header.paragraphs).strip()
    if not header_text and any(_has_right_stop(p) for p in doc.paragraphs):
        return "tab"
    return "brown"


def _tab_protos(doc, path: Path) -> dict:
    """Find each paragraph kind in a 'tab' template by its place in the structure (see template_shape)."""
    ps = doc.paragraphs
    heads = [i for i, p in enumerate(ps) if p.style.name.lower().startswith("heading")]
    found: dict[str, int] = {}
    if len(ps) >= 2:
        found["name"], found["contact"] = 0, 1
    if heads:
        found["heading"] = heads[0]
        edu = next((i for i in range(heads[0] + 1, len(ps)) if _has_right_stop(ps[i])), None)
        if edu is not None:
            found["edu"] = edu
            if edu + 1 < len(ps) and not _has_right_stop(ps[edu + 1]) and edu + 1 not in heads:
                found["detail"] = edu + 1
    if len(heads) >= 2:
        role = next((i for i in range(heads[1] + 1, len(ps)) if _has_right_stop(ps[i])), None)
        if role is not None:
            found["role"] = role
            b = ps[role + 1] if role + 1 < len(ps) else None
            if b is not None and ((b._p.pPr is not None and b._p.pPr.numPr is not None)
                                  or "list" in b.style.name.lower()):
                found["bullet"] = role + 1
        if heads[-1] + 1 < len(ps):
            found["line"] = heads[-1] + 1
    need = ["name", "contact", "heading", "edu", "detail", "role", "bullet", "line"]
    bad = [k for k in need if k not in found]
    if bad:
        raise TailorError(f"{path}: template paragraphs not as expected for: {', '.join(bad)}")
    return {k: copy.deepcopy(ps[i]._p) for k, i in found.items()}


def _load_template(path: Path):
    if not Path(path).exists():
        raise TailorError(f"template not found: {path}")
    doc = docx.Document(str(path))
    shape = template_shape(doc)
    if shape == "tab":
        protos = _tab_protos(doc, path)
    else:
        protos = _brown_protos(doc, path)
    # Bookmarks would be duplicated by cloning. Tabs: the Brown shape uses measured spaces (see pad()),
    # the tab shape adds its own single tab where the right-hand text starts.
    for k, el in protos.items():
        if k == "contact":
            continue                       # kept verbatim (hyperlinks)
        for tag in ("w:bookmarkStart", "w:bookmarkEnd", "w:tab"):
            for x in list(el.iter(qn(tag))):
                x.getparent().remove(x)
    sec = doc.sections[0]
    width_pt = (sec.page_width - sec.left_margin - sec.right_margin) / 12700   # EMU -> pt
    return doc, protos, width_pt, shape


def _brown_protos(doc, path: Path) -> dict:
    ps = doc.paragraphs
    protos = {k: copy.deepcopy(ps[i]._p) for k, i in _PROTO.items()}
    header = doc.sections[0].header        # the default header: name + contact lines
    checks = {
        "heading": ps[_PROTO["heading"]].style.name.lower().startswith("heading"),
        "bullet": ps[_PROTO["bullet"]]._p.pPr is not None and ps[_PROTO["bullet"]]._p.pPr.numPr is not None,
        "role": len(_text_runs(protos["role"])) >= 5,
        "edu": len(_text_runs(protos["edu"])) >= 5,
        "detail": len(_text_runs(protos["detail"])) >= 3,
        "line": len(_text_runs(protos["line"])) >= 2,
        "header": len(header.paragraphs) >= 2 and all(_text_runs(p._p) for p in header.paragraphs[:2]),
    }
    bad = [k for k, ok in checks.items() if not ok]
    if bad:
        raise TailorError(f"{path}: template paragraphs not as expected for: {', '.join(bad)}")
    return protos


def _drop_instruction_page(doc) -> None:
    """The template shows Brown's instructions on page 1 (a separate first-page header) and the
    resume on page 2. Turn that off so the resume header (name, contact) is on page 1, and drop the
    instruction header/footer parts so their text is not left inside the file."""
    sect = doc.element.body.sectPr
    for tag in ("w:headerReference", "w:footerReference"):
        for ref in sect.findall(qn(tag)):
            if ref.get(qn("w:type")) == "first":
                sect.remove(ref)
                doc.part.drop_rel(ref.get(qn("r:id")))
    for t in sect.findall(qn("w:titlePg")):
        sect.remove(t)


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
    for extra in run.findall(qn("w:t"))[1:]:     # a run can hold several text pieces (split by tabs)
        run.remove(extra)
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
_DATE_TOKEN = re.compile(rf"^({_MONTH}|spring|summer|fall|autumn|winter|\d{{4}}[-–]?(\d{{4}})?|[-–/]|present|{_MONTH}[-–/]{_MONTH}|"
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


def prose_title(title: str) -> str:
    """A job title as a letter or message says it: without the lengths noted in "Lead (4 mnt) Coordinator (6 mnt)"."""
    parts = re.split(r"\((?:\d+ (?:yrs?|mnts?|mos?|months?)\s*)+\)", title)
    return " and ".join(p.strip(" ,") for p in parts if p.strip(" ,"))


def parse_edu(text: str) -> dict:
    parts = [p.strip() for p in text.split("|")]
    school, degree = (parts[0].split(", ", 1) + [""])[:2] if ", " in parts[0] else (parts[0], "")
    if len(parts) >= 4:          # "School, SAT: 1540 | IELTS: 8.0 | Place | Dates": the middle belongs to the left
        degree = " | ".join([degree] + parts[1:-2])
        parts = [parts[0], parts[-2], parts[-1]]
    return {"school": school, "degree": degree, "right": " | ".join(parts[1:])}


def _verbatim_ok(fact: str, rendered: str) -> bool:
    """Rendered text keeps every character of the fact, in order; only spaces and | may differ."""
    norm = lambda s: re.sub(r"[\s|]", "", s)
    return norm(fact) == norm(rendered)


# ---------------------------------------------------------------- rendering


class _Builder:
    def __init__(self, template: Path):
        self.doc, self.protos, self.width, self.shape = _load_template(template)
        self.default_size = _doc_default_size(self.doc)
        self.body = self.doc.element.body
        for child in list(self.body):                    # keep only the section settings (margins)
            if child.tag != qn("w:sectPr"):
                self.body.remove(child)
        _drop_instruction_page(self.doc)
        self.header = self.doc.sections[0].header.paragraphs
        self.rendered: list[tuple[str, str]] = []      # (fact text, paragraph text) for the self-check

    def add(self, kind: str):
        el = copy.deepcopy(self.protos[kind])
        self.body.insert(len(self.body) - 1, el)        # before sectPr
        return el

    def width_of(self, run, text: str) -> float:
        size, bold, italic = _run_font(run, self.default_size)
        return text_width(text, size, bold, italic)

    def pad(self, used_pt: float, space_run) -> str | None:
        """Spaces that push the right-hand text to the margin; None if it doesn't fit on one line.
        (The template uses a tab plus spaces; a right tab stop would be new formatting.)"""
        space = self.width_of(space_run, " ")
        gap = self.width - used_pt - _USABLE_WIDTH_SAFETY_PT
        if gap < 2 * space:
            return None
        return " " * int(gap // space)

    @staticmethod
    def _para_text(el) -> str:
        return "".join(t.text or "" for t in el.iter(qn("w:t")))

    @staticmethod
    def _fill(el, texts: list[str]) -> list:
        """Put texts into the paragraph's text runs in order; leftover runs become empty."""
        runs = _text_runs(el)
        for i, r in enumerate(runs):
            _set_text(r, texts[i] if i < len(texts) else "")
        return runs

    # --- each paragraph kind

    def name(self, text):
        el = self.add("name") if self.shape == "tab" else self.header[0]._p
        self._fill(el, [text])
        self.rendered.append((text, self._para_text(el)))

    def contact(self, text, fact_id: str = "contact"):
        if self.shape == "tab":
            # Her contact line has hyperlinks: keep it as is, but only if it says what the fact says.
            el = self.add("contact")
            if not _verbatim_ok(text, self._para_text(el)):
                raise TailorError(f"contact line in template differs from fact {fact_id}: "
                                  f"{self._para_text(el)!r}")
        else:
            el = self.header[1]._p
            self._fill(el, [text])                       # plain text, as in the template
        self.rendered.append((text, self._para_text(el)))

    def _tab_right(self, el, runs, right: str):
        """Tab shape: the last text run becomes <tab> + right-hand text; one right stop at 7.7"."""
        r = runs[-1]
        _set_text(r, right)
        r.insert(list(r).index(r.find(qn("w:t"))), r.makeelement(qn("w:tab"), {}))
        para = docx.text.paragraph.Paragraph(el, None)
        para.paragraph_format.tab_stops.clear_all()
        para.paragraph_format.tab_stops.add_tab_stop(Inches(_TAB_STOP_IN), WD_TAB_ALIGNMENT.RIGHT)

    @staticmethod
    def _shown(el) -> str:
        return "".join("\t" if x.tag == qn("w:tab") else (x.text or "")
                       for x in el.iter(qn("w:t"), qn("w:tab")))

    def heading(self, text):
        # Brown's template writes every section heading in capitals ("SKILLS & INTERESTS").
        self._fill(self.add("heading"), [text.upper()])

    def gap(self):
        if self.shape != "tab":                          # tab shape: headings carry the space before
            self.add("gap")

    def edu(self, text):
        # Template: "School" (bold 11) ", " (bold) "Degree" (italic) "<pad>City, State | " "Dates" (bold)
        p = parse_edu(text)
        right = p["right"]
        if " | " in right:
            place, dates = right.rsplit(" | ", 1)
            place += " | "
        else:                                            # "Istanbul, Turkey, 2019-2024": split off the year
            m = re.search(r"^(.*, )(\S*\d{4}\S*)$", right)
            place, dates = (m.group(1), m.group(2)) if m else ("", right)
        comma = ", " if p["degree"] else ""
        el = self.add("edu")
        if self.shape == "tab":
            # Template runs: "School, " (bold) "Degree" (plain) "<tab>City | Dates" (bold)
            runs = self._fill(el, [p["school"] + comma, p["degree"], right])
            self._tab_right(el, runs[:3], right)
            self.rendered.append((text, self._para_text(el)))
            return
        runs = self._fill(el, [p["school"], comma, p["degree"], place, dates])
        used = sum(self.width_of(r, t) for r, t in zip(runs, [p["school"], comma, p["degree"], place, dates]))
        _set_text(runs[3], (self.pad(used, runs[3]) or " ") + place)
        self.rendered.append((text, self._para_text(el)))

    def detail(self, text):
        label, rest = text.split(":", 1) if ":" in text else ("", text)
        el = self.add("detail")
        if len(_text_runs(el)) < 3:                      # one run holds the whole line
            self._fill(el, [text])
        else:
            self._fill(el, [label, ":" if label else "", rest])
        self.rendered.append((text, self._para_text(el)))

    def role(self, text):
        # Template: "Org" (bold 11) "," (bold) " Role" (italic) "<pad>" (bold) "City, State | Dates"
        p = parse_role(text)
        right = " | ".join(x for x in (p["loc"], p["dates"]) if x)
        comma = "," if p["title"] else ""
        title = (" " + p["title"]) if p["title"] else ""
        el = self.add("role")
        if self.shape == "tab":
            self._tab_role(el, text, p, comma, title, right)
            return
        runs = self._fill(el, [p["org"], comma, title, "", right])
        used = sum(self.width_of(r, t) for r, t in zip(runs, [p["org"], comma, title, "", right]))
        spaces = self.pad(used, runs[3])
        if spaces is not None:
            _set_text(runs[3], spaces)
            shown = self._para_text(el)
        else:
            # Too long for one line: two copies of the role paragraph, "Org," then "Role <pad> dates".
            self._fill(el, [p["org"], comma])
            second = self.add("role")
            runs = self._fill(second, ["", "", p["title"], "", right])
            used = self.width_of(runs[2], p["title"]) + self.width_of(runs[4], right)
            _set_text(runs[3], self.pad(used, runs[3]) or " ")
            shown = self._para_text(el) + " " + self._para_text(second)
        if p["sub"]:                                     # e.g. film titles: italic line, role's own run
            sub = self.add("role")
            self._fill(sub, ["", "", p["sub"]])
            shown += " " + self._para_text(sub)
        self.rendered.append((text, shown))

    def _tab_runs(self, el):
        """(org run, role run, right run) of a tab-shape role paragraph: first bold, first italic, last."""
        runs = _text_runs(el)
        italic = next((r for r in runs if _run_font(r, self.default_size)[2]), runs[min(1, len(runs) - 1)])
        for r in runs:
            if r not in (runs[0], italic, runs[-1]):
                _set_text(r, "")
        return runs[0], italic, runs[-1]

    def _tab_role(self, el, text, p, comma, title, right):
        org_r, role_r, right_r = self._tab_runs(el)
        if ", " in p["org"] and p["title"]:
            # "Project (Final Project), C++, Course": bold name, plain ", C++, ", italic course (her format)
            name, mid = p["org"].split(", ", 1)
            plain = next((r for r in _text_runs(el) if r not in (org_r, role_r, right_r)
                          and not _run_font(r, self.default_size)[1]), None)
            if plain is not None and list(el).index(org_r) < list(el).index(plain) < list(el).index(role_r):
                used = (self.width_of(org_r, name) + self.width_of(plain, ", " + mid + ", ")
                        + self.width_of(role_r, p["title"]) + self.width_of(right_r, right)
                        + 2 * self.width_of(right_r, " ") + _USABLE_WIDTH_SAFETY_PT)
                if used <= self.width:
                    _set_text(org_r, name)
                    _set_text(plain, ", " + mid + ", ")
                    _set_text(role_r, p["title"])
                    self._tab_right(el, [right_r], right)
                    self.rendered.append((text, self._para_text(el)))
                    return
        used = (self.width_of(org_r, p["org"] + comma) + self.width_of(role_r, title)
                + self.width_of(right_r, right) + 2 * self.width_of(right_r, " ") + _USABLE_WIDTH_SAFETY_PT)
        if used <= self.width:
            _set_text(org_r, p["org"] + comma)
            _set_text(role_r, title)
            self._tab_right(el, [right_r], right)
            shown = self._para_text(el)
        else:
            # Too long for one line: "Org," then "Role <tab> City | Dates" on a copy of the paragraph.
            _set_text(org_r, p["org"] + comma)
            _set_text(role_r, "")
            _set_text(right_r, "")
            second = self.add("role")
            o2, r2, rr2 = self._tab_runs(second)
            _set_text(o2, "")
            _set_text(r2, p["title"])
            self._tab_right(second, [rr2], right)
            shown = self._para_text(el) + " " + self._para_text(second)
        if p["sub"]:
            sub = self.add("role")
            o3, r3, rr3 = self._tab_runs(sub)
            _set_text(o3, "")
            _set_text(rr3, "")
            _set_text(r3, p["sub"])
            shown += " " + self._para_text(sub)
        self.rendered.append((text, shown))

    def bullet(self, text):
        el = self.add("bullet")
        self._fill(el, [text])
        self.rendered.append((text, self._para_text(el)))

    def line(self, text, extra: list[str]):
        full = ", ".join([text, *extra])
        label, rest = full.split(":", 1) if ":" in full else ("", full)
        el = self.add("line")
        self._fill(el, [label + ":" if label else "", rest])
        self.rendered.append((full, self._para_text(el)))


def render(plan: Plan, out_path: Path, facts_path: Path | None = None, template: Path | None = None,
           slack_lines: int = 0) -> dict:
    """Write the CV and its citation file. Returns the citation record.
    slack_lines > 0 adds that many one-line bullets at the end: a copy for the page count only
    (Google Docs spaces lines a little wider than LibreOffice)."""
    text = validate(plan, facts_path)
    for fid, items in plan.items.items():            # skills reordered / courses picked for this job
        if fid in text:
            text[fid] = split_items(text[fid])[0] + ": " + ", ".join(items)
    b = _Builder(Path(template or template_path()))
    b.name(text[plan.name])
    b.contact(text[plan.contact], plan.contact)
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

    for _ in range(slack_lines):
        b._fill(b.add("bullet"), ["x"])

    bad = [f for f, shown in b.rendered if not _verbatim_ok(f, shown)]
    if bad:
        raise TailorError("internal: rendered text differs from facts:\n  " + "\n  ".join(bad))

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    b.doc.save(str(out_path))
    record = {"job": plan.job, "cv": out_path.name, "facts": plan.fact_ids(),
              # For the Reviewer: what kind of file this is and the hash of what was written.
              "kind_file": "cv", "made_hash": hashlib.sha256(out_path.read_bytes()).hexdigest()}
    if plan.items:
        record["items"] = plan.items
    pend = pending_used(plan, facts_path)
    if pend:
        record["pending_facts"] = [f.id for f in pend]
        _write_changes(out_path, pend)
    _citations_path(out_path).write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return record


def _write_changes(cv: Path, pend: list) -> None:
    """Next to the CV: every drafted line it uses, for you to approve (python -m jobsearch facts approve ID)."""
    lines = [f"# Lines I drafted for {cv.name}: please check", "",
             "Approve each with: python -m jobsearch facts approve <id>  (or edit its text in data/facts.yaml first)", ""]
    for f in pend:
        lines += [f"- **{f.id}**: {f.text}", f"  - source: {f.source}"]
        if f.inferred:
            lines.append(f"  - guessed: {f.inferred}")
    cv.with_suffix(".changes.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _citations_path(cv: Path) -> Path:
    return cv.with_suffix(".facts.json")


# ---------------------------------------------------------------- fit to one page


def _drop_one(plan: Plan) -> str | None:
    """Remove the weakest thing. Returns what was dropped, or None if nothing can go.
    1. In `trim_first` sections (projects): the bottom-most entry holding the most bullets (more than one)
       loses its weakest bullet. Counts then never increase going down, and the least relevant project
       (at the bottom) trims first. No entry loses its last bullet here.
    2. Else the same rule over the other sections.
    3. Else a whole optional entry: a kept strong-only entry first; then, from the last section that
       has one, the lowest-scored (ties: last)."""
    for trim in (True, False):
        cands = [(len(e.bullets), si, ei, e) for si, s in enumerate(plan.sections) if s.trim_first == trim
                 for ei, e in enumerate(s.entries) if len(e.bullets) > 1]
        if cands:
            e = max(cands, key=lambda c: c[:3])[3]
            b = min(reversed(e.bullets), key=lambda x: plan.scores.get(x, 0.0))   # ties: the later bullet
            e.bullets.remove(b)
            return b
    for s in plan.sections:                              # a kept strong-only entry goes first
        for e in s.entries:
            if e.optional and _is_strong_only(s, e):
                s.entries.remove(e)
                if not s.entries:
                    plan.sections.remove(s)
                return (e.role or e.edu or e.line or "bullets") + " (whole entry)"
    for s in reversed(plan.sections):
        optional = [(plan.scores.get(_entry_key(e), 0.0), -ei, e) for ei, e in enumerate(s.entries) if e.optional]
        if optional:
            e = min(optional, key=lambda c: c[:2])[2]
            s.entries.remove(e)
            if not s.entries:
                plan.sections.remove(s)
            return (e.role or e.edu or e.line or "bullets") + " (whole entry)"
    return None


FIT_BATCH = 4          # versions counted in the first LibreOffice run; each later run takes three times as many


def fit(plan: Plan, out_path: Path, facts_path: Path | None = None, template: Path | None = None,
        counter: Callable[[list[Path]], list[int | None]] = pagecheck.page_counts, max_drops: int = 60,
        posting: str | None = None, base_path: Path | str | None = None, layout: str | None = None,
        slack_lines: int = SLACK_LINES) -> dict:
    """Write the fullest version of the plan that fits on one page.

    Builds the whole drop sequence first (full plan, minus weakest bullet, minus the next, ...), then
    renders and counts them in growing batches, one LibreOffice run each (its startup is slow, but so is converting
    60 files when the first few already fit). Keeps the first version that is one page.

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

    fits = lambda ns: next((i for i, n in enumerate(ns) if n is not None and n <= 1), None)
    pages, spages = [], []
    with tempfile.TemporaryDirectory() as tmp:
        size = FIT_BATCH
        while len(pages) < len(versions):
            batch = range(len(pages), min(len(pages) + size, len(versions)))
            size *= 3
            paths = [Path(tmp) / f"v{i}.docx" for i in batch]
            slack = [Path(tmp) / f"s{i}.docx" for i in batch] if slack_lines else []
            for n, i in enumerate(batch):
                render(versions[i], paths[n], facts_path, template)
                if slack_lines:
                    render(versions[i], slack[n], facts_path, template, slack_lines=slack_lines)
            counts = counter(paths + slack)
            pages += counts[:len(paths)]
            spages += counts[len(paths):]
            if pages[0] is None or fits(spages if slack_lines else pages) is not None:
                break

    slack_ok = None
    if pages[0] is None:                                     # soffice missing: keep everything
        k = 0
    elif slack_lines and fits(spages) is not None:           # fits with room to spare (Google Docs)
        k, slack_ok = fits(spages), True
    else:
        k = fits(pages)
        k = len(versions) - 1 if k is None else k
        slack_ok = False if slack_lines else None
    record = render(versions[k], out_path, facts_path, template)
    record.update(pages=pages[k], dropped=dropped[:k], posting=posting, slack_lines=slack_lines, slack_ok=slack_ok)
    if base_path is not None:              # which layout file the CV came from (the Reviewer reads it)
        record.update(base_path=str(base_path), layout=layout)
    _citations_path(Path(out_path)).write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    record["final_plan"] = versions[k]  # not in the json file; lets the caller save the fitted plan
    return record
