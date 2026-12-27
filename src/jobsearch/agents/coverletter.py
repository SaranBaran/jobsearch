"""Cover letters (stage 4): one-page letter for one job, in Brown's format, from approved facts.

    r = make(job_text, out_path, org="Example Lab", position="Research Intern", why="...")
    -> data/covers/<name>.docx  (+ .facts.json)

Structure (Brown, "Writing a Cover Letter", in resources/):
  P1  why this job and this org: fixed opening + YOUR sentence(s) (--why). Never generated.
  P2  your most relevant experience; P3 the next one. Picked by the Tailor's job matching from
      data/cv_base.yaml, so the same either/or rules hold (Torture Map as role OR CNTR bullet).
      Text is approved "cv" facts, verbatim, framed as "As a <title> at <org>, I <fact>."
  P4  fixed closing: interest, available to interview, contact details (from your contact fact).

Format: every paragraph is a copy of one in templates/cover_letter.docx (12pt Times New Roman,
1" margins, justified, Brown resume heading). This code never sets fonts, sizes or margins.
Fits one page by using fewer bullets per paragraph (LibreOffice page check, as for CVs).
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import string
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import docx

from .. import facts as factbank
from .. import tracker
from ..config import ROOT, settings
from . import pagecheck, tailor
from .outreach import PLACEHOLDER, _article, _end, _lcfirst, sentence_ready

LAIDLAW_FACT = "outreach-laidlaw"      # the funding sentence, an approved outreach fact, added verbatim
PROTO = {"date": 0, "recipient": 1, "gap": 2, "salutation": 3, "body": 4, "closing": 5, "signature": 6}


class CoverError(Exception):
    """Something to fix first. The message says what."""


def _cfg() -> dict:
    return settings.get("cover", {})


# ---------------------------------------------------------------- choosing experience


@dataclass
class Block:
    """One experience paragraph: a role (or a project with no role line) and its bullets, best first."""
    role: str | None
    bullets: list[str]
    score: float


def usable_bullet(text: str) -> bool:
    """Reads as a sentence after "I " (done work) or "I am " (ongoing/planned work, "-ing")."""
    m = re.match(r"([A-Za-z]+(?:-[A-Za-z]+)?)\s", text)
    return bool(m) and (sentence_ready(text) or m.group(1).lower().endswith("ing"))


def choose_blocks(job_text: str, facts_path: Path | None = None, base_path: Path | None = None,
                  roles: list[str] | None = None) -> list[Block]:
    """All candidate paragraphs, best match first (or in the order of `roles` if you name them)."""
    base = tailor.load_plan(Path(base_path or ROOT / settings.get("tailor", {}).get("base", "data/cv_base.yaml")))
    plan = tailor.select(base, job_text, facts_path)
    text = {f.id: f.text for f in factbank.approved_facts("cv", facts_path)}
    blocks = []
    for s in plan.sections:
        for e in s.entries:
            if e.edu or e.line:
                continue
            bs = [b for b in e.bullets if b in text and usable_bullet(text[b])]
            if not bs or (e.role and e.role not in text):
                continue
            blocks.append(Block(e.role, bs, max(plan.scores.get(b, 0.0) for b in bs)))
    if roles:
        by_role = {b.role: b for b in blocks if b.role}
        missing = [r for r in roles if r not in by_role]
        if missing:
            raise CoverError(f"--role not a role with usable bullets for this job: {', '.join(missing)}")
        return [by_role[r] for r in roles]
    return sorted(blocks, key=lambda b: -b.score)    # stable: ties keep CV order


def _clause(text: str, also: bool) -> str:
    """'I built ...' / 'I am designing ...' ('also' after the first sentence of a paragraph)."""
    ing = re.match(r"[A-Za-z-]+", text).group(0).lower().endswith("ing")
    subj = ("I am also " if also else "I am ") if ing else ("I also " if also else "I ")
    return subj + _end(_lcfirst(text))


def paragraph(block: Block, n: int, text: dict[str, str], relate: str | None = None) -> str:
    sentences = []
    for i, b in enumerate(block.bullets[:n]):
        s = _clause(text[b], also=i > 0)
        if i == 0 and block.role:
            r = tailor.parse_role(text[block.role])
            lead = f"As {_article(r['title'])} {r['title']} at {r['org']}, " if r["title"] else f"At {r['org']}, "
            s = lead + s
        sentences.append(s)
    if relate:
        sentences.append(_end(relate))
    return " ".join(sentences)


# ---------------------------------------------------------------- rendering


def _glue(path: Path) -> dict[str, str]:
    parts, cur = {}, None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            continue
        m = re.fullmatch(r"\[(\w+)\]", line.strip())
        if m:
            cur = m.group(1)
            parts[cur] = ""
        elif cur and line.strip():
            parts[cur] += (" " if parts[cur] else "") + line.strip()
    for k in ("opening", "closing"):
        if k not in parts:
            raise CoverError(f"{path}: missing [{k}] section")
    return parts


def _fill(tpl: str, values: dict) -> str:
    out = string.Template(tpl).safe_substitute(values)
    left = re.findall(r"\$[a-z_]+", out)
    if left:
        raise CoverError(f"cover glue uses unknown placeholders: {', '.join(sorted(set(left)))}")
    return re.sub(r"\s+", " ", out).strip()


def render(paragraphs: dict, out_path: Path, template: Path) -> None:
    """paragraphs: name, contact, date, recipient (list), salutation, body (list), closing, signature."""
    doc = docx.Document(str(template))
    ps = doc.paragraphs
    if len(ps) < len(PROTO):
        raise CoverError(f"{template}: expected {len(PROTO)} template paragraphs; rebuild it with "
                         "scripts/make_cover_template.py")
    protos = {k: copy.deepcopy(ps[i]._p) for k, i in PROTO.items()}
    body = doc.element.body
    for child in list(body):
        if not child.tag.endswith("}sectPr"):
            body.remove(child)
    sect = body[-1]

    def add(kind: str, text: str | None):
        el = copy.deepcopy(protos[kind])
        if text is not None:
            tailor._Builder._fill(el, [text])
        sect.addprevious(el)

    head = doc.sections[0].header.paragraphs
    tailor._Builder._fill(head[0]._p, [paragraphs["name"]])
    tailor._Builder._fill(head[1]._p, [paragraphs["contact"]])
    add("date", paragraphs["date"])
    for line in paragraphs["recipient"]:
        add("recipient", line)
    add("gap", None)
    add("salutation", paragraphs["salutation"])
    for p in paragraphs["body"]:
        add("body", p)
    add("closing", paragraphs["closing"])
    add("signature", paragraphs["signature"])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))


# ---------------------------------------------------------------- make


@dataclass
class Letter:
    path: Path | None = None
    pages: int | None = None
    facts: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    bullets_used: list[int] = field(default_factory=list)


def make(job_text: str, out_path: Path, *, org: str, position: str, why: str | None = None,
         to: str | None = None, salutation: str | None = None, roles: list[str] | None = None,
         relate: list[str] | None = None, conn=None, today: date | None = None,
         facts_path: Path | None = None, base_path: Path | None = None, template: Path | None = None,
         glue_path: Path | None = None, check_pages: bool = True,
         exclude_facts: list[str] | None = None, posting_path: Path | None = None,
         laidlaw: bool = False) -> Letter:
    """Write the letter and its citation file. exclude_facts: fact ids never to use (the Reviewer's
    fixer); posting_path: the saved copy of the job posting (recorded for the Reviewer).
    laidlaw: add the approved `outreach-laidlaw` sentence verbatim to the opening paragraph and cite it
    (summer jobs where you ticked Laidlaw)."""
    cfg = _cfg()
    today = today or date.today()
    template = Path(template or ROOT / cfg.get("template", "templates/cover_letter.docx"))
    glue = _glue(Path(glue_path or ROOT / cfg.get("glue", "prompts/cover/letter.txt")))
    res = Letter()

    text = {f.id: f.text for f in factbank.approved_facts("cv", facts_path)}
    base = tailor.load_plan(Path(base_path or ROOT / settings.get("tailor", {}).get("base", "data/cv_base.yaml")))
    for fid in (base.name, base.contact):
        if fid not in text:
            raise CoverError(f"{fid} (name/contact in cv_base.yaml) is not an approved cv fact")
    contact = text[base.contact]
    email = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", contact)
    phone = re.search(r"\(?\d{3}\)?[\s.-]?\d{3}[\s.-]\d{4}", contact)

    skip = set(exclude_facts or [])
    blocks = []
    for b in choose_blocks(job_text, facts_path, base_path, roles):
        if b.role in skip:
            continue
        b.bullets = [x for x in b.bullets if x not in skip]
        if b.bullets:
            blocks.append(b)
    blocks = blocks[:2]
    if not blocks:
        raise CoverError("no role with usable bullets matched; name roles with --role")
    relate = (relate or []) + [None, None]

    # Work authorization is checked per employer, never assumed (hard rule 6).
    if conn is not None:
        row = conn.execute("SELECT id FROM organizations WHERE lower(name)=lower(?)", (org.strip(),)).fetchone()
        if row:
            res.warnings = tracker.can_contact(conn, row["id"]).warnings
        else:
            res.warnings = [f"{org} is not in the tracker, so its work-authorization policy is unchecked."]

    values = {"position": position, "org": org,
              "why": _end(why) if why else "[WHY THIS JOB AND THIS ORGANIZATION: specific details, from your own research]",
              "email": email.group(0) if email else "[EMAIL]", "phone": phone.group(0) if phone else "[PHONE]"}
    opening, closing = _fill(glue["opening"], values), _fill(glue["closing"], values)
    laidlaw_text = ""
    if laidlaw:
        fact = {f.id: f.text for f in factbank.approved_facts("outreach", facts_path)}.get(LAIDLAW_FACT)
        if not fact:
            raise CoverError(f"{LAIDLAW_FACT} is not an approved outreach fact: add or approve it first")
        laidlaw_text = _end(fact)
        opening = f"{opening} {laidlaw_text}"

    n = [min(cfg.get("bullets_per_role", 2), len(b.bullets)) for b in blocks]
    while True:
        body = [opening] + [paragraph(b, k, text, relate[i]) for i, (b, k) in enumerate(zip(blocks, n))] + [closing]
        render({"name": text[base.name], "contact": contact, "date": f"{today:%B} {today.day}, {today.year}",
                "recipient": [x for x in (to, org) if x],
                "salutation": f"Dear {salutation or to or 'Hiring Committee'},",
                "body": body, "closing": "Sincerely,", "signature": text[base.name]}, out_path, template)
        res.pages = pagecheck.page_count(out_path) if check_pages else 1
        if res.pages is None or res.pages <= 1:
            break
        # Too long: take a bullet from the last paragraph that has more than one.
        i = max((j for j in range(len(n)) if n[j] > 1), default=None)
        if i is None:
            res.problems.append(f"still {res.pages} pages with one bullet per paragraph: shorten --why")
            break
        n[i] -= 1

    used_bullets = [b for blk, k in zip(blocks, n) for b in blk.bullets[:k]]
    res.facts = [base.name, base.contact] + [b.role for b in blocks if b.role] + used_bullets
    if laidlaw_text:
        res.facts.append(LAIDLAW_FACT)
    res.bullets_used = n

    # Self-check: bullets verbatim; for role lines, the org and title parts.
    full = " ".join(body)
    for b in used_bullets:
        core = text[b].strip().rstrip(".")
        if core not in full and _lcfirst(core) not in full:
            raise CoverError(f"internal check failed: {b} not verbatim in letter")
    for blk in blocks:
        if blk.role:
            r = tailor.parse_role(text[blk.role])
            if r["org"] not in full or r["title"] not in full:
                raise CoverError(f"internal check failed: {blk.role} not verbatim in letter")

    # Checks (same lists as outreach).
    words = len(full.split())
    if words > cfg.get("max_words", 400):
        res.problems.append(f"{words} words; aim for at most {cfg.get('max_words', 400)}.")
    typed = " ".join(x for x in [opening, closing, why or "", *[r for r in relate if r]] if x).lower()
    flowery = [w for w in settings.get("outreach", {}).get("flowery", [])
               if re.search(r"\b" + re.escape(w.lower()) + r"\b", typed)]
    if flowery:
        res.problems.append(f"flowery words (Brown: be clear, not boastful): {', '.join(flowery)}")
    for ph in PLACEHOLDER.findall(full):
        res.problems.append(f"fill in {ph}")
    if res.pages is None:
        res.problems.append("pages not checked: LibreOffice (soffice) not found")

    rec = {"org": org, "position": position, "to": to, "facts": res.facts, "bullets_per_paragraph": n,
           "pages": res.pages, "warnings": res.warnings, "problems": res.problems,
           "typed": {k: v for k, v in (("why", why), ("relate", [r for r in relate if r])) if v},
           # For the Reviewer: inputs to make it again, the posting it was made for, and the output hash.
           "kind_file": "cover", "posting": str(posting_path) if posting_path else None,
           "made_hash": hashlib.sha256(Path(out_path).read_bytes()).hexdigest(),
           "inputs": {"org": org, "position": position, "why": why, "to": to, "salutation": salutation,
                      "roles": roles, "relate": [r for r in relate if r], "exclude_facts": sorted(skip),
                      "laidlaw": laidlaw}}
    out_path.with_suffix(".facts.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    res.path = out_path
    return res
