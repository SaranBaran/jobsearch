"""An answer for a form box nobody prepared (owner decision 2026-12-31). The LOCAL model does two small things: it picks
which approved facts answer the question, and, when the question asks about interest, writes one "I would like to ..."
sentence from the posting. What is said about her past is her approved text, word for word (rule 3). She reads the box
and presses Submit.

Not written: personal data, permits, pay, dates, consent, references, statements about using AI, and stories only she
can tell (a conflict, a mistake)."""
from __future__ import annotations

import re

from ..config import ROOT, settings
from .. import facts as factbank
from . import formfill as ff, outreach, tailor

_HERS = re.compile(r"\b(salary|compensation|pay|references?|referr\w*|consent|agree|certify|confirm|acknowledge|signature|dates?|when|deadline"
                   r"|phone|e-?mail|address|street|zip|postal|city|names?|links?|urls?|github|linkedin|website|portfolio|password|username|gpa|grades?|scores?"
                   r"|notice period|hear about|find out about|offers?|clearance|licen[cs]e|cover letter|how (many|much|long|often)|years"
                   r"|conflicts?|disagree\w*|mistakes?|fail\w*|weakness\w*|criticism|feedback|left|leaving|gaps?|accommodations?|anything else|additional information)\b", re.I)
_INTEREST = re.compile(r"\b(interest\w*|excit\w*|motivat\w*|curious|why|appeal\w*|hop(e|ing)|want|passion\w*|draws?|goals?|looking for)\b", re.I)
# A one-line box must clearly ask for more than a detail.
_OPEN = re.compile(r"\b(experiences?|projects?|interest\w*|excit\w*|motivat\w*|tell us|describe|skills?|proud\w*|accomplish\w*|achieve\w*|background)\b", re.I)
_CLAIM = re.compile(r"\b(my|mine|years|always|since|again|continue|further|passion\w*|thrilled|expert\w*|experience)\b", re.I)


def writable(f: dict) -> bool:
    """Is this left-over question ({label, kind, hint}) one the app may write an answer for?"""
    label = str(f.get("label") or "")
    text = f"{label} {f.get('hint') or ''}"
    if f.get("number") or f.get("tel") or not (f.get("kind") == "long" or f.get("kind") == "text" and _OPEN.search(label)):
        return False
    return len(label.split()) > 2 and not (_HERS.search(label) or ff.about_her_ai_use(label) or ff._PERSONAL.search(text)
                                           or ff._PERMIT.search(text) or ff._THIS_JOB.search(re.sub(r"\bthis (role|position|job|internship)\b", "", label)))


_EXPERIENCE = re.compile(r"\b(experienced?|exposure|familiar\w*|have you (ever )?(used|worked with|built|written)|proficien\w*|knowledge)\b", re.I)
_QUALIFIED = re.compile(r"\b(years?|professional\w*|commercial\w*|industr\w*|production|advanced|expert\w*|deep|extensive|strong|\d+)\b", re.I)


def experience(label: str, facts_path=None) -> str:
    """"Yes" to "Do you have experience with Docker?" when an approved fact of finished work names it; else "": the app
    never answers No, and leaves "professional experience" and years to her. Of tools joined by "or" one is enough."""
    names = [w.rstrip(".") for w in re.findall(r"(?<=[\s(/])[A-Z][\w+#.-]*", label) if w not in ("I", "Do", "Have", "Are")]
    if not names or not re.match(r"\W*(do|have|are) you\b", label, re.I) or not _EXPERIENCE.search(label) or _QUALIFIED.search(label) \
            or _HERS.search(label) or ff._PERSONAL.search(label) or ff._PERMIT.search(label) or ff._COUNTRY.search(label):
        return ""
    done = " ".join(f.text for f in factbank.approved_facts("cv", facts_path) if not re.search(r"\b(plan\w*|potentially)\b", f.text, re.I))
    has = [bool(re.search(rf"(?<![\w]){re.escape(n)}(?![\w+#])", done)) for n in names]
    return "Yes" if (any if re.search(r"\bor\b", label) else all)(has) else ""


def _facts(question: str, facts_path=None) -> list[str]:
    """Her approved stories, then the approved lines closest to the question, as first-person sentences. Work that is
    still planned is no accomplishment, and one line per CV wording is enough."""
    prof = outreach.load_profile()
    ok = {f.id: f.text for f in factbank.approved_facts("cv", facts_path)}
    fit = lambda t: not re.search(r"\b(plan(ning)?|potentially)\b", t, re.I) and not outreach._never_hits(t, prof.never_say)
    stories = [t for i, t in ok.items() if (i.startswith("project-story-") or i.endswith("-story")) and i != "project-story-lab" and fit(t)]
    lines = [i for i, t in ok.items() if t not in stories and fit(t) and not i.startswith(("mz-", "torture-map")) and not i.endswith(("-role", "-lab"))
             and (outreach.sentence_ready(t) or outreach.full_sentence(t) and i.endswith("-story"))]
    weights, stems = tailor.rarity_weights([ok[i] for i in lines]), tailor._stems(question)
    near = sorted(((tailor.score(ok[i], stems, weights), i) for i in lines), key=lambda x: -x[0])
    return [*dict.fromkeys(stories), *(outreach.frame(i, ok[i], ok) for n, i in near[:6] if n > 0)]


def _said(reply: str, source: str) -> str:
    """The model's sentence, or "" when it claims a past, is a sales line, or names what the form and posting don't."""
    say = (reply or "").strip().strip('"').split("\n")[0].strip()
    if not say.startswith("I would like to ") or not 7 <= len(say.split()) <= 35 or _CLAIM.search(say) or len(re.findall(r"[.!?](\s|$)", say)) > 1:
        return ""
    if any(re.search(rf"\b{re.escape(w)}\b", say, re.I) for w in settings["outreach"].get("flowery", [])):
        return ""
    if any(w.lower() not in source.lower() for w in re.findall(r"(?<=\s)[A-Z][\w-]+|\d[\d.,]*\d|\d", say)):
        return ""
    return say if say.endswith((".", "!", "?")) else say + "."


def write(question: str, hint: str, *, org: str, posting: str, ask, room: int = 0, short: bool = False, facts_path=None) -> tuple[str, bool]:
    """(the answer or "", does it hold for other companies too). ask(messages): the local model. room: the box's own
    limit in characters. short: a one-line box."""
    from . import coverletter
    asked = f"{question} {hint or ''}".strip()
    pick, like = (ROOT / "prompts" / "form_box.txt").read_text(encoding="utf-8").split("===")
    say = ""
    # A box that itself asks for no AI gets only her own approved text.
    about_her = re.sub(r"\bwe(['’]re| are|['’]d| would| want| hope)\b[^.?!]*", "", asked, flags=re.I)      # "We're interested in hearing ..."
    if _INTEREST.search(about_her) and posting and not ff.forbids_ai(asked):
        say = _said(ask([{"role": "system", "content": like.strip()},
                         {"role": "user", "content": f"Job at {org}: {coverletter.focus(posting)[:700]}\n\nQuestion: {asked}"}]), f"{asked} {org} {posting}")
    facts = _facts(asked, facts_path)
    reply = ask([{"role": "system", "content": pick.strip()},
                 {"role": "user", "content": "Facts:\n" + "\n".join(f"{n}. {' '.join(t.split()[:22])}" for n, t in enumerate(facts, 1))
                  + f"\n\nQuestion: {asked}\n\nReply with the numbers only."}]) if facts else ""
    picks = [int(x) for x in re.findall(r"\d+", reply)] if re.fullmatch(r"[\d\s,.and]+", reply or "") else []
    words = ff._word_limit(asked) or (45 if short else 170)
    fits = lambda t: len(t.split()) <= words and not 0 < room < len(t)
    out, used = "", False
    for n in list(dict.fromkeys(picks))[:2]:
        for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])", facts[n - 1]) if 1 <= n <= len(facts) else []:
            if not fits(f"{out} {sentence} {say}".strip()):
                break
            out, used = f"{out} {sentence}".strip(), True
    out = f"{out} {say}".strip()
    return (out, used and not say) if fits(out) else ("", False)
