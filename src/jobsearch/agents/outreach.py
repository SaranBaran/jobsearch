"""Outreach (stage 4): draft messages to people in the tracker. Drafts only: nothing is ever sent.

    r = draft(conn, person_id=12, why="I read your lab's paper on ...")
    -> data/drafts/2026-12-23-ada-lopez-inquiry.txt  (+ .facts.json with the fact ids used)

Message kinds (templates in prompts/outreach/, written from resources/):
    inquiry          Laidlaw cold email: labs, PIs, NGOs. Intro + 1-2 credibility facts + clear ask.
    informational    Brown alumni email: a 15-20 min call about their work. Never asks about hiring.
                     With applied_for: one line "I recently applied for <title>", no request about it.
    applied-lead     You applied for a job; goes to its team lead / hiring manager: fit lines from approved
                     facts, asks them to look at the application or a short call. Never asks about hiring.
    followup         short nudge in the same thread when the tracker's follow-up date has come.
    thank-you        4-6 sentences after a call, with one point from the call that you type.
  Any of these goes out as a LinkedIn message (no subject, shorter) when no email is known.

Rules this module enforces:
  * tracker.can_contact() runs first. Blocked -> no file, reasons returned. Warnings (work
    authorization) go at the top of the draft.
  * Claims about you are approved facts with "outreach" in allowed_uses, copied verbatim (only the
    first letter may be lowercased to follow "I"). Which facts form your intro and signature is
    set in data/outreach.yaml. Everything else is fixed template text or text you typed (--why,
    --point). There is no LLM in this stage.
  * Checks: word limit per kind, thank-you sentence count, banned phrases ("are you hiring"),
    flowery words, and any [PLACEHOLDER] still to fill. Problems are listed at the top of the draft.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import string
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from .. import facts as factbank
from .. import tracker
from ..config import ROOT, settings
from .tailor import parse_role, prose_title, rarity_weights, score, _stems

KINDS = ("inquiry", "informational", "applied-lead", "followup", "thank-you", "recruiter")
# Why-them line built from evidence (a recipient's recent paper, title verbatim). Fixed glue text you approved.
EVIDENCE_WHY = 'I came across your recent paper, "{title}".'
# With no paper and no notes about them, the why-line is built from their role (tracker data), so the draft is
# ready to send without a placeholder (owner decision, 2026-12-27). No role either: the sentence is left out.
ROLE_WHY = "I was interested to read about your role as {role}."
_EMAIL = re.compile(r"^[\w.+-]+@[\w-]+(?:\.[\w-]+)+$", re.ASCII)


def valid_email(text: str | None) -> bool:
    """A real address, not spreadsheet text like "LinkedIn (to find)" or a profile URL in the email column."""
    return bool(text and _EMAIL.match(text.strip()))

CHANNELS = ("email", "linkedin")


class OutreachError(Exception):
    """Something you need to fix first (missing fact, bad profile file). The message says what."""


# ---------------------------------------------------------------- your profile (data/outreach.yaml)


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    intro: str
    laidlaw: str = ""
    signature: list[str] = []
    # Your own mail signature (plain text), used only when the app sends an approved email (mailer.py).
    email_signature: str = ""
    # HTML version of your mail signature (a file path, relative to the project or absolute). When set, an
    # app-sent email has an HTML part too: the escaped draft text + this file's HTML. Empty: plain text only.
    email_signature_html: str = ""
    # Addresses replies go to (Reply-To header) and a blind copy of every app-sent email. Empty: no header.
    reply_to: list[str] = []
    bcc: str = ""
    availability: str = ""
    credibility: list[str] = ["*"]
    exclude: list[str] = []
    # Words that must never appear in text the app writes (glue, typed or evidence lines); your approved
    # facts and the recipient's org name are exempt. Stage 5b.
    never_say: list[str] = []
    # Shared-background opener per warm signal: {signal: {fact: <approved fact id>, line: <your sentence>}}.
    shared: dict[str, dict[str, str]] = {}

    def slot_ids(self) -> list[str]:
        return [x for x in (self.name, self.intro, self.laidlaw, *self.signature) if x]


def _cfg() -> dict:
    return settings.get("outreach", {})


def load_profile(path: Path | None = None) -> Profile:
    path = Path(path or ROOT / _cfg().get("profile", "data/outreach.yaml"))
    if not path.exists():
        raise OutreachError(f"{path} not found. Copy config/outreach.example.yaml there and put your fact ids in.")
    try:
        return Profile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    except ValidationError as e:
        raise OutreachError(f"{path}: {factbank._pretty(e)}") from e


def _usable_facts(profile: Profile, facts_path: Path | None) -> dict[str, str]:
    """{id: text} of approved outreach facts. Raises if a profile slot points at anything else."""
    usable = {f.id: f.text for f in factbank.approved_facts("outreach", facts_path)}
    every = {f.id: f for f in factbank.load(facts_path).facts}
    problems = []
    for fid in profile.slot_ids():
        if fid in usable:
            continue
        if fid not in every:
            problems.append(f"{fid}: no such fact. Add it: python -m jobsearch facts add {fid} --text '...' "
                            f"--source '...' --use outreach")
        elif every[fid].status != "approved":
            problems.append(f"{fid}: not approved yet. Run: python -m jobsearch facts approve {fid}")
        else:
            problems.append(f"{fid}: not allowed for outreach. Add 'outreach' to its allowed_uses in data/facts.yaml")
    if problems:
        raise OutreachError("data/outreach.yaml uses facts that outreach may not use yet:\n  " + "\n  ".join(problems))
    return usable


# ---------------------------------------------------------------- recipient


@dataclass
class Recipient:
    person_id: int | None
    org_id: int | None
    name: str                 # person name, or "" for an org-only inquiry
    org: str
    role: str = ""
    relationship: str = ""
    email: str = ""
    profile_url: str = ""
    status: str = "new"
    salutation: str = ""
    tone: str = ""
    context: str = ""         # their role, your pasted notes, org notes: used to pick facts
    is_recruiter: bool = False
    interest: str = ""           # what interests her about their place (organizations.interest)


def load_recipient(conn, person_id: int | None = None, org_id: int | None = None) -> Recipient:
    if person_id:
        p = conn.execute(
            """SELECT p.*, o.name AS org, o.interest, o.notes AS org_notes, o.type AS org_type FROM people p
               LEFT JOIN organizations o ON o.id = p.org_id WHERE p.id = ?""", (person_id,)).fetchone()
        if not p:
            raise OutreachError(f"no person with id {person_id} (see: python -m jobsearch list)")
        ctx = " ".join(x or "" for x in (p["role"], p["pasted_text"], p["notes"], p["org_type"], p["org_notes"]))
        email, profile = (p["email"] or "").strip(), p["profile_url"] or ""
        if not valid_email(email):
            # Spreadsheet text in the email column: a LinkedIn URL there is a profile link, anything else is dropped.
            if "linkedin.com/in/" in email.lower() and not profile:
                profile = email
            email = ""
        return Recipient(person_id, p["org_id"], p["name"], p["org"] or "", p["role"] or "",
                         p["relationship"] or "", email, profile, p["status"],
                         p["salutation"] or "", p["tone"] or "", ctx, bool(p["is_recruiter"]), interest=p["interest"] or "")
    if org_id:
        o = conn.execute("SELECT * FROM organizations WHERE id = ?", (org_id,)).fetchone()
        if not o:
            raise OutreachError(f"no organization with id {org_id}")
        return Recipient(None, org_id, "", o["name"], context=" ".join(x or "" for x in (o["type"], o["notes"])),
                         tone="formal")
    raise OutreachError("give a person id, or --org for an inquiry addressed to an organization")


_FORMAL = re.compile(r"\b(professor|prof\.?|dr\.?|ph\.?d|phd|principal investigator|pi|faculty|lecturer|"
                     r"postdoc|lab|laboratory|institute|university)\b", re.I)


def default_tone(r: Recipient) -> str:
    """Formal for professors and labs, warm for practitioners and alumni."""
    if "alum" in r.relationship.lower():
        return "warm"
    return "formal" if _FORMAL.search(f"{r.role} {r.name}") else "warm"


# Much more senior than a student: greeted by full name (owner decision, 2026-12-28). Mr./Ms. is never guessed.
_SENIOR_ROLE = re.compile(r"\b(ceo|cto|coo|cfo|cso|chief|founder|co-founder|president|vp|vice president|svp|evp|"
                          r"director|head|partner|chair|dean)\b", re.IGNORECASE)


def default_salutation(r: Recipient) -> str:
    """What follows "Hello": first name; full name for someone senior (VP, director, founder, C-level...);
    Professor / Dr. from their role. Never guesses Mr./Ms. from a name."""
    if not r.name:
        return f"{r.org} Team"
    parts = r.name.split()
    has_dr = parts[0].rstrip(".").lower() == "dr"
    bare = parts[1:] if has_dr and len(parts) > 1 else parts
    last = bare[-1]
    if re.search(r"\bprof(essor|\.)?\b", r.role, re.I):
        return f"Professor {last}"
    if has_dr or re.search(r"\b(dr\.?|ph\.?d|phd)\b(?!\s+(candidate|student|researcher|fellow)\b)", r.role, re.I):
        return f"Dr. {last}"
    if _SENIOR_ROLE.search(r.role or ""):
        return " ".join(bare)
    return bare[0]


_JOB_TITLE = re.compile(r"\b(engineer|developer|designer|researcher|scientist|analyst|architect|manager|director|founder|"
                        r"lead|head|professor|lecturer|investigator|journalist|editor|artist|technologist|producer|"
                        r"consultant|recruiter|fellow|president|partner|ceo|cto|coo)\b", re.I)


def role_words(r: Recipient) -> str:
    """The role as it can follow "your role as". It can be a whole LinkedIn headline: only its first part, without the
    company, and nothing when that part is a list ("A/ B/ C") or, for a new connection, not a job title."""
    role = re.split(r"\s*[|•·]\s*", r.role.strip())[0]
    if role.count("/") > 1:
        return ""
    if r.org:
        role = re.split(r"\s*(?:\s[-–—]|@|,|\bat)\s*" + re.escape(r.org), role, flags=re.I)[0].strip()
    if r.relationship != "LinkedIn":
        return role
    return role if _JOB_TITLE.search(role) and not re.match(r"(ex|former|formerly|prev|past)\b", role, re.I) else ""


def interest_line(r: Recipient, asks: bool = False) -> str:
    """"I am interested in <place>, especially <what is stored for it>." asks: also ask about their work there."""
    if not r.org:
        return "I would love to hear about your work." if asks else "I am interested in [ORGANIZATION]."
    line = f"I am interested in {r.org}" + (f", especially {r.interest.rstrip('.')}" if r.interest else "")
    return line + (", and I would love to hear about your work there." if asks else ".")


def choose_kind(r: Recipient, tone: str) -> str:
    """By tracker status first (thank-you after a call, nudge after a sent message), then by person."""
    if r.status == "call booked":
        return "thank-you"
    if r.status == "sent":
        return "followup"
    if r.is_recruiter:
        return "recruiter"
    if "alum" in r.relationship.lower() or tone == "warm":
        return "informational"
    return "inquiry"


def is_lead(r: Recipient) -> bool:
    """Role tier "lead" (professor, PI, director, head, manager ...): someone who can look at an application."""
    from .people import role_tier          # lazy: people imports this module
    return role_tier(r.role)[1] == "lead"


def summer_org(conn, org_id: int | None) -> bool:
    """The org has a job on your summer list that is not screened out: the Laidlaw funding line fits."""
    if not org_id:
        return False
    for row in conn.execute("SELECT lists FROM opportunities WHERE org_id = ? AND coalesce(screen, '') != 'skip'",
                            (org_id,)):
        if "summer" in (row["lists"] or "").split(","):
            return True
    return False


def choose_channel(r: Recipient) -> str:
    # No usable address: a LinkedIn message (profile link if known, else the app's search link), never an email
    # with a "[NO EMAIL]" gap.
    return "email" if r.email else "linkedin"


# ---------------------------------------------------------------- facts as sentences


# Base forms and irregular past forms that can follow "I". Anything ending in -ed also passes.
_VERBS = set("""build built design conduct deploy adapt facilitate help mentor support serve contribute
develop lead led manage architect debug set co-lead co-led run ran provide assist coordinate organize
collect translate partner analyze write wrote co-write co-wrote create teach taught guide introduce
implement configure maintain produce edit compile launch plan found made make hold held interned
evaluate train curate model research""".split())


def sentence_ready(text: str) -> bool:
    """A CV bullet can follow "I " only if it starts with a verb: "Built ..." yes, "Developer on ..."
    or "Designing ..." no (and "-ing" keeps planned work from reading as done)."""
    m = re.match(r"([A-Za-z]+(?:-[A-Za-z]+)?)\s+(\S+)", text)
    if not m:
        return False
    w, nxt = m.group(1).lower(), m.group(2).lower()
    if w.endswith("ing") or nxt == "by":           # "Organized by ..." is passive
        return False
    return w in _VERBS or w.endswith("ed")


def full_sentence(text: str) -> bool:
    """A fact you already wrote as a first-person sentence ("At Example TV, I worked ..."): used as it is."""
    return bool(re.search(r"(?<!\w)I(?!\w)", text)) and text[:1].isupper()


def _lcfirst(text: str) -> str:
    # Keep acronyms ("GPT-based") and names as they are.
    return text if len(text) > 1 and text[1].isupper() else text[:1].lower() + text[1:]


def _end(text: str) -> str:
    text = text.strip()
    return text if not text or text[-1] in ".!?" else text + "."


def _article(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def frame(fact_id: str, text: str, usable: dict[str, str]) -> str:
    """'As a <title> at <org>, I <fact>.' when the role line is an outreach fact, else 'I <fact>.'
    A fact that is already a first-person sentence is used as it is."""
    if full_sentence(text):
        return _end(text)
    roles = [f[: -len("-role")] for f in usable if f.endswith("-role")]
    fam = max((f for f in roles if fact_id.startswith(f + "-")), key=len, default=None)
    body = _end(_lcfirst(text))
    if fam:
        r = parse_role(usable[fam + "-role"])
        # Reach-out messages leave the Laidlaw title out (owner decision 2026-12-31); CVs and letters keep it.
        r["title"] = " & ".join(p for p in prose_title(r["title"]).split(" & ") if "laidlaw" not in p.lower())
        if r["title"]:
            return f"As {_article(r['title'])} {r['title']} at {r['org']}, I {body}"
        return f"At {r['org']}, I {body}"
    return f"I {body}"


def pick_credibility(profile: Profile, usable: dict[str, str], context: str, n: int) -> list[str]:
    """Top-n facts by keyword overlap with what you know about the recipient (same scoring as the
    Tailor). Only facts that read as a sentence after "I" are candidates."""
    skip = set(profile.slot_ids())
    cands = [fid for fid in usable
             if fid not in skip and not fid.endswith("-role")
             and any(fnmatch.fnmatchcase(fid, p) for p in profile.credibility)
             and not any(fnmatch.fnmatchcase(fid, p) for p in profile.exclude)
             and (sentence_ready(usable[fid]) or full_sentence(usable[fid]))]
    weights = rarity_weights([usable[f] for f in cands])
    stems = _stems(context)
    ranked = sorted(cands, key=lambda f: -score(usable[f], stems, weights))   # stable: ties keep file order
    return ranked[:n]


# ---------------------------------------------------------------- templates and checks


# Subject-line descriptions (also read by the Reviewer as template text).
SUBJECT_WHO = ("Laidlaw Scholar at Brown University", "Brown University Student")
PLACEHOLDER = re.compile(r"\[[A-Z]{2}[^\]]*\]")     # "[WHY THEM: ...]", "[YOUR TIMES ...]"


def _template(key: str, tdir: Path) -> tuple[str, str]:
    """(subject template, body template)."""
    path = tdir / f"{key}.txt"
    if not path.exists():
        raise OutreachError(f"template {path} missing")
    raw = path.read_text(encoding="utf-8").strip("\n")
    subject = ""
    if raw.startswith("Subject:"):
        first, _, raw = raw.partition("\n")
        subject = first[len("Subject:"):].strip()
    return subject, raw.strip("\n")


def _fill(tpl: str, values: dict) -> str:
    out = string.Template(tpl).safe_substitute(values)
    left = re.findall(r"\$[a-z_]+", out)
    if left:
        raise OutreachError(f"template uses unknown placeholders: {', '.join(sorted(set(left)))}")
    # An empty slot (no Laidlaw line, no credibility fact) must not leave double spaces behind.
    lines = [re.sub(r"\s+([.,?])", r"\1", re.sub(r"[ \t]+", " ", ln)).strip() for ln in out.split("\n")]
    return "\n".join(lines)


def _words(text: str) -> int:
    return len(re.findall(r"\S+", text))


def _sentences(text: str) -> int:
    return len([s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()])


def check(key: str, body: str, glue_and_typed: str) -> list[str]:
    """Problems to fix before sending. `body` is greeting to last line; `glue_and_typed` is the text
    that is not a fact (only that is checked for flowery words: your facts are already approved)."""
    cfg = _cfg()
    problems = []
    limit = cfg.get("max_words", {}).get(key)
    text = body.split("\n", 1)[1] if re.match(r"(Dear|Hello|Hi)\b", body) else body
    if limit and _words(text) > limit:
        problems.append(f"{_words(text)} words; limit for {key} is {limit}. Shorten --why or use one fact (--fact).")
    if key == "thank-you" and not 4 <= _sentences(text) <= 6:
        problems.append(f"thank-you note has {_sentences(text)} sentences; Brown's guide says 4-6.")
    low = body.lower()
    # Asking a recruiter about roles is the point of the message; the hiring-phrase ban is for other contacts.
    for b in ([] if key.endswith("recruiter") else cfg.get("banned", [])):
        if b.lower() in low:
            problems.append(f"banned phrase {b!r}: never ask a contact about hiring.")
    flowery = [w for w in cfg.get("flowery", []) if re.search(r"\b" + re.escape(w.lower()) + r"\b", glue_and_typed.lower())]
    if flowery:
        problems.append(f"flowery words (Brown: be clear, not boastful): {', '.join(flowery)}")
    for ph in PLACEHOLDER.findall(body):
        problems.append(f"fill in {ph}")
    return problems


def _never_hits(text: str, words: list[str]) -> list[str]:
    """Never-say words found in text: whole words, case ignored."""
    return [w for w in words if text and re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", text, re.I)]


def _verbatim_ok(fact: str, out: str) -> bool:
    core = fact.strip().rstrip(".")
    return core in out or _lcfirst(core) in out


# ---------------------------------------------------------------- the drafter


@dataclass
class Draft:
    kind: str = ""
    channel: str = ""
    path: Path | None = None
    blocked: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)       # e.g. "salutation guessed from role"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "draft"


def _job_context(conn, org_id: int | None, title: str | None) -> str:
    """Title and posting text of the job you applied for (to pick fit lines); empty without a title."""
    if not title:
        return ""
    row = conn.execute("SELECT posting_text, notes FROM opportunities WHERE org_id IS ? AND title = ? ORDER BY id DESC",
                       (org_id, title)).fetchone()
    return " ".join(x or "" for x in (title, row["posting_text"] if row else "", row["notes"] if row else ""))


def _previous_draft(out_dir: Path, person_id: int | None) -> dict | None:
    """Most recent first-contact draft for this person (its subject and kind feed the follow-up)."""
    if not person_id or not out_dir.exists():
        return None
    best = None
    for f in sorted(out_dir.glob("*.facts.json")):
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if rec.get("person_id") == person_id and rec.get("kind") in ("inquiry", "informational", "applied-lead"):
            best = rec
    return best


def draft(conn, person_id: int | None = None, org_id: int | None = None, *, kind: str | None = None,
          channel: str | None = None, why: str | None = None, point: str | None = None,
          when: str | None = None, suggestions: str | None = None, fact_ids: list[str] | None = None,
          salutation: str | None = None, tone: str | None = None, today: date | None = None,
          facts_path: Path | None = None, profile_path: Path | None = None,
          templates: Path | None = None, out_dir: Path | None = None, shared: str | None = None,
          why_source: str = "typed", exclude_facts: list[str] | None = None,
          out_path: Path | None = None, log_event: bool = True, applied_for: str | None = None,
          laidlaw: bool | None = None) -> Draft:
    """Write one draft and its citation file. Returns what happened; nothing is sent.

    shared: a warm-signal name (People finder); if data/outreach.yaml maps it to a line, that line opens
    the message. why_source: "typed" (you wrote --why) or "evidence" (built from their paper title).
    exclude_facts: fact ids never to use (the Reviewer's fixer). out_path: overwrite this exact file
    instead of picking a new name (so a fixed draft keeps its path). log_event=False: no "drafted" event
    (the Reviewer's fixer remaking a draft that was already logged).
    applied_for: title of a job you applied for. A team lead / hiring manager gets the applied-lead message
    (asks them to look at the application); anyone else gets the informational one with the single line
    "I recently applied for the <title> position." and no request about it.
    laidlaw: True = include the Laidlaw funding sentence, False = leave it out, None = include it only if
    the org has a summer-list job (not screened out). An informational message carries it only with
    applied_for (a Dive Deeper message). The subject line and signature never change."""
    cfg = _cfg()
    today = today or date.today()
    tdir = Path(templates or ROOT / cfg.get("templates", "prompts/outreach"))
    out_dir = Path(out_dir or ROOT / cfg.get("out_dir", "data/drafts"))
    r = load_recipient(conn, person_id, org_id)
    res = Draft()

    # Remember how to address this person when you tell us (stored per person).
    if r.person_id and (salutation or tone):
        tracker.upsert_person(conn, r.name, r.org_id, salutation=salutation, tone=tone)
        conn.commit()
    tone = tone or r.tone or default_tone(r)
    sal = salutation or r.salutation or default_salutation(r)
    if not (salutation or r.salutation) and r.name:
        res.notes.append(f"salutation '{sal}' is a default from their role; set it with --salutation")

    res.kind = kind or choose_kind(r, tone)
    if applied_for and not kind and res.kind in ("inquiry", "informational"):
        res.kind = "applied-lead" if is_lead(r) else "informational"
    if res.kind == "applied-lead" and not applied_for:
        raise OutreachError("an applied-lead message needs the job title: pass applied_for")
    if res.kind not in KINDS:
        raise OutreachError(f"unknown kind {res.kind!r}; expected one of {', '.join(KINDS)}")
    res.channel = channel or choose_channel(r)
    if res.kind in ("followup", "thank-you") and not r.person_id:
        raise OutreachError(f"a {res.kind} goes to a person: give a person id")

    # Pacing first (hard rule): blocked means no file at all.
    chk = tracker.can_contact(conn, r.org_id, r.person_id, today, thread=res.kind in ("followup", "thank-you"))
    res.warnings = list(chk.warnings)
    if not chk.ok:
        res.blocked = list(chk.reasons)
        return res

    profile = load_profile(profile_path)
    usable = _usable_facts(profile, facts_path)
    for fid in exclude_facts or []:
        # Only credibility facts can be left out; name, intro and signature are always needed.
        if fid not in (profile.name, profile.intro, profile.laidlaw, *profile.signature):
            usable.pop(fid, None)
    key = (f"linkedin-{res.kind}" if res.channel == "linkedin"
           and res.kind in ("inquiry", "informational", "recruiter", "applied-lead")
           else res.kind)
    # Shared-background opener: your own sentence, backed by an approved fact that is cited, not quoted.
    shared_line, shared_ids = "", []
    if shared and shared in profile.shared:
        spec = profile.shared[shared]
        fid, line = spec.get("fact", ""), spec.get("line", "").strip()
        known = {f.id: f for f in factbank.load(facts_path).facts}
        if fid not in known or known[fid].status != "approved":
            raise OutreachError(f"data/outreach.yaml shared.{shared}: fact {fid!r} must exist and be approved")
        if line:
            shared_line, shared_ids = _end(line) + " ", [fid]
    subject_tpl, body_tpl = _template(key, tdir)

    # Credibility facts: yours to choose with --fact, else best match to the recipient.
    cred_ids: list[str] = []
    if "$credibility" in body_tpl:
        if fact_ids:
            bad = [f for f in fact_ids if f not in usable]
            if bad:
                raise OutreachError(f"--fact not an approved outreach fact: {', '.join(bad)}")
            cred_ids = list(fact_ids)
        else:
            n = 1 if key.startswith("linkedin") else 2
            cred_ids = pick_credibility(profile, usable, f"{why or ''} {r.context} {_job_context(conn, r.org_id, applied_for)}", n)

    prev = _previous_draft(out_dir, r.person_id)
    last_sent = conn.execute("SELECT max(at) AS at FROM events WHERE person_id=? AND type='sent'",
                             (r.person_id,)).fetchone()["at"] if r.person_id else None
    prev_kind = (prev or {}).get("kind") or ("informational" if tone == "warm" else "inquiry")
    topic = (f"your work at {r.org}" if prev_kind == "informational"
             else f"my application at {r.org}" if prev_kind == "applied-lead"
             else f"research and internship opportunities at {r.org} for {cfg.get('season', '')}")

    use_laidlaw = summer_org(conn, r.org_id) if laidlaw is None else laidlaw
    if res.kind == "informational" and not applied_for:
        use_laidlaw = False          # an informational chat is about their work; the line belongs to an applied job
    typed = {
        "why": _end(why) if why else (ROLE_WHY.format(role=role_words(r)) if role_words(r) else ""),
        "point": _end(point) if point else "[ONE SPECIFIC POINT FROM THE CALL, e.g. I especially enjoyed hearing about ...]",
        "when": f" {when.strip()}" if when else "",
        "suggestions": f" {suggestions.strip()}" if suggestions else "",
    }
    values = {
        **typed,
        "salutation": sal, "org": r.org or "[ORGANIZATION]", "interest_org": interest_line(r), "interest": interest_line(r, asks=True), "shared": shared_line,
        "name": usable[profile.name], "intro": _end(usable[profile.intro]),
        "laidlaw": _end(usable[profile.laidlaw]) if profile.laidlaw and use_laidlaw else "",
        "applied": f"I recently applied for the {applied_for} position. " if applied_for else "",
        "applied_title": applied_for or "",
        "subject_who": SUBJECT_WHO[0] if profile.laidlaw else SUBJECT_WHO[1],
        "credibility": " ".join(frame(f, usable[f], usable) for f in cred_ids),
        "season": cfg.get("season", ""), "call_minutes": cfg.get("call_minutes", "15-20"),
        "availability": profile.availability or "[YOUR TIMES, e.g. Tuesdays and Thursdays after 3 p.m. ET]",
        "sent_date": last_sent or "[DATE OF YOUR FIRST MESSAGE]",
        "topic": topic,
        "original_subject": (prev or {}).get("subject") or "[SUBJECT OF YOUR FIRST MESSAGE]",
    }

    # Drop the second credibility fact if the message is over its word limit.
    limit = cfg.get("max_words", {}).get(key)
    body = _fill(body_tpl, values)
    while limit and not fact_ids and len(cred_ids) > 1 and _words(body.split("\n", 1)[1]) > limit:
        cred_ids.pop()
        values["credibility"] = " ".join(frame(f, usable[f], usable) for f in cred_ids)
        body = _fill(body_tpl, values)
    subject = _fill(subject_tpl, values) if subject_tpl and res.channel == "email" else ""

    closing = "Warm regards," if tone == "warm" else "Best regards,"
    short_sig = key.startswith("linkedin") or res.kind in ("followup", "thank-you")
    sig_ids = [profile.name] if short_sig or not profile.signature else profile.signature
    if res.channel == "linkedin":              # LinkedIn shows who wrote it: no name, closing or signature
        closing, sig_ids = "", []
    signature = "\n".join(usable[f] for f in sig_ids)

    # Self-check: every fact used is in the text, verbatim.
    slots = {"$name": profile.name, "$intro": profile.intro, "$laidlaw": profile.laidlaw}
    used = [fid for ph, fid in slots.items() if fid and ph in body_tpl and (ph != "$laidlaw" or values["laidlaw"])]
    used += cred_ids + [f for f in sig_ids if f not in used]
    full = f"{subject}\n{body}\n{signature}"
    missing = [f for f in used if not _verbatim_ok(usable[f], full)]
    if missing:
        raise OutreachError(f"internal check failed: facts not verbatim in draft: {', '.join(missing)}")

    # Text that is not one of your facts (template + what you typed): checked for flowery words.
    glue = body
    for f in used:
        glue = glue.replace(usable[f].rstrip("."), "").replace(_lcfirst(usable[f].rstrip(".")), "")
    # Never-say words (data/outreach.yaml) in anything the app wrote. The org name is theirs, not ours.
    if profile.never_say:
        scan = f"{subject}\n{glue}".replace(r.org, "") if r.org else f"{subject}\n{glue}"
        why_text = typed["why"] if why else ""
        rest = scan.replace(why_text, "") if why_text else scan
        in_rest = _never_hits(rest, profile.never_say)
        in_why = _never_hits(why_text, profile.never_say)
        if in_rest or (in_why and why_source != "evidence"):
            res.blocked = [f"never-say word in the message text: {', '.join(in_rest or in_why)}"]
            return res
        for w in in_why:
            res.warnings.append(f"why-line mentions '{w}' (from their paper title); decide before sending")
    res.problems = check(key, body, f"{subject}\n{glue}")
    res.facts = list(dict.fromkeys(used + shared_ids))

    # Write the draft and its citation file.
    who = r.name or r.org
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{today.isoformat()}-{_slug(who)}-{key}"
    path, i = out_dir / f"{stem}.txt", 2
    while path.exists() and not out_path:
        path, i = out_dir / f"{stem}-{i}.txt", i + 1
    if out_path:
        path = Path(out_path)
    to = r.email if res.channel == "email" else r.profile_url
    head = ["=== DRAFT: not sent. Read it, then copy it into your mail client or LinkedIn yourself. ==="]
    head += [f"CHECK FIRST: {w}" for w in res.warnings]
    head += [f"FIX BEFORE SENDING: {p}" for p in res.problems]
    head += [f"NOTE: {n}" for n in res.notes]
    head.append(f"To: {to or '[NO ' + ('EMAIL' if res.channel == 'email' else 'PROFILE URL') + ' IN TRACKER]'}"
                + ("  (LinkedIn: open it yourself; the app never visits it)" if res.channel == "linkedin" else ""))
    if subject:
        head.append(f"Subject: {subject}")
    text = "\n".join(head) + "\n" + "-" * 60 + "\n" + (f"{body}\n\n{closing}\n{signature}\n" if closing else f"{body}\n")
    path.write_text(text, encoding="utf-8")
    rec = {"kind": res.kind, "template": key, "channel": res.channel, "person_id": r.person_id,
           "org_id": r.org_id, "to": to, "subject": subject, "facts": res.facts, "tone": tone,
           "salutation": sal, "warnings": res.warnings, "problems": res.problems,
           "cited_not_quoted": shared_ids, "applied_for": applied_for,
           "typed": {k: v for k, v in (("why", why), ("point", point)) if v},
           # For the Reviewer: everything needed to make this draft again, and the hash of what was written.
           "kind_file": "draft", "made_on": today.isoformat(), "made_hash": hashlib.sha256(path.read_bytes()).hexdigest(),
           "inputs": {"kind": res.kind, "channel": res.channel, "why": why, "point": point, "when": when,
                      "suggestions": suggestions, "fact_ids": fact_ids, "salutation": salutation,
                      "tone": tone, "shared": shared, "why_source": why_source,
                      "exclude_facts": list(exclude_facts or []),
                      "applied_for": applied_for, "laidlaw": laidlaw}}
    path.with_suffix(".facts.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    res.path = path

    if log_event:
        tracker.record_event(conn, "drafted", person_id=r.person_id, org_id=r.org_id, at=today,
                             notes=f"{key} draft: {path.name}")
    return res
