"""Reviewer fix loop (stage 6): review -> the drafter that made the file fixes what it can -> review again,
at most `reviewer.max_rounds` rounds (default 3). Fixes only leave facts out or remake the file from
approved facts; they never write new claims and never touch a file you edited (or your typed words).
your OK ("this flagged item is true") lives here too. Nothing here sends anything.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from .. import facts as factbank
from ..config import ROOT, settings
from . import coverletter, outreach, tailor
from .reviewer import OK_CODES, Item, Report, ReviewError, file_hash, read_file, review, save_report


def _bad_fact_ids(path: Path, rec: dict, report: Report, facts_path: Path | None,
                  base_path: Path | None) -> list[str]:
    """Fact ids to leave out next time: the fact behind each fixable item, or a cited fact that contains
    the item's word. For both forms of an either/or group: keep the one that suits the posting."""
    cited = rec.get("facts") or []
    texts = {f.id: f.text for f in factbank.load(facts_path).facts}
    posting = ""
    if rec.get("posting"):
        pp = Path(rec["posting"])
        pp = pp if pp.is_absolute() else ROOT / pp
        posting = pp.read_text(encoding="utf-8") if pp.exists() else ""
    bad: list[str] = []
    for it in report.blocking:
        if not it.fixable:
            continue
        if it.code == "either_or_both":
            b = Path(base_path or ROOT / settings["tailor"].get("base", "data/cv_base.yaml"))
            for grp in tailor.load_plan(b).either_or:
                drop = grp.otherwise if tailor.keyword_hit(posting, grp.when_job_matches) else grp.use
                bad += [x for x in cited if tailor._matches(x, drop)]
        elif it.fact_id:
            bad.append(it.fact_id)
        elif it.token:
            bad += [x for x in cited if it.token in texts.get(x, "")]
    return list(dict.fromkeys(bad))


def fix(conn, path: Path, report: Report, **src) -> bool:
    """Remake the file without what the report blames. True if the file was remade."""
    path = Path(path)
    _, rec = read_file(path)
    if rec is None:
        return False
    from .reviewer import record_base
    facts_path, base_path = src.get("facts_path"), record_base(rec, src.get("base_path"))
    bad = _bad_fact_ids(path, rec, report, facts_path, base_path)
    needs_pages = any(i.fixable and i.code == "pages" for i in report.blocking)
    if not bad and not needs_pages:
        return False
    kind = report.kind
    if kind == "draft":
        inp = dict(rec.get("inputs") or {})
        exclude = list(dict.fromkeys((inp.pop("exclude_facts", None) or []) + bad))
        if set(inp.get("fact_ids") or []) & set(bad):
            inp.pop("fact_ids")                       # your --fact choice included a blamed fact: let it pick
        day = date.fromisoformat(rec["made_on"]) if rec.get("made_on") else None
        r = outreach.draft(conn, rec.get("person_id"), rec.get("org_id") if not rec.get("person_id") else None,
                           **inp, exclude_facts=exclude, out_path=path, out_dir=path.parent, today=day,
                           facts_path=facts_path, profile_path=src.get("profile_path"),
                           templates=src.get("templates"), log_event=False)
        return not r.blocked                          # blocked (e.g. pacing): nothing was remade
    posting = rec.get("posting")
    if kind == "cover":
        if not posting:
            return False
        pp = Path(posting) if Path(posting).is_absolute() else ROOT / posting
        inp = dict(rec.get("inputs") or {})
        exclude = list(dict.fromkeys((inp.pop("exclude_facts", None) or []) + bad))
        coverletter.make(pp.read_text(encoding="utf-8"), path, **inp, exclude_facts=exclude, posting_path=posting,
                         conn=conn, facts_path=facts_path, base_path=base_path, glue_path=src.get("glue_path"),
                         check_pages=src.get("check_pages", True))
        return True
    # CV: edit the saved plan (leave out the blamed facts), fit to one page again.
    plan_path = path.with_suffix(".plan.yaml")
    if not plan_path.exists():
        return False
    plan = tailor.load_plan(plan_path)
    for sec in plan.sections:
        sec.entries = [e for e in sec.entries if not (e.role and e.role in bad) and not (e.line and e.line in bad)]
        for e in sec.entries:
            e.bullets = [b for b in e.bullets if b not in bad]
            e.details = [d for d in e.details if d not in bad]
    kw = {"counter": src["counter"]} if src.get("counter") else {}
    r = tailor.fit(plan, path, facts_path, posting=posting, base_path=rec.get("base_path"),
                   layout=rec.get("layout"), **kw)
    tailor.save_plan(r.pop("final_plan"), plan_path)
    return True


def run_loop(conn, path: Path, *, check_pages: bool = True, suggest: bool = True, **src) -> Report:
    """Review, fix, review again, until it passes or max rounds. Saves every round; returns the last."""
    path = Path(path).resolve()
    max_rounds = int(settings.get("reviewer", {}).get("max_rounds", 3))
    rev_src = {k: v for k, v in src.items() if k != "counter"}
    rnd = 1
    while True:
        rep = review(conn, path, check_pages=check_pages, suggest=suggest, **rev_src)
        rep.round = rnd
        if rep.verdict == "fail" and rnd >= max_rounds:
            rep.verdict = "needs_you"                 # tried enough: you decide with the last report
        rid = save_report(conn, rep)
        if rep.verdict != "fail":
            return rep
        if not fix(conn, path, rep, check_pages=check_pages, **src):
            rep.verdict = "needs_you"                 # nothing the drafter can change
            conn.execute("UPDATE reviews SET verdict = ?, report_json = ? WHERE id = ?",
                         (rep.verdict, rep.to_json(), rid))
            conn.commit()
            return rep
        rnd += 1


def accept(conn, review_id: int, token: str, note: str, *, check_pages: bool = True, **src) -> Report:
    """You OK one flagged item ("this is true"), with where it's from. Only for items in your own
    words or your edits; a claim the app made with no source is a bug, not something to OK."""
    row = conn.execute("SELECT path, report_json FROM reviews WHERE id = ?", (review_id,)).fetchone()
    if not row:
        raise ReviewError(f"no review with id {review_id}")
    path = Path(row["path"])
    if not path.exists():
        raise ReviewError(f"file not found: {path} (moved or deleted since the review)")
    items = [Item(**i) for i in json.loads(row["report_json"]).get("blocking", [])]
    match = [i for i in items if i.token == token]
    if not match:
        raise ReviewError(f'"{token}" is not a flagged item in review {review_id}')
    match = [i for i in match if i.code in OK_CODES]
    if not match:
        raise ReviewError(f'"{token}" breaks a rule (never-say word, banned phrase, placeholder ...): '
                          "only names, numbers and dates can be OK'd as true; fix the text instead")
    if any(i.fixable for i in match):
        raise ReviewError(f'"{token}" was written by the app, not by you: run `review loop` so it gets fixed')
    conn.execute("INSERT INTO review_oks (path, file_hash, item, note) VALUES (?, ?, ?, ?)",
                 (str(path), file_hash(path), token, note))
    conn.commit()
    rep = review(conn, path, check_pages=check_pages, **src)
    prev = conn.execute("SELECT max(round) FROM reviews WHERE path = ?", (str(path),)).fetchone()[0] or 0
    rep.round = prev + 1
    save_report(conn, rep)
    return rep


def safe_loop(conn, path: Path, **kw) -> Report:
    """run_loop that never raises: any error becomes a saved needs_you report (the draft itself is fine;
    you see it was not reviewed and why)."""
    try:
        return run_loop(conn, path, **kw)
    except Exception as e:                            # noqa: BLE001 - the daily list must not break
        path = Path(path).resolve()
        rep = Report(path=str(path), kind="", verdict="needs_you",
                     blocking=[Item("review_error", f"review could not run: {e.__class__.__name__}: {e}")],
                     file_hash=file_hash(path) if path.exists() else "")
        if path.exists():
            save_report(conn, rep)
        return rep
