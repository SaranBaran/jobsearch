"""One job's packet: tailored CV + cover letter + review, made in one go (no PDF, nothing sent).

Same steps as the CLI (`tailor make`, `cover make`, auto-review), minus the PDF export.
`make` never raises for an expected problem: it returns a Result with verdict 'failed'.
"""
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from .. import facts, tracker
from ..config import ROOT, settings
from . import coverletter, reviewer, reviewer_fix, scout, scout_fetch, scout_sources, tailor


@dataclass
class Result:
    name: str
    cv: Path | None
    cover: Path | None
    verdict: str                      # 'pass' | 'needs_you' | 'failed'
    problems: list[str] = field(default_factory=list)


class CVTooLong(Exception):
    """The CV is still over one page after dropping what it could. The file exists; the owner edits the plan."""
    def __init__(self, path: Path, pages: int, plan: Path):
        super().__init__(f"CV is {pages} pages")
        self.path, self.pages, self.plan = path, pages, plan


def packet_name(org: str, title: str, opp_id: int) -> str:
    """Lowercase ascii slug 'org-title-<id>'; the slug part is at most 60 characters."""
    slug = re.sub(r"[^a-z0-9]+", "-", f"{org} {title}".lower()).strip("-")[:60].strip("-")
    return f"{slug}-{opp_id}" if slug else str(opp_id)


def _save_posting(text: str, name: str) -> str:
    """Copy the posting to data/postings/<name>-<hash>.txt (the Reviewer reads it later); relative path."""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    rel = Path(settings["scout"].get("postings_dir", "data/postings")) / f"{name}-{digest}.txt"
    (ROOT / rel).parent.mkdir(parents=True, exist_ok=True)
    (ROOT / rel).write_text(text, encoding="utf-8")
    return str(rel)


def out_dirs() -> tuple[Path, Path]:
    """(CV folder, letter folder): the only places the web page may serve packet files from."""
    return (ROOT / settings.get("tailor", {}).get("out_dir", "data/cvs"),
            ROOT / settings["cover"].get("out_dir", "data/covers"))


# ---- the real makers (tests replace them) ----

def _make_cv(*, job_text, name, kind, track, **_) -> Path:
    cfg = settings.get("tailor", {})
    if tailor.is_phd_level(job_text):
        raise tailor.TailorError("this looks like a PhD or faculty-level posting, so no CV was made")
    base_path, layout, _note = tailor.choose_base(job_text, cfg, settings.get("scout", {}), kind=kind, track=track)
    plan = tailor.select(tailor.load_plan(base_path), job_text)
    out = ROOT / cfg.get("out_dir", "data/cvs") / f"{name}.docx"
    r = tailor.fit(plan, out, posting=_save_posting(job_text, name), base_path=base_path, layout=layout)
    tailor.save_plan(r.pop("final_plan"), out.with_suffix(".plan.yaml"))
    if r["pages"] is not None and r["pages"] > 1:
        raise CVTooLong(out, r["pages"], out.with_suffix(".plan.yaml"))
    return out


def _make_cover(*, job_text, name, org, position, why, why_source=None, laidlaw, conn, **_) -> Path:
    out = ROOT / settings["cover"].get("out_dir", "data/covers") / f"{name}.docx"
    r = coverletter.make(job_text, out, org=org, position=position, why=why, why_source=why_source, to="Hiring Committee",
                         conn=conn, posting_path=_save_posting(job_text, name), laidlaw=laidlaw)
    return r.path


def _review(*, conn, name, cv, cover, **_) -> list:
    """Fix what can be fixed on each file, then check the two together. Returns every Report.
    No quality notes from the model: the page doesn't show them (`review` on the command line does)."""
    reports = [reviewer_fix.safe_loop(conn, Path(p), suggest=False) for p in (cv, cover)]
    reports += reviewer.review_packet(conn, name)
    return reports


def _fetch_text(conn, opp, fetcher) -> str:
    """Get the posting text once and save it on the opportunity."""
    got = scout_sources.fetch_posting(opp["url"], fetcher or scout_fetch.Fetcher())
    cfg = settings.get("scout", {})
    tracker._set(conn, "opportunities", opp["id"], tracker.OPP_FIELDS,
                 {"posting_text": got.text, "term": scout.detect_term(f"{opp['title']}\n{got.text}"),
                  "kind": scout.job_kind(opp["title"], got.text, cfg)})
    conn.commit()
    return got.text


def make(conn, opp_id: int, *, why: str | None, why_source: str | None, fetcher=None,
         makers: dict | None = None, keep_cv: bool = False) -> Result:
    """Build the CV and letter for one saved job and review them. `why_source` ('typed' | 'llm') goes to the letter.
    keep_cv: the job was ready and only its Why changed: the CV (maybe edited by the owner) stays, and the old letter
    comes back if the new one can't be made."""
    old = {}
    if keep_cv:
        row = conn.execute("SELECT o.title, g.name FROM opportunities o LEFT JOIN organizations g ON g.id = o.org_id WHERE o.id = ?",
                           (opp_id,)).fetchone()
        name = packet_name(row["name"] or "", row["title"] or "", opp_id)
        old = {p: p.read_bytes() for p in out_dirs()[1].glob(f"{name}.*")}
    res = _make(conn, opp_id, why=why, why_source=why_source, fetcher=fetcher, makers=makers, keep_cv=keep_cv)
    if res.verdict == "failed":
        for p, data in old.items():
            p.write_bytes(data)
    return res


def _make(conn, opp_id: int, *, why, why_source, fetcher, makers, keep_cv) -> Result:
    m = {"cv": _make_cv, "cover": _make_cover, "review": _review, **(makers or {})}
    opp = conn.execute("SELECT o.*, g.name AS org_name, g.letter_name FROM opportunities o "
                       "LEFT JOIN organizations g ON g.id = o.org_id WHERE o.id = ?", (opp_id,)).fetchone()
    if opp is None:
        return Result("", None, None, "failed", [f"There is no saved job with id {opp_id}."])
    name = packet_name(opp["org_name"] or "", opp["title"] or "", opp_id)
    text = (opp["posting_text"] or "").strip()
    try:
        if not text:
            if not (opp["url"] or "").strip():
                raise scout_fetch.FetchError("no link")
            try:
                text = _fetch_text(conn, opp, fetcher).strip()
            except scout_fetch.FetchError:
                return Result(name, None, None, "failed", ["I couldn't get the posting text."])
        # Laidlaw counts only on a summer job (same rule as the CLI).
        laidlaw = bool(opp["laidlaw"]) and "summer" in (opp["lists"] or "").split(",")
        extra = []
        kept = out_dirs()[0] / f"{name}.docx"
        try:
            cv = kept if keep_cv and kept.exists() else m["cv"](job_text=text, name=name, kind=opp["kind"], track=opp["track"])
        except CVTooLong as e:             # keep the file; the letter and review still run
            cv = e.path
            extra = [f"CV is {e.pages} pages: edit the plan ({e.plan}) and remake."]
        cover = m["cover"](job_text=text, name=name, org=opp["letter_name"] or opp["org_name"] or "", position=opp["title"] or "",
                           why=why, why_source=why_source, laidlaw=laidlaw, conn=conn)
        reports = m["review"](conn=conn, name=name, cv=cv, cover=cover)
    except (tailor.TailorError, coverletter.CoverError, facts.FactBankError, reviewer.ReviewError,
            scout_fetch.FetchError) as e:
        return Result(name, None, None, "failed", [_one_sentence(str(e))])
    except Exception as e:                 # anything else (disk, LLM connection, database): never leave a row stuck
        return Result(name, None, None, "failed", [f"Something went wrong ({type(e).__name__}); try again."])
    problems = extra + open_problems(reports)
    return Result(name, cv, cover, "needs_you" if problems else "pass", problems)


def open_problems(reports: list) -> list[str]:
    """What the reviews still block, as sentences for the page. Empty = passed."""
    if not reports:
        return ["Not reviewed."]
    bad = [r for r in reports if r.verdict not in ("pass", "pass_with_ok")]
    problems = [i.message + (f" ({i.where})" if i.where else "") for r in bad for i in r.blocking]
    return problems or (["The review needs you to look at it."] if bad else [])


def _one_sentence(msg: str) -> str:
    """First line of an error, as a plain sentence (no traceback)."""
    s = (msg.strip().splitlines() or ["Something went wrong."])[0].strip() or "Something went wrong."
    return s if s[-1] in ".!?" else s + "."
