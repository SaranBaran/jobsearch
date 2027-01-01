"""Reviewer (stage 6): reads a finished CV, cover letter or outreach draft and blocks anything that is
not traceable to an approved fact, a tracker row or the job posting, or that breaks a rule.

Blocking checks decide pass/fail and never use an LLM (same result every run). Quality notes from the
LLM are suggestions only. A pass is tied to the file's sha256, so any edit means a new review.
Nothing here sends anything.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

VERDICTS = ("pass", "pass_with_ok", "fail", "needs_you")
# You can OK only "is this true?" items. Never-say words, banned phrases, placeholders, recipient and
# packet problems are rules, not facts, so they always need a fix.
OK_CODES = ("unknown_name", "unknown_number", "unknown_date")


class ReviewError(Exception):
    """A review action that cannot be done (file missing, item not OK-able ...). Message is for you."""


@dataclass
class Item:
    code: str                 # e.g. unknown_number, fact_changed, never_say
    message: str
    where: str = ""           # e.g. "paragraph 3" or "line 2"
    token: str = ""           # the name/number/word that triggered it
    fixable: bool = False     # True: the drafter can regenerate without it
    fact_id: str = ""         # the fact behind it, when there is one


@dataclass
class Report:
    path: str
    kind: str                 # cv | cover | draft
    verdict: str
    blocking: list[Item] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    accepted: list[Item] = field(default_factory=list)   # items you OK'd
    warnings: list[Item] = field(default_factory=list)   # layout notes (line fill, widows): never block
    file_hash: str = ""
    round: int = 1
    packet: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)


# ---------------------------------------------------------------- store


def file_hash(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save_report(conn, r: Report) -> int:
    cur = conn.execute("""INSERT INTO reviews (path, file_hash, packet, round, verdict, report_json)
                          VALUES (?, ?, ?, ?, ?, ?)""",
                       (str(Path(r.path).resolve()), r.file_hash, r.packet or None, r.round, r.verdict, r.to_json()))
    conn.commit()
    return cur.lastrowid


def current_status(conn, path: Path) -> str | None:
    """Verdict of the latest review of this exact file content; None if edited since or never reviewed."""
    path = Path(path).resolve()
    if not path.exists():
        return None
    return status_for_hash(conn, path, file_hash(path))


def status_for_hash(conn, path: Path, h: str) -> str | None:
    """Verdict of the latest review of `path` with content hash `h` (bytes the caller already read); None if
    that content was never reviewed."""
    path = Path(path).resolve()
    row = conn.execute("""SELECT verdict FROM reviews WHERE path = ? AND file_hash = ?
                          ORDER BY id DESC LIMIT 1""", (str(path), h)).fetchone()
    if not row:
        return None
    # A later single-file review can't hide a packet problem (CV vs letter) found for this same content.
    pk = conn.execute("""SELECT verdict FROM reviews WHERE path = ? AND file_hash = ? AND packet IS NOT NULL
                         ORDER BY id DESC LIMIT 1""", (str(path), h)).fetchone()
    worst = max([row["verdict"]] + ([pk["verdict"]] if pk else []), key=VERDICTS.index)
    return worst


def oks_for(conn, path: Path) -> set[str]:
    """Items you OK'd for this exact file content."""
    path = Path(path).resolve()
    if not path.exists():
        return set()
    rows = conn.execute("SELECT item FROM review_oks WHERE path = ? AND file_hash = ?",
                        (str(path), file_hash(path))).fetchall()
    return {r["item"] for r in rows}


# ---------------------------------------------------------------- reading files and sources

import re  # noqa: E402

import docx  # noqa: E402
import yaml  # noqa: E402

from .. import facts as factbank  # noqa: E402
from ..config import ROOT, settings  # noqa: E402
from .. import llm  # noqa: E402
from . import coverletter, outreach, pagecheck, tailor  # noqa: E402

RULE = "-" * 60                     # outreach drafts: app notes above this line, the message below
MONTHS = {m for m in ("January February March April May June July August September October November December "
                      "Jan Feb Mar Apr Jun Jul Aug Sep Sept Oct Nov Dec").split()}
# Capitalized words that are never names on their own.
COMMON = {"I", "Dear", "Hi", "Hello", "Best", "Warm", "Sincerely", "Thank", "Thanks", "Dr", "Prof", "Mr", "Ms",
          "Mrs", "Mx", "Professor", "As", "My", "Your", "We", "Our", "The", "A", "An", "In", "On", "At", "It",
          "This", "That", "These", "Those", "If", "When", "While", "And", "But", "Or", "So", "Re", "Subject",
          "To", "From", "For", "With", "By", "Of", "Present", "Team", "Hiring", "Committee", "What"}
URL_OR_EMAIL = re.compile(r"(https?://\S+|www\.\S+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+)")
WORD = re.compile(r"[^\W\d_][\w’'-]*")
NUMBER = re.compile(r"\d[\d,.]*")
LETTER_DATE = re.compile(r"^(%s) \d{1,2}, \d{4}$" % "|".join(sorted(MONTHS)))


def _kind(path: Path, rec: dict | None) -> str:
    if rec and rec.get("kind_file"):
        return rec["kind_file"]
    if path.suffix == ".txt":
        return "draft"
    return "cv" if rec and "cv" in rec else "cover"


def read_file(path: Path) -> tuple[str, dict | None]:
    """(text that will be sent or submitted, citation record or None).
    Drafts: the Subject line plus everything below the 60-dash line. .docx: page header + body paragraphs."""
    path = Path(path)
    if not path.exists():
        raise ReviewError(f"file not found: {path}")
    recf = path.with_suffix(".facts.json")
    try:
        rec = json.loads(recf.read_text(encoding="utf-8")) if recf.exists() else None
    except (OSError, json.JSONDecodeError):
        rec = None
    if path.suffix == ".txt":
        raw = path.read_text(encoding="utf-8")
        head, sep, body = raw.partition(RULE)
        subject = [ln for ln in head.splitlines() if ln.startswith("Subject: ")]
        text = "\n".join(subject + [body.strip("\n")]) if sep else raw
        return text, rec
    d = docx.Document(str(path))
    lines = [p.text for s in d.sections for p in s.header.paragraphs if p.text.strip()]
    lines += [p.text for p in d.paragraphs]
    return "\n".join(lines), rec


def _clean(text: str) -> str:
    return URL_OR_EMAIL.sub(" ", text or "")


def _words(text: str) -> set[str]:
    return {_strip_possessive(w) for w in WORD.findall(_clean(text))}


def _numbers(text: str) -> set[str]:
    return {_norm_number(n) for n in NUMBER.findall(_clean(text))}


def _strip_possessive(w: str) -> str:
    w = w.rstrip("-’'")
    return re.sub(r"[’']s$", "", w)


def _norm_number(n: str) -> str:
    return n.rstrip(".,").replace(",", "")


def tokens(text: str) -> list[tuple[str, str, int, bool]]:
    """(token, type, line number, sentence start) for every name-like word, number and month name.
    type: name | number | date."""
    out = []
    for ln, line in enumerate(text.splitlines(), 1):
        if LETTER_DATE.match(line.strip()):
            continue                                  # the letter's own date line ("December 23, 2026")
        clean = _clean(line)
        for m in WORD.finditer(clean):
            w = _strip_possessive(m.group(0))
            if not w or not w[0].isupper():
                continue
            before = clean[:m.start()].rstrip()
            start = before == "" or before[-1] in ".!?:"
            out.append((w, "date" if w in MONTHS else "name", ln, start))
        for m in NUMBER.finditer(clean):
            out.append((_norm_number(m.group(0)), "number", ln, False))
    return out


def _tracker_text(conn, rec: dict) -> str:
    parts = []
    pid, oid = rec.get("person_id"), rec.get("org_id")
    if pid:
        p = conn.execute("""SELECT p.name, p.role, p.email, p.salutation, o.name AS org FROM people p
                            LEFT JOIN organizations o ON o.id = p.org_id WHERE p.id = ?""", (pid,)).fetchone()
        if p:
            parts += [p["name"], p["role"], p["salutation"], p["org"]]
        parts += [r["at"] for r in conn.execute("SELECT at FROM events WHERE person_id = ?", (pid,))]
    if oid:
        o = conn.execute("SELECT name, interest FROM organizations WHERE id = ?", (oid,)).fetchone()
        if o:
            parts += [o["name"], o["interest"]]
    # Who it was addressed to, as recorded; for a cover letter also the org and position you named
    # (the packet check compares the org with the posting).
    for key in ("to", "salutation", "org", "position", "applied_for"):
        parts.append(rec.get(key) or "")
    return "\n".join(x for x in parts if x)


def _evidence_text(conn, rec: dict) -> str:
    pid = rec.get("person_id")
    if not pid:
        return ""
    row = conn.execute("SELECT evidence_json FROM people WHERE id = ?", (pid,)).fetchone()
    try:
        return "\n".join(e.get("quote", "") for e in json.loads(row["evidence_json"] or "[]")) if row else ""
    except json.JSONDecodeError:
        return ""


def _glue_text(kind: str, rec: dict, profile_path: Path | None, base_path: Path | None,
               templates: Path | None, glue_path: Path | None) -> str:
    """Template text the app itself writes (not a claim): templates, glue, settings, profile strings."""
    parts = []
    if kind == "draft":
        tdir = Path(templates or ROOT / settings["outreach"].get("templates", "prompts/outreach"))
        parts += [f.read_text(encoding="utf-8") for f in sorted(tdir.glob("*.txt"))]
        o = settings["outreach"]
        parts += [o.get("season", ""), o.get("call_minutes", ""), *outreach.SUBJECT_WHO,
                  outreach.ROLE_WHY.replace("{role}", ""), "Warm regards, Best regards,"]
        try:
            prof = outreach.load_profile(profile_path)
            parts.append(prof.availability or "")
            parts += [spec.get("line", "") for spec in prof.shared.values()]
        except outreach.OutreachError:
            pass
    elif kind == "cover":
        g = Path(glue_path or ROOT / settings["cover"].get("glue", "prompts/cover/letter.txt"))
        if g.exists():
            parts.append(g.read_text(encoding="utf-8"))
        parts.append("Sincerely, Dear Hiring Committee")
    else:
        b = Path(base_path or ROOT / settings["tailor"].get("base", "data/cv_base.yaml"))
        if b.exists():
            parts += [s.heading for s in tailor.load_plan(b).sections]
        parts += settings["tailor"].get("headings", [])
    return "\n".join(x for x in parts if x)


def sources(conn, rec: dict, kind: str, *, facts_path: Path | None = None, profile_path: Path | None = None,
            base_path: Path | None = None, templates: Path | None = None,
            glue_path: Path | None = None) -> dict[str, str]:
    """Text of every allowed source, by name: facts (approved for this kind of file), glue, tracker,
    evidence, posting."""
    use = "outreach" if kind == "draft" else "cv"
    posting = ""
    if rec.get("posting"):
        pp = Path(rec["posting"])
        pp = pp if pp.is_absolute() else ROOT / pp
        posting = pp.read_text(encoding="utf-8") if pp.exists() else ""
    pending = set(rec.get("pending_facts") or [])          # drafted lines the CV lists for your approval
    # The one exception to "approved for this kind of file": a letter may quote the outreach-only Laidlaw
    # sentence, when its own record cites it.
    laidlaw = coverletter.LAIDLAW_FACT if kind == "cover" and coverletter.LAIDLAW_FACT in (rec.get("facts") or []) else None
    facts = [f for f in factbank.load(facts_path).facts
             if (use in f.allowed_uses or (f.id == laidlaw and "outreach" in f.allowed_uses))
             and (f.status == "approved" or f.id in pending)]
    return {"facts": "\n".join(f.text for f in facts),
            "glue": _glue_text(kind, rec, profile_path, base_path, templates, glue_path),
            "tracker": _tracker_text(conn, rec),
            "evidence": _evidence_text(conn, rec),
            "posting": posting}


# ---------------------------------------------------------------- the review


def _typed_text(rec: dict) -> str:
    vals = []
    inputs = rec.get("inputs") or {}
    # An app-written (Auto-filled) why is not her typing: its words get checked like any app text.
    skip = {"why"} if inputs.get("why_source") == "llm" else set()
    for d in (rec.get("typed") or {}, {k: v for k, v in inputs.items()
                                       if k in ("why", "point", "relate", "when", "suggestions") and k not in skip}):
        for v in d.values():
            vals += v if isinstance(v, list) else [v]
    return "\n".join(str(v) for v in vals if v)


def _fact_present(fid: str, ftext: str, text: str, kind: str = "cv") -> bool:
    """Cited fact shown verbatim (first letter may be lowercased, final period dropped). Role and
    education lines are re-laid out by Tailor, so for those every part must be present; a cover letter
    names only a role's title and org ("As a <title> at <org>")."""
    flat = " ".join(text.split())
    core = " ".join(ftext.strip().rstrip(".").split())
    if core in flat or (core[:1].lower() + core[1:]) in flat:
        return True
    if fid.endswith("-role") or "|" in ftext:
        parts = tailor.parse_role(ftext)
        keys = ("org", "title") if kind == "cover" else ("org", "title", "loc", "dates", "sub")
        if kind == "cover":
            parts["title"] = tailor.prose_title(parts["title"])
        need = [parts[k] for k in keys if parts.get(k)]
    elif fid.startswith("edu-"):
        parts = tailor.parse_edu(ftext)
        need = [parts["school"], parts["degree"]] + [x.strip() for x in parts["right"].split("|")]
    else:
        return False
    return all(" ".join(x.split()) in flat for x in need if x)


def record_base(rec: dict | None, base_path: Path | None) -> Path | None:
    """The layout file to check either/or groups against: the caller's, else the one the file was made
    from (its citation record), else None (the default from settings)."""
    if base_path is not None:
        return Path(base_path)
    b = (rec or {}).get("base_path")
    if not b:
        return None
    return Path(b) if Path(b).is_absolute() else ROOT / b


def review(conn, path: Path, *, check_pages: bool = True, suggest: bool = False,
           facts_path: Path | None = None, profile_path: Path | None = None, base_path: Path | None = None,
           templates: Path | None = None, glue_path: Path | None = None) -> Report:
    """Review one file. Does not save (run_loop and the CLI save)."""
    path = Path(path).resolve()                      # reviews are keyed by the full path
    text, rec = read_file(path)
    base_path = record_base(rec, base_path)
    kind = _kind(path, rec)
    h = file_hash(path)
    rep = Report(path=str(path), kind=kind, verdict="pass", file_hash=h)
    if rec is None:
        rep.blocking.append(Item("no_record", "no citation file (.facts.json): can't tell where any claim "
                                 "comes from; check it yourself or make it again with the app"))
        rep.verdict = "needs_you"
        return rep
    edited = rec.get("made_hash") != h
    typed = _typed_text(rec)
    typed_words, typed_numbers = _words(typed), _numbers(typed)
    src = sources(conn, rec, kind, facts_path=facts_path, profile_path=profile_path, base_path=base_path,
                  templates=templates, glue_path=glue_path)
    known_words = set().union(*(_words(src[k]) for k in ("facts", "glue", "tracker", "evidence")))
    posting_words = _words(src["posting"])
    lower_ok = {w.lower() for w in _words(src["glue"] + "\n" + src["facts"])}
    known_numbers = set().union(*(_numbers(src[k]) for k in ("facts", "glue", "tracker", "evidence")))
    items: list[Item] = []

    def add(code, message, where="", token="", fact_id=""):
        in_typed = token and (token in typed_words or token in typed_numbers)
        fixable = not edited and not in_typed and code not in ("no_record", "pages_unchecked", "posting_missing", "followup_mismatch",
                                                         "never_say_unchecked", "pending_fact")
        items.append(Item(code, message, where, token, fixable, fact_id))

    # 1. Every name, number and date traces to a source.
    seen = set()
    for tok, typ, ln, start in tokens(text):
        if (tok, typ) in seen:
            continue
        if typ == "number":
            ok = tok in known_numbers
        elif typ == "date":
            ok = tok in known_words
        else:
            ok = (tok in known_words or tok in posting_words or tok in COMMON
                  or (start and (tok.lower() in lower_ok or re.search(r"(ing|ed|ly)$", tok) is not None)))
        if not ok:
            seen.add((tok, typ))
            what = {"number": "number", "date": "date", "name": "name"}[typ]
            add(f"unknown_{what}", f'"{tok}": {what} not in any approved fact, tracker row'
                + (" or the posting" if typ == "name" else "") + " (numbers about you need a fact)",
                f"line {ln}", tok)

    # 2. Cited facts appear unchanged (keeps planned work in future tense).
    all_facts = {f.id: f for f in factbank.load(facts_path).facts}
    items_of = rec.get("items") or {}
    for fid in rec.get("facts") or []:
        f = all_facts.get(fid)
        if f is not None and f.status == "pending" and fid in (rec.get("pending_facts") or []):
            add("pending_fact", f"{fid}: drafted line, not approved yet (see the .changes.md file): {f.text}",
                fact_id=fid)
            shown = _items_ok(f.text, items_of[fid], text) if fid in items_of else _fact_present(fid, f.text, text, kind)
            if not shown:
                add("fact_changed", f"{fid}: its drafted text is not in the file word for word", fact_id=fid)
        elif f is None or f.status != "approved":
            add("fact_changed", f"{fid}: cited but not an approved fact", fact_id=fid)
        elif fid in items_of:
            if not _items_ok(f.text, items_of[fid], text):
                add("fact_changed", f"{fid}: its items are not the approved ones", fact_id=fid)
        elif fid not in (rec.get("cited_not_quoted") or []) and not _fact_present(fid, f.text, text, kind):
            add("fact_changed", f"{fid}: its approved text is not in the file word for word", fact_id=fid)

    # 3. Either/or groups in cv_base.yaml (CV and cover letter).
    if kind in ("cv", "cover"):
        b = Path(base_path or ROOT / settings["tailor"].get("base", "data/cv_base.yaml"))
        cited = rec.get("facts") or []
        for grp in (tailor.load_plan(b).either_or if b.exists() else []):
            a = [x for x in cited if tailor._matches(x, grp.use)]
            o = [x for x in cited if tailor._matches(x, grp.otherwise)]
            if a and o:
                add("either_or_both", f"both forms used: {', '.join(a)} and {', '.join(o)} (only one per file)",
                    fact_id=o[0])
        if not rec.get("posting"):
            add("posting_missing", "made before postings were saved: names from the posting can't be checked; "
                "make it again or check it yourself")

    # 4. Outreach-only rules: never-say words, banned phrases, recipient.
    if kind == "draft":
        try:
            never = outreach.load_profile(profile_path).never_say
        except Exception as e:                        # missing or broken data/outreach.yaml
            never = []
            add("never_say_unchecked", f"never-say words not checked: {e}")
        for w in outreach._never_hits(text, never):
            add("never_say", f'never-say word "{w}" in the message', token=w)
        if not str(rec.get("template", "")).endswith("recruiter"):
            for bp in settings["outreach"].get("banned", []):
                if bp.lower() in text.lower():
                    add("banned", f"banned phrase {bp!r}: never ask a contact about hiring", token=bp)
        _recipient_check(conn, rec, text, add)
        if rec.get("kind") == "followup":
            for it in followup_items(conn, path, rec, text):
                add(it.code, it.message, it.where, it.token)

    # 5. Placeholders left in; pages.
    for ph in outreach.PLACEHOLDER.findall(text):
        add("placeholder", f"fill in {ph}", token=ph)
    if path.suffix == ".docx" and check_pages:
        n = pagecheck.page_count(path)
        if n is None:
            add("pages_unchecked", "pages not checked: LibreOffice (soffice) not found")
        elif n > 1:
            add("pages", f"{n} pages; must be 1")

    # Quality notes from the LLM: shown, never blocking.
    if suggest:
        rep.suggestions = suggestions(text, src["posting"] or None, kind)

    # Your OKs, then the verdict.
    oks = oks_for(conn, path)
    rep.accepted = [i for i in items if i.token and i.token in oks and not i.fixable and i.code in OK_CODES]
    rep.blocking = [i for i in items if i not in rep.accepted]
    rep.verdict = _verdict(rep)
    if kind == "cv" and path.suffix == ".docx":
        rep.warnings = layout_warnings(path)
    return rep


def _items_ok(ftext: str, items: list[str], text: str) -> bool:
    """Skills reordered / courses picked: every item is one of the fact's and all are in the file."""
    label, allowed = tailor.split_items(ftext)
    flat = " ".join(text.split())
    return set(items) <= set(allowed) and (label + ": " + ", ".join(items)) in flat


def layout_warnings(path: Path) -> list[Item]:
    """The owner's line rules for bullets: one line filled 92-99%, or two lines with the second 90-98% full;
    no widow (1-2 words alone on the last line). Shown, never blocking."""
    out = []
    for n, p in enumerate(docx.Document(str(path)).paragraphs, 1):
        is_bullet = (p._p.pPr is not None and p._p.pPr.numPr is not None) or "list" in p.style.name.lower()
        t = p.text.strip()
        if not is_bullet or not t:
            continue
        r, last = tailor.line_fill(t)
        where = f"paragraph {n}"
        if r <= 1.0 and not 0.92 <= r <= 0.99:
            out.append(Item("line_fill", f"bullet fills {r:.0%} of its line (aim 92-99%): {t[:60]}", where))
        elif 1.0 < r <= 2.0:
            if not 1.90 <= r <= 1.98:
                out.append(Item("line_fill", f"second line {r - 1:.0%} full (aim 90-98%): {t[:60]}", where))
            if last <= 2:
                out.append(Item("widow", f"{last} word(s) alone on the last line: {t[:60]}", where))
        elif r > 2.0:
            out.append(Item("line_fill", f"bullet runs past 2 lines: {t[:60]}", where))
    return out


def _recipient_check(conn, rec: dict, text: str, add) -> None:
    greet = next((ln for ln in text.splitlines() if re.match(r"(Dear|Hi|Hello)\b", ln.strip())), "")
    if not greet:
        return
    pid, oid = rec.get("person_id"), rec.get("org_id")
    if pid:
        row = conn.execute("SELECT name FROM people WHERE id = ?", (pid,)).fetchone()
        want = row["name"].split() if row and row["name"] else []
        if want and want[-1] not in greet and want[0] not in greet:
            add("recipient_mismatch", f'greeting "{greet.strip()}" does not name {row["name"]}')
    elif oid:
        row = conn.execute("SELECT name FROM organizations WHERE id = ?", (oid,)).fetchone()
        if row and row["name"] not in greet and "Team" not in greet:
            add("recipient_mismatch", f'greeting "{greet.strip()}" does not name {row["name"]}')


def _verdict(rep: Report) -> str:
    if not rep.blocking:
        return "pass_with_ok" if rep.accepted else "pass"
    return "fail" if all(i.fixable for i in rep.blocking) else "needs_you"


# ---------------------------------------------------------------- follow-ups and packets


def _first_contact(path: Path, person_id) -> tuple[Path, dict] | None:
    """Latest first-contact draft (inquiry / informational) to this person in the same folder."""
    best = None
    for f in sorted(path.parent.glob("*.facts.json")):
        if f == path.with_suffix(".facts.json"):
            continue
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if r.get("person_id") == person_id and r.get("kind") in ("inquiry", "informational", "applied-lead"):
            best = (f, r)
    return best


def followup_items(conn, path: Path, rec: dict, text: str) -> list[Item]:
    """A follow-up must go to the same person and org as the first email, in the same thread."""
    first = _first_contact(Path(path), rec.get("person_id"))
    if not first:
        return [Item("followup_mismatch", "no first email to this person found next to this follow-up")]
    _, frec = first
    out = []
    if frec.get("org_id") != rec.get("org_id"):
        out.append(Item("followup_mismatch", "follow-up's organization differs from the first email's"))
    subj = next((ln[len("Subject: "):] for ln in text.splitlines() if ln.startswith("Subject: ")), None)
    if frec.get("subject") and subj is not None and subj.strip() != f"Re: {frec['subject']}".strip():
        out.append(Item("followup_mismatch", f'subject should be "Re: {frec["subject"]}"'))
    return out


def org_question(conn, letter: Path) -> str | None:
    """The company name in this letter that you can confirm: its latest packet review couldn't find it in the
    posting ("Lumen Research Institute" when the posting says only "Lumen"). None = nothing to confirm."""
    letter = Path(letter).resolve()
    if not letter.exists():
        return None
    row = conn.execute("SELECT report_json FROM reviews WHERE path = ? AND file_hash = ? AND packet IS NOT NULL "
                       "ORDER BY id DESC LIMIT 1", (str(letter), file_hash(letter))).fetchone()
    for i in json.loads(row["report_json"])["blocking"] if row else []:
        m = re.search(r'names "(.*)", which', i["message"]) if i["code"] == "packet_org" else None
        if m:
            return m.group(1)
    return None


def confirm_org(conn, letter: Path) -> None:
    """You say the company name is right. Counts for this exact letter and name only; nothing else is OK'd."""
    org = org_question(conn, letter)
    if org is None:
        raise ReviewError("there is no company name to confirm for this letter")
    letter = Path(letter).resolve()
    conn.execute("INSERT INTO review_oks (path, file_hash, item, note) VALUES (?, ?, ?, ?)",
                 (str(letter), file_hash(letter), f"packet_org:{org}", "right company"))
    conn.commit()


def _posting_digest(rec: dict) -> str:
    """sha256 of the posting text a file was made for ('' if none): same text = same posting."""
    if not rec.get("posting"):
        return ""
    pp = Path(rec["posting"])
    pp = pp if pp.is_absolute() else ROOT / pp
    return hashlib.sha256(pp.read_bytes()).hexdigest() if pp.exists() else "missing:" + rec["posting"]


def _either_or_form(cited: list[str], base) -> str:
    """'role', 'bullet' or '' for the either/or groups in cv_base.yaml."""
    for grp in base.either_or if base else []:
        if any(tailor._matches(x, grp.use) for x in cited):
            return "role"
        if any(tailor._matches(x, grp.otherwise) for x in cited):
            return "bullet"
    return ""


def review_packet(conn, name: str, *, check_pages: bool = True, cvs_dir: Path | None = None,
                  covers_dir: Path | None = None, **src) -> list[Report]:
    """Review the CV and cover letter made for one job (same short name) together.
    Returns [cv report, cover report] (a missing file gets a report with packet_missing). Saves both."""
    cvs = Path(cvs_dir or ROOT / settings["tailor"].get("out_dir", "data/cvs"))
    covers = Path(covers_dir or ROOT / settings["cover"].get("out_dir", "data/covers"))
    paths = [cvs / f"{name}.docx", covers / f"{name}.docx"]
    reports, recs = [], []
    for p, kind in zip(paths, ("cv", "cover")):
        if p.exists():
            reports.append(review(conn, p, check_pages=check_pages, **src))
            recs.append(read_file(p)[1] or {})
        else:
            reports.append(Report(path=str(p), kind=kind, verdict="needs_you"))
            recs.append(None)
    extra: list[Item] = []
    confirmed: list[Item] = []         # the company name, when you said it is the right one
    if None in recs:
        missing = [str(p) for p, r in zip(paths, recs) if r is None]
        extra.append(Item("packet_missing", f"missing: {', '.join(missing)}"))
    else:
        cv_rec, cover_rec = recs
        if _posting_digest(cv_rec) != _posting_digest(cover_rec):
            extra.append(Item("packet_posting", "CV and cover letter were made for different postings"))
        post = sources(conn, cover_rec, "cover", **{k: v for k, v in src.items() if k == "facts_path"})["posting"]
        org = (cover_rec.get("inputs") or {}).get("org") or cover_rec.get("org") or ""
        if post and org and org.lower() not in post.lower():
            ok = f"packet_org:{org}" in oks_for(conn, paths[1])
            (confirmed if ok else extra).append(
                Item("packet_org", f'cover letter names "{org}", which is not in the posting'))
        b = Path(src.get("base_path") or ROOT / settings["tailor"].get("base", "data/cv_base.yaml"))
        base = tailor.load_plan(b) if b.exists() else None
        forms = {_either_or_form(cv_rec.get("facts") or [], base), _either_or_form(cover_rec.get("facts") or [], base)}
        if "role" in forms and "bullet" in forms:
            extra.append(Item("packet_either_or", "an either/or project is its own role in one file and a bullet "
                                                "in the other"))
    for r in reports:
        r.packet = name
        r.blocking += [Item(i.code, i.message) for i in extra]      # packet items need you: not auto-fixed
        r.accepted += confirmed
        r.verdict = _verdict(r)
        if Path(r.path).exists():
            save_report(conn, r)
    return reports


# ---------------------------------------------------------------- suggestions (never blocking)


def suggestions(text: str, posting: str | None, kind: str, chat=None) -> list[str]:
    """Up to 3 quality notes from the local LLM; [] when no LLM server is running."""
    chat = chat or llm.chat
    prompt = (ROOT / "prompts" / "reviewer" / "suggest.txt").read_text(encoding="utf-8")
    what = {"draft": "message", "cover": "cover letter", "cv": "CV"}.get(kind, "document")
    user = f"The {what}:\n{text}" + (f"\n\nThe job posting:\n{posting[:4000]}" if posting else "")
    try:
        out = chat([{"role": "system", "content": prompt}, {"role": "user", "content": user}])
    except llm.LLMUnavailable:
        return []
    return [ln.strip()[2:].strip() for ln in (out or "").splitlines() if ln.strip().startswith("- ")][:3]
