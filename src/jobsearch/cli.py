"""Command line for stage 1. Run: python -m jobsearch <command> --help"""
import argparse
import sys
from datetime import date

from . import db, facts, tracker
from .io.xlsx_export import export_xlsx
from .io.xlsx_import import import_xlsx


_OPENED = []


def _open(path):
    _OPENED.append(db.connect(path))
    return _OPENED[-1]


def main(argv=None) -> int:
    try:
        return _main(argv)
    finally:                       # Windows cannot move or delete a database file that is still open
        _CONN.clear()
        while _OPENED:
            _OPENED.pop().close()


def _main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="jobsearch", description=__doc__)
    ap.add_argument("--db", help="override database path")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="create/upgrade the database")
    p = sub.add_parser("import-xlsx", help="import networking_tracker.xlsx"); p.add_argument("path")
    p = sub.add_parser("export-xlsx", help="export tracker to xlsx"); p.add_argument("path")
    sub.add_parser("list", help="list people with status and follow-up date")
    sub.add_parser("digest", help="follow-ups due, deadlines in 14 days, contacts not yet messaged")
    p = sub.add_parser("mark", help="mark an event: sent, replied, 'call booked', applied, rejected, offer")
    p.add_argument("person_id", type=int); p.add_argument("event"); p.add_argument("--date")
    p = sub.add_parser("can-contact", help="pacing check before drafting to someone at an org")
    p.add_argument("org_id", type=int); p.add_argument("--person", type=int)
    sub.add_parser("mail", help="look in Gmail (read-only) for interviews, rejections and replies to suggest")
    p = sub.add_parser("serve", help="run the local web UI"); p.add_argument("--port", type=int, default=8000)
    p.add_argument("--morning", metavar="HH:MM", help="every day at this time: Start today, then open the filled-in forms")

    # Fact bank (stage 2). New facts always start pending; only approved ones reach agents.
    fp = sub.add_parser("facts", help="fact bank: list, add, approve, check")
    fsub = fp.add_subparsers(dest="facts_cmd", required=True)
    p = fsub.add_parser("list", help="list facts")
    p.add_argument("--status", choices=["pending", "approved"]); p.add_argument("--use", choices=["cv", "outreach"])
    p = fsub.add_parser("add", help="add a pending fact (text written by you)")
    p.add_argument("id"); p.add_argument("--text", required=True); p.add_argument("--source", required=True)
    p.add_argument("--use", action="append", choices=["cv", "outreach"], help="repeat for both; default both")
    p = fsub.add_parser("approve", help="mark a fact usable by agents"); p.add_argument("id")
    fsub.add_parser("check", help="validate facts.yaml and show what is still to do")

    # Tailor (stage 3): one-page CV per job, approved facts only.
    tp = sub.add_parser("tailor", help="make a one-page CV for a job from approved facts")
    tsub = tp.add_subparsers(dest="tailor_cmd", required=True)
    p = tsub.add_parser("make", help="pick bullets for a job, render, fit to one page")
    p.add_argument("name", help="short name for the files, e.g. eth-cv-lab")
    p.add_argument("--job", help="text file with the job posting (or use --opp)")
    p.add_argument("--opp", type=int, help="a saved posting's id (scout show): its text, kind and track")
    p.add_argument("--layout", choices=["cs", "default"], help="force a CV layout (default: chosen from the job)")
    p.add_argument("--drafts", action="store_true",
                   help="may use drafted (pending) facts; they are listed in <name>.changes.md for you to approve")
    p.add_argument("--force", action="store_true", help="make a CV even for a PhD/faculty-level posting")
    p = tsub.add_parser("render", help="render an edited plan file (fits to one page)")
    p.add_argument("plan"); p.add_argument("--out", help="default: next to the plan, .docx")
    p = tsub.add_parser("pages", help="count pages of a .docx with LibreOffice"); p.add_argument("docx")

    # Outreach (stage 4): drafts only. Nothing is ever sent.
    op = sub.add_parser("outreach", help="draft a message to someone in the tracker (never sent)")
    osub = op.add_subparsers(dest="outreach_cmd", required=True)
    p = osub.add_parser("draft", help="write a draft to data/drafts/")
    p.add_argument("person_id", type=int, nargs="?", help="from `list`; or use --org")
    p.add_argument("--org", type=int, help="org id: inquiry addressed to '<Org> Team'")
    p.add_argument("--kind", choices=["inquiry", "informational", "followup", "thank-you"],
                   help="default: by tracker status and person")
    p.add_argument("--channel", choices=["email", "linkedin"], help="default: linkedin if no email is known")
    p.add_argument("--why", help="why them, one sentence from your own notes")
    p.add_argument("--point", help="thank-you: one specific point from the call")
    p.add_argument("--when", help="thank-you: e.g. 'today' or 'on Tuesday'")
    p.add_argument("--suggestions", help="thank-you: e.g. 'and reach out to Dr. Chen'")
    p.add_argument("--fact", action="append", help="credibility fact id to use (repeat); default: best match")
    p.add_argument("--salutation", help="what follows 'Hello', e.g. 'Professor Lopez' (saved for this person)")
    p.add_argument("--tone", choices=["formal", "warm"], help="saved for this person")

    # Cover letters (stage 4): Brown format, one page, approved CV facts only.
    cp = sub.add_parser("cover", help="make a one-page cover letter for a job")
    csub = cp.add_subparsers(dest="cover_cmd", required=True)
    p = csub.add_parser("make", help="write data/covers/<name>.docx")
    p.add_argument("name", help="short name for the file, e.g. eth-cv-lab")
    p.add_argument("--job", required=True, help="text file with the job posting")
    p.add_argument("--org", required=True, help="organization name as it should appear")
    p.add_argument("--position", required=True, help="e.g. 'Summer Research Intern position'")
    p.add_argument("--why", help="why this job and org: your own specific sentence(s)")
    p.add_argument("--to", help="recipient, e.g. 'Dr. Ada Lopez' (default: Hiring Committee)")
    p.add_argument("--salutation", help="what follows 'Hello' if not --to")
    p.add_argument("--role", action="append", help="role fact id for paragraph 2, then 3 (default: best match)")
    p.add_argument("--relate", action="append", help="your sentence tying paragraph 2 (then 3) to the job")
    p.add_argument("--opp", type=int, help="the saved job's id: its Laidlaw tick (summer jobs) adds the funding line")

    # Scout (stage 5): finds and ranks postings. Never applies or submits anything.
    sp = sub.add_parser("scout", help="find, screen and rank job postings (summer / long-term lists)")
    ssub = sp.add_subparsers(dest="scout_cmd", required=True)
    p = ssub.add_parser("add", help="add a posting from a link or a text file")
    p.add_argument("url", nargs="?", help="posting link (Greenhouse/Lever/Ashby/Workday or any page)")
    p.add_argument("--text", help="text file with the posting (instead of fetching)")
    p.add_argument("--url", dest="url_opt", help="the posting's link, stored with --text")
    p.add_argument("--org"); p.add_argument("--title"); p.add_argument("--location")
    p.add_argument("--list", choices=["summer", "long", "both"], help="default: decided from the text")
    p = ssub.add_parser("lists", help="import from the public GitHub job lists")
    p.add_argument("--days", type=int, default=30, help="only rows posted in the last N days (0 = all)")
    p.add_argument("--dry-run", action="store_true", help="show counts and a sample, save nothing")
    p = ssub.add_parser("alerts", help="read job-alert emails in Gmail (read-only) and add their jobs")
    p.add_argument("--dry-run", action="store_true", help="show counts and a sample, save nothing")
    p.add_argument("--days", type=int, default=14, help="first run (or after a mailbox reset): look back N days")
    p = ssub.add_parser("refresh", help="every source: public lists, feeds, job boards, Gmail alerts, then watched pages")
    p.add_argument("--days", type=int, default=0, help="only rows posted in the last N days")
    p = ssub.add_parser("fetch-text", help="fetch posting text for saved rows without it, best first")
    p.add_argument("--limit", type=int, help=f"how many pages to fetch (default {scout_sources_limit()})")
    p = ssub.add_parser("reclassify", help="re-decide summer/long for ReliefWeb and 80,000 Hours rows")
    p.add_argument("--dry-run", action="store_true", help="show the changes, save nothing")
    p = ssub.add_parser("follow", help="flag companies: find their job boards, save the jobs that fit")
    p.add_argument("companies", nargs="+", metavar="COMPANY", help="a name, website or job page link")
    p = ssub.add_parser("watch", help="check watched program pages for changes")
    p.add_argument("--add", metavar="URL", help="add a page to data/watch.yaml"); p.add_argument("--name")
    p = ssub.add_parser("h1b-update", help="load USCIS H-1B Employer Data Hub counts")
    p.add_argument("--file", action="append", help="CSV downloaded from the USCIS Employer Data Hub (repeat)")
    p = ssub.add_parser("set", help="choose a posting's list by hand")
    p.add_argument("id", type=int); p.add_argument("--list", required=True, choices=["summer", "long", "both"])
    p = ssub.add_parser("rank", help="ranked lists")
    p.add_argument("--list", choices=["summer", "long"], help="default: both lists")
    p.add_argument("--llm", action="store_true", help="re-score the top N and 'check' rows with the local LLM")
    p.add_argument("--top-n", type=int, help="LLM: how many top rows (default from settings)")
    p.add_argument("--all", action="store_true", help="include 'skip' rows")
    p.add_argument("--limit", type=int)
    p = ssub.add_parser("show", help="everything about one posting"); p.add_argument("id", type=int)

    # People finder (stage 5b): a pool of people to contact and a daily list. Never sends anything.
    pp = sub.add_parser("people", help="find and rank people to contact; daily list of 5 + 1 recruiter")
    psub = pp.add_subparsers(dest="people_cmd", required=True)
    p = psub.add_parser("discover", help="add people from OpenAlex, team pages and your contacts")
    p.add_argument("--source", action="append", choices=["seed", "openalex", "teams", "contacts"],
                   help="repeatable; default all (seed = data/seed_chat.txt, stored as unconfirmed leads)")
    p.add_argument("--limit", type=int, help="OpenAlex: affiliation lookups for the top N authors (default 40)")
    psub.add_parser("countries", help="look up missing org countries on OpenAlex (so the location filter applies)")
    psub.add_parser("leads", help="found people not confirmed on a real page yet")
    p = psub.add_parser("confirm", help="you checked a lead: mark it ready")
    p.add_argument("id", type=int); p.add_argument("--url", required=True, help="page that shows them at the org")
    p = psub.add_parser("dismiss", help="never pick this person"); p.add_argument("id", type=int)
    p = psub.add_parser("tag", help="a warm link you know yourself (signal names from data/people.yaml)")
    p.add_argument("id", type=int); p.add_argument("signal"); p.add_argument("--note")
    p = psub.add_parser("add-recruiter", help="a recruiter you found with the search links")
    p.add_argument("name"); p.add_argument("--org", required=True); p.add_argument("--url", required=True)
    p = psub.add_parser("show", help="everything about one person: evidence and score")
    p.add_argument("id", type=int)
    p = psub.add_parser("top", help="the pool, best first"); p.add_argument("--limit", type=int, default=20)
    psub.add_parser("today", help="today's 5 people + 1 recruiter, drafted (made once per day)")
    p = psub.add_parser("skip", help="skip a pick (not now: 30 days); a replacement is drafted")
    p.add_argument("pick_id", type=int); p.add_argument("--never", action="store_true", help="never pick this person")
    p = psub.add_parser("sent", help="you sent this pick yourself: log it"); p.add_argument("pick_id", type=int)

    # Reviewer (stage 6): checks finished files; a file is ready to send only after it passes.
    rp = sub.add_parser("review", help="check a CV, cover letter or draft: every claim traced to a source")
    rsub = rp.add_subparsers(dest="review_cmd", required=True)
    p = rsub.add_parser("file", help="review one file once"); p.add_argument("path")
    p = rsub.add_parser("loop", help="review, let the app fix what it made, review again (max 3 rounds)")
    p.add_argument("path")
    p = rsub.add_parser("packet", help="CV + cover letter for one job together"); p.add_argument("name")
    p = rsub.add_parser("accept", help="a flagged item is true: OK it, with where it's from")
    p.add_argument("review_id", type=int); p.add_argument("item"); p.add_argument("--note", required=True)
    rsub.add_parser("status", help="every CV, letter and draft with its current verdict")

    a = ap.parse_args(argv)
    if a.cmd == "facts":                     # no database needed
        return _facts(a)
    if a.cmd == "tailor":
        return _tailor(a)
    conn = _open(a.db)
    applied = db.migrate(conn)

    if a.cmd == "init":
        print("Applied:", ", ".join(applied) or "nothing new (already up to date)")
    elif a.cmd == "import-xlsx":
        r = import_xlsx(conn, a.path)
        print(f"Imported {r['orgs']} orgs, {r['people']} people, {r['events']} sent events, {r['followups']} follow-ups.")
        print("Tabs in file:", ", ".join(r["tabs_found"]))
        if r["missing_sheets"]:
            print("No tab matched for:", "; ".join(r["missing_sheets"]))
            print("  (set tab names in config/settings.toml under [xlsx])")
        for sheet, cols in r["unmapped_columns"].items():
            if cols:
                print(f"Kept as extra columns in '{sheet}': {', '.join(cols)}")
        for w in r["warnings"][:25]:
            print("WARNING:", w)
        if len(r["warnings"]) > 25:
            print(f"... and {len(r['warnings']) - 25} more warnings")
    elif a.cmd == "export-xlsx":
        print("Wrote", a.path, export_xlsx(conn, a.path))
    elif a.cmd == "list":
        for p in tracker.list_people(conn):
            print(f"{p['id']:>4}  {p['status']:<12} {p['name'][:28]:<28} {(p['org'] or '-')[:28]:<28} "
                  f"last={p['last_contacted'] or '-':<10} follow-up={p['follow_up'] or '-'}")
    elif a.cmd == "digest":
        print("FOLLOW-UPS DUE")
        for f in tracker.followups_due(conn):
            print(f"  {f['due_at']}  {f['person']} ({f['org']})")
        print("DEADLINES (next 14 days)")
        for d in tracker.deadlines_soon(conn):
            print(f"  {d['deadline']}  {d['title']} ({d['org']})")
        print("NOT MESSAGED YET")
        for c in tracker.unmessaged_contacts(conn, 10):
            print(f"  {'warm ' if c['warm'] else '     '}{c['name']} ({c['org']})")
    elif a.cmd == "mark":
        # You contacted a found person yourself: they become an ordinary tracker contact (leave the pool).
        row = conn.execute("SELECT pool FROM people WHERE id = ?", (a.person_id,)).fetchone()
        if row and row["pool"] is not None:
            tracker.claim_person(conn, a.person_id)
        tracker.record_event(conn, a.event, person_id=a.person_id, at=a.date)
        print(f"Recorded '{a.event}' for person {a.person_id}.")
    elif a.cmd == "can-contact":
        r = tracker.can_contact(conn, a.org_id, a.person)
        print("OK to draft" if r.ok else "NOT OK")
        for x in r.reasons: print("  blocked:", x)
        for x in r.warnings: print("  check:", x)
    elif a.cmd == "mail":
        from .agents import spotter
        before = len(spotter.open_hits(conn))
        err = spotter.run(conn, date.today())
        n = len(spotter.open_hits(conn))
        print(err or f"{n - before} new suggestion(s), {n} waiting on the Status page.")
        return 1 if err else 0
    elif a.cmd == "outreach":
        return _outreach(conn, a)
    elif a.cmd == "review":
        return _review(conn, a)
    elif a.cmd == "cover":
        return _cover(conn, a)
    elif a.cmd == "scout":
        return _scout(conn, a)
    elif a.cmd == "people":
        return _people(conn, a)
    elif a.cmd == "serve":
        import uvicorn
        from .agents import boards, network_label, spotter, word_pdf
        from . import datasync
        from .web.app import create_app
        if datasync.update_code():
            print("New code from your other computer: starting again with it.")
            return 3                            # not 0, so the autostart (LaunchAgent, windows_app.ps1) starts it again
        sync = datasync.Sync()
        # Bound to localhost only: this app holds personal data and has no login.
        uvicorn.run(create_app(a.db, prewrite=True, mail_scan=spotter.run, labeler=network_label.run,
                               board_check=boards.daily, morning_at=a.morning,
                               to_pdf=word_pdf.make, sync=sync if sync.ready() and not a.db else None),
                    host="127.0.0.1", port=a.port)
    return 0


def _facts(a) -> int:
    try:
        if a.facts_cmd == "list":
            for f in facts.load().facts:
                if (a.status and f.status != a.status) or (a.use and a.use not in f.allowed_uses):
                    continue
                print(f"{f.status:<9} {f.id:<28} [{', '.join(f.allowed_uses)}]  {f.source}")
                print(f"          {f.text}")
        elif a.facts_cmd == "add":
            f = facts.add(a.id, a.text, a.source, a.use or ["cv", "outreach"])
            print(f"Added {f.id} as pending. Approve with: python -m jobsearch facts approve {f.id}")
        elif a.facts_cmd == "approve":
            print(f"Approved {facts.approve(a.id).id}. Agents may now use it.")
        elif a.facts_cmd == "check":
            notes = facts.check()
            bank = facts.load()
            n_ok = sum(1 for f in bank.facts if f.status == "approved")
            print(f"facts.yaml is valid: {len(bank.facts)} facts, {n_ok} approved.")
            for n in notes:
                print("  to do:", n)
    except facts.FactBankError as e:
        print("ERROR:", e)
        return 1
    return 0


def _tailor(a) -> int:
    import json
    from pathlib import Path
    from .agents import pagecheck, tailor
    from .config import ROOT, settings
    cfg = settings.get("tailor", {})
    try:
        if a.tailor_cmd == "pages":
            n = pagecheck.page_count(Path(a.docx))
            print(f"{n} page(s)" if n is not None else "soffice not found: install LibreOffice to check pages")
            return 0
        base_path = layout = None
        if a.tailor_cmd == "make":
            job_file, kind, track = _tailor_job(a)
            job_text = Path(job_file).read_text(encoding="utf-8")
            if tailor.is_phd_level(job_text) and not a.force:
                print("PhD/faculty-level posting: no CV made (use --force to make one).")
                return 1
            base_path, layout, note = tailor.choose_base(job_text, cfg, settings.get("scout", {}),
                                                         layout=a.layout, kind=kind, track=track)
            if note:
                print(note)
            print(f"Layout: {layout} ({Path(base_path).name})")
            base = tailor.load_plan(base_path)
            base.drafts = a.drafts
            plan = tailor.select(base, job_text)
            out = ROOT / cfg.get("out_dir", "data/cvs") / f"{a.name}.docx"
            posting = _save_posting(job_file, a.name)
        else:
            plan = tailor.load_plan(Path(a.plan))
            out = Path(a.out) if a.out else Path(a.plan).with_suffix(".docx")
            # Re-render keeps the posting and the layout file the CV was made from.
            old = out.with_suffix(".facts.json")
            prev = json.loads(old.read_text(encoding="utf-8")) if old.exists() else {}
            posting, base_path, layout = prev.get("posting"), prev.get("base_path"), prev.get("layout")
        r = tailor.fit(plan, out, posting=posting, base_path=base_path, layout=layout)
        if a.tailor_cmd == "make":
            # Save the plan as it was rendered, so you can edit it and run `tailor render`.
            tailor.save_plan(r.pop("final_plan"), out.with_suffix(".plan.yaml"))
            print("Plan:", out.with_suffix(".plan.yaml"))
        else:
            r.pop("final_plan")
        print("CV:  ", out)
        if r["pages"] == 1 and out.exists():
            # PDF from a copy whose heading lines LibreOffice draws the way Word does (pagecheck.pdf_ready)
            from .agents import pagecheck
            pdf = pagecheck.export_pdf(out, out.with_suffix(".pdf"))
            print("PDF: ", pdf if pdf else "not made (soffice not found)")
        print("Facts cited:", len(r["facts"]), "->", out.with_suffix(".facts.json"))
        for d in r["dropped"]:
            print("  dropped to fit:", d)
        if r.get("pending_facts"):
            print(f"{len(r['pending_facts'])} drafted line(s) to approve:", out.with_suffix(".changes.md"))
        if r.get("slack_ok") is False:
            print("Fits 1 page, but with under 4 lines to spare: it may spill over in Google Docs.")
        if r["pages"] is None:
            print("PAGES NOT CHECKED: soffice not found. Install LibreOffice, then: python -m jobsearch tailor pages", out)
        elif r["pages"] > 1:
            print(f"STILL {r['pages']} PAGES: nothing left to drop. Edit the plan (remove entries) and run tailor render.")
            return 1
        else:
            print("1 page.")
        if a.tailor_cmd == "make":
            conn = _open(a.db)
            db.migrate(conn)
            _auto_review(conn, out, a.name)
    except (tailor.TailorError, facts.FactBankError) as e:
        print("ERROR:", e)
        return 1
    return 0


def _tailor_job(a) -> tuple[str, str | None, str | None]:
    """(posting text file, kind, track) for `tailor make`: --job, or --opp's saved posting."""
    from .agents import tailor
    from .config import ROOT, settings
    if not a.opp:
        if not a.job:
            raise tailor.TailorError("give --job <posting file> or --opp <posting id>")
        return a.job, None, None
    conn = _open(a.db)
    db.migrate(conn)
    r = conn.execute("SELECT id, kind, track, posting_text FROM opportunities WHERE id = ?", (a.opp,)).fetchone()
    if r is None:
        raise tailor.TailorError(f"no saved posting with id {a.opp}")
    job_file = a.job
    if not job_file:
        f = ROOT / settings.get("scout", {}).get("postings_dir", "data/postings") / f"{a.opp}.txt"
        if not f.exists():
            if not (r["posting_text"] or "").strip():
                raise tailor.TailorError(f"posting {a.opp} has no text yet: run scout fetch-text, or give --job")
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(r["posting_text"], encoding="utf-8")
        job_file = str(f)
    return job_file, r["kind"], r["track"]


def _save_posting(job_file: str, name: str) -> str:
    """Copy the job posting next to the other postings (data/postings/<name>.txt) so the Reviewer and its
    fixer can read it later. Returns the path, relative to the project folder."""
    from pathlib import Path
    from .config import ROOT, settings
    import hashlib
    text = Path(job_file).read_text(encoding="utf-8")
    # Name includes a hash of the text, so a later job with the same short name never overwrites it.
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    rel = Path(settings["scout"].get("postings_dir", "data/postings")) / f"{name}-{digest}.txt"
    (ROOT / rel).parent.mkdir(parents=True, exist_ok=True)
    (ROOT / rel).write_text(text, encoding="utf-8")
    return str(rel)


def _cover(conn, a) -> int:
    from pathlib import Path
    from .agents import coverletter, tailor
    from .config import ROOT, settings
    out = ROOT / settings["cover"].get("out_dir", "data/covers") / f"{a.name}.docx"
    laidlaw = False                     # spec goal 5: ticked Laidlaw on a summer job adds the funding sentence
    if getattr(a, "opp", None):
        o = conn.execute("SELECT laidlaw, lists FROM opportunities WHERE id = ?", (a.opp,)).fetchone()
        if o is None:
            print(f"ERROR: no saved job with id {a.opp}")
            return 1
        laidlaw = bool(o["laidlaw"]) and "summer" in (o["lists"] or "").split(",")
    try:
        r = coverletter.make(Path(a.job).read_text(encoding="utf-8"), out, org=a.org, position=a.position,
                             why=a.why, to=a.to, salutation=a.salutation, roles=a.role, relate=a.relate,
                             conn=conn, posting_path=_save_posting(a.job, a.name), laidlaw=laidlaw)
    except (coverletter.CoverError, tailor.TailorError, facts.FactBankError) as e:
        print("ERROR:", e)
        return 1
    print("Cover letter:", r.path, f"({r.pages} page)" if r.pages == 1 else f"(pages: {r.pages})")
    print("Facts cited:", ", ".join(r.facts))
    for x in r.warnings: print("  check:", x)
    for x in r.problems: print("  fix:", x)
    _auto_review(conn, r.path, a.name)
    return 0


def _outreach(conn, a) -> int:
    from .agents import outreach
    try:
        r = outreach.draft(conn, a.person_id, a.org, kind=a.kind, channel=a.channel, why=a.why,
                           point=a.point, when=a.when, suggestions=a.suggestions, fact_ids=a.fact,
                           salutation=a.salutation, tone=a.tone)
    except (outreach.OutreachError, facts.FactBankError) as e:
        print("ERROR:", e)
        return 1
    if r.blocked:
        print("NOT DRAFTED (pacing):")
        for x in r.blocked: print("  blocked:", x)
        return 1
    print(f"Draft ({r.kind}, {r.channel}): {r.path}")
    print("Facts cited:", ", ".join(r.facts))
    for x in r.warnings: print("  check:", x)
    for x in r.problems: print("  fix:", x)
    for x in r.notes: print("  note:", x)
    _auto_review(conn, r.path)
    print("Nothing was sent. After you send it yourself: python -m jobsearch mark", a.person_id or "<person>", "sent")
    return 0



# ---------- Scout (stage 5) ----------

_LIST_TITLE = {"summer": "SUMMER 2027", "long": "LONG-TERM"}


def _scout_paths():
    from .config import ROOT, settings
    sc = settings.get("scout", {})
    return ROOT / sc.get("postings_dir", "data/postings"), ROOT / sc.get("watch", "data/watch.yaml")


def _print_ranked(rows, lst):
    print(_LIST_TITLE[lst])
    if not rows:
        print("  (nothing yet)")
        return
    print(f"{'id':>4}  {'score':<11} {'K':<1} {'track':<10} {'screen':<6} {'org':<22} {'title':<36} {'loc':<18} notes")
    short = {"ai_for_good": "ai4good", "cv_robotics_research": "cv_robot", "investigative": "investig", "other": "other"}
    for r in rows:
        score = f"{r.final:.1f}" + (f" (r {r.rule_score:.1f})" if r.llm_score is not None and r.llm_score != r.rule_score else "")
        notes = list(r.notes)
        if r.screen != "ok" and r.screen_why:
            notes.append(f'"{r.screen_why[:70]}"')
        if r.converts:
            notes.append("->FT")
        if r.dupe_of:
            notes.append(f"dupe? #{r.dupe_of}")
        if r.no_text:
            notes.append("no text")
        if r.h1b_note:
            notes.append(r.h1b_note[:60])
        if r.llm_track and r.llm_track != r.track:
            notes.append(f"llm track: {short.get(r.llm_track, r.llm_track)}")
        k = {"target": "T", "generic": "G"}.get(r.kind, "-")
        print(f"{r.id:>4}  {score:<11} {k:<1} {short.get(r.track, r.track):<10} {r.screen:<6} {(r.org or '-')[:22]:<22} "
              f"{r.title[:36]:<36} {(r.location or '-')[:18]:<18} {' / '.join(notes)}")


def _check_watch(conn, cfg, watch_path) -> int:
    """Check watched pages and print what changed (scout watch / scout refresh)."""
    from .agents import scout_fetch, scout_watch
    pages = scout_watch.load_watch(watch_path)
    if not pages:
        print(f"No pages watched yet. Add one: scout watch --add URL --name NAME  ({watch_path})")
        return 0
    kw = [w for ws in (cfg.get("tracks") or {}).values() for w in ws]
    kw += list((cfg.get("signals") or {}).get("research", [])) + list((cfg.get("signals") or {}).get("summer_words", []))
    for r in scout_watch.check_pages(conn, scout_fetch.Fetcher(), pages, kw):
        if r.error:
            print(f"{r.name}: error: {r.error}")
        elif r.first_run:
            print(f"{r.name}: baseline saved")
        elif not r.changed:
            print(f"{r.name}: no change")
        else:
            print(f"{r.name}: CHANGED  {r.url}")
            for ln in r.added_lines:
                print(f"   + {ln[:120]}")
            for u, t in r.new_links:
                print(f"   new link: {t}  {u}")
    return 0


def scout_sources_limit() -> int:
    from .agents.scout_sources import FETCH_LIMIT
    return FETCH_LIMIT


def _fetch_text(conn, scout_sources, scout_fetch, cfg, postings_dir, limit, profile=None) -> None:
    """Fetch posting text for saved rows that have none (scout fetch-text / the end of scout refresh)."""
    from .agents.scout_profile import load_profile
    rep = scout_sources.fetch_text_priority(conn, scout_fetch.Fetcher(), profile or load_profile(), cfg,
                                            postings_dir=postings_dir, limit=scout_sources.FETCH_LIMIT if limit is None else limit)
    print(f"Posting text: fetched {rep['fetched']}, failed {rep['failed']}, "
          f"LinkedIn skipped {rep['skipped_linkedin']}, blocked {rep['blocked']}")


def _alerts(conn, cfg, postings_dir, *, dry_run: bool, days: int, profile=None) -> int:
    """Gmail job alerts (scout alerts / scout refresh). Read-only; every problem is one line, never a traceback."""
    from .agents import mail_alerts, scout_fetch
    from .agents.scout_profile import load_profile
    profile = profile or load_profile()
    account = str(profile.get("gmail_address") or "").strip()
    if not account or account.endswith("@example.com"):     # empty, or the example profile's placeholder
        print("Gmail alerts: skipped; set gmail_address in data/scout.yaml (see README, Gmail job alerts).")
        return 1
    if not profile.get("alert_senders"):
        print("Gmail alerts: skipped; add alert_senders in data/scout.yaml (e.g. jobalerts-noreply@linkedin.com).")
        return 1
    try:
        rep = mail_alerts.run_alerts(conn, account, profile, cfg, imap_factory=mail_alerts.connect_gmail,
                                     fetcher=scout_fetch.Fetcher(), postings_dir=postings_dir,
                                     dry_run=dry_run, days=days)
    except mail_alerts.MailError as e:      # messages are written to hold no password
        print(f"Gmail alerts: {e}")
        return 1
    print(f"Gmail alerts: emails {rep['emails']}, jobs {rep['jobs']}, added {rep['added']}, "
          f"found on a job board {rep['ats_matched']}, unreadable emails {rep['unparsed']}")
    if dry_run:
        print("Dry run, nothing saved. Sample:")
        for p in rep["sample"]:
            print(f"  {p.org[:24]:<24} {p.title[:44]:<44} {p.location[:24]}")
    return 0


def _scout(conn, a) -> int:
    import json as _json
    import re
    from pathlib import Path
    from .config import settings
    from .agents import h1b, scout, scout_fetch, scout_sources, scout_watch
    from .agents.scout_profile import load_profile
    cfg = settings.get("scout", {})
    postings_dir, watch_path = _scout_paths()

    if a.scout_cmd == "add":
        url = a.url or a.url_opt
        try:
            if a.text:
                try:
                    text = Path(a.text).read_text(errors="replace")
                except OSError as e:
                    print(f"Could not read {a.text}: {e.strerror or e}")
                    return 1
                if re.search(r"<[a-zA-Z/][^>]*>", text):     # pasted HTML: keep the words only
                    text = scout_fetch.html_to_text(text)
                p = scout_fetch.Posting(org=a.org or "", title=a.title or "", location=a.location or "",
                                        text=text, url=url or "", source="paste")
            elif url:
                p = scout_fetch.fetch_posting(url, scout_fetch.Fetcher())
                p.org, p.title = a.org or p.org, a.title or p.title
                p.location = a.location or p.location
            else:
                print("Give a link or --text FILE.")
                return 1
        except scout_fetch.FetchError as e:
            print(f"Could not get the posting: {e}")
            return 1
        if not p.org or not p.title:
            print(f"Missing {'org' if not p.org else 'title'}: add --org/--title.")
            return 1
        r = scout.save_posting(conn, p, lists=a.list, postings_dir=postings_dir, cfg=cfg)
        row = conn.execute("SELECT lists FROM opportunities WHERE id = ?", (r.id,)).fetchone()
        if r.status == "duplicate":
            print(f"already have #{r.id}")
        elif r.status == "filled_text":
            print(f"already have #{r.id}; added its posting text")
        elif r.status == "possible_duplicate":
            print(f"possible duplicate of #{r.existing_id} -> added #{r.id} ({row['lists']})")
        else:
            print(f"added #{r.id} ({row['lists']})")
        return 0

    if a.scout_cmd in ("lists", "refresh"):
        dry = getattr(a, "dry_run", False)
        profile = load_profile()                       # once per run (it warns when the example profile is used)
        # refresh: fetch-text below does all the fetching, in priority order, so the lists pass fetches none.
        extra_kw = {"fetch_limit": 0} if a.scout_cmd == "refresh" else {}
        rep = scout_sources.import_lists(conn, scout_fetch.Fetcher(), cfg.get("list_sources", []), cfg,
                                         days=a.days or None, dry_run=dry, postings_dir=postings_dir,
                                         big_tech=profile["big_tech"], **extra_kw)
        for name, st in rep["per_source"].items():
            extra = f"  FAILED: {st['error']}" if "error" in st else ""
            print(f"{name:<30} rows {st['rows']:>5}  kept {st['kept']:>4}  added {st['added']:>4}  "
                  f"already had {st['dupes']:>4}{extra}")
        if dry:
            print("Dry run, nothing saved. Sample:")
            for p in rep["sample"]:
                print(f"  {p.org[:24]:<24} {p.title[:44]:<44} {p.location[:24]}")
        if a.scout_cmd == "lists":
            return 0
        if not dry:
            _alerts(conn, cfg, postings_dir, dry_run=False, days=14, profile=profile)   # a problem prints one line; refresh goes on
            from .agents import boards
            n = boards.refresh(conn, scout_fetch.Fetcher(), cfg=cfg, postings_dir=postings_dir)
            print(f"flagged companies: {n} new job(s)")
            _fetch_text(conn, scout_sources, scout_fetch, cfg, postings_dir, None, profile)
        print()
        return _check_watch(conn, cfg, watch_path)

    if a.scout_cmd == "alerts":
        return _alerts(conn, cfg, postings_dir, dry_run=a.dry_run, days=a.days)

    if a.scout_cmd == "fetch-text":
        _fetch_text(conn, scout_sources, scout_fetch, cfg, postings_dir, a.limit)
        return 0

    if a.scout_cmd == "reclassify":
        changes = scout.reclassify(conn, cfg, dry_run=a.dry_run)
        for i, old, new in changes:
            print(f"#{i}: {old} -> {new}")
        print(f"{len(changes)} row(s) {'would change' if a.dry_run else 'changed'}.")
        return 0

    if a.scout_cmd == "follow":
        from .agents import boards
        web = scout_fetch.Fetcher()
        for text in a.companies:
            try:
                r = boards.flag(conn, text, web, cfg=cfg, postings_dir=postings_dir)
            except ValueError as e:
                print(f"{text}: {e}")
                continue
            print(f"{r.name[:28]:<28} {r.site or 'no job board':<12} open {r.open:>4}  added {r.added:>3}  {r.places[:60]}")
        return 0

    if a.scout_cmd == "watch":
        if a.add:
            try:
                scout_watch.add_watch(watch_path, a.add, a.name)
            except ValueError as e:
                print(e)
                return 1
            print(f"Watching {a.add}")
            return 0
        return _check_watch(conn, cfg, watch_path)

    if a.scout_cmd == "h1b-update":
        rep = h1b.update(conn, scout_fetch.Fetcher(), cfg.get("h1b_urls") or [], a.file)
        for fy, n in rep["loaded"].items():
            print(f"Loaded FY{fy}: {n} employers")
        for src, msg in rep["failed"]:
            print(f"Failed {src}: {msg}")
        if not rep["loaded"] and not a.file:
            print("uscis.gov blocks automated downloads. Download the CSV from the USCIS H-1B Employer Data Hub "
                  "in your browser, then: scout h1b-update --file <path>")
        return 0

    if a.scout_cmd == "set":
        try:
            scout.set_lists(conn, a.id, a.list)
        except KeyError:
            print(f"No posting #{a.id}")
            return 1
        print(f"#{a.id} -> {scout.norm_lists(a.list)}")
        return 0

    profile = load_profile()
    if a.scout_cmd == "rank":
        lists = [a.list] if a.list else ["summer", "long"]
        for lst in lists:
            if a.llm:
                rep = scout.llm_pass(conn, lst, profile, cfg, top_n=a.top_n or int(cfg.get("llm_top_n", 20)))
                if rep["unavailable"]:
                    print(f"LLM not reachable at {settings.get('llm', {}).get('base_url')}; showing rule scores.")
                elif rep["failed"]:
                    print(f"LLM: {rep['failed']} postings got no valid answer; rule scores kept for them.")
            _print_ranked(scout.rank(conn, lst, profile, cfg, include_skipped=a.all, limit=a.limit), lst)
            print()
        return 0

    if a.scout_cmd == "show":
        r = conn.execute("SELECT o.*, g.name AS org FROM opportunities o LEFT JOIN organizations g ON g.id = o.org_id "
                         "WHERE o.id = ?", (a.id,)).fetchone()
        if r is None:
            print(f"No posting #{a.id}")
            return 1
        for lst in (r["lists"] or "summer").split(","):
            scout.rank(conn, lst, profile, cfg, include_skipped=True)
        r = conn.execute("SELECT o.*, g.name AS org FROM opportunities o LEFT JOIN organizations g ON g.id = o.org_id "
                         "WHERE o.id = ?", (a.id,)).fetchone()
        for k in ("id", "org", "title", "location", "url", "lists", "converts", "paid", "source", "ats",
                  "external_id", "deadline", "status", "screen", "screen_why", "rule_score", "fit_score", "dupe_of"):
            print(f"{k:<12} {r[k] if r[k] is not None else '-'}")
        print("score parts:")
        print(_json.dumps(_json.loads(r["score_parts"] or "{}"), indent=2, ensure_ascii=False))
        for l in conn.execute("SELECT * FROM llm_scores WHERE opportunity_id = ?", (a.id,)):
            print(f"LLM {l['list']}: {l['score']} ({l['track']}) {l['why']}  [{l['model']} {l['at']}]")
        print(f"text: {(r['posting_text'] or '(none)')[:300]}")
        return 0
    return 0


# ---------- People finder (stage 5b) ----------

def _tags(row) -> str:
    """Warm-link tags for your screen only (never written into a draft)."""
    import json
    parts = json.loads(row["pick_parts"] or "{}")
    tags = [parts.get("role_tier", "")] if parts.get("role_tier") not in (None, "", "other") else []
    tags += list((parts.get("warm_signals") or {}).keys())
    # Evidence not scored yet still shows (e.g. right after a tag or an import).
    tags += [e.get("signal") for e in json.loads(row["evidence_json"] or "[]")
             if e.get("signal") not in ("paper", "current_country")]
    return ", ".join(dict.fromkeys(t for t in tags if t))


def _people(conn, a) -> int:
    import json
    from .agents import people
    cfg = people.load_config()
    if a.people_cmd == "discover":
        from .agents.scout_fetch import Fetcher
        sources = set(a.source or ["seed", "openalex", "teams", "contacts"])
        r = people.discover(conn, Fetcher(), cfg, sources=sources, limit=a.limit)
        print(f"Added {r['added']}, updated {r['updated']}, leads confirmed {r['leads_confirmed']}.")
        for src, what, msg in r["failed"]:
            print(f"  failed ({src}): {what}: {msg}")
        return 0
    if a.people_cmd == "countries":
        from .agents.scout_fetch import Fetcher
        r = people.backfill_countries(conn, Fetcher(), cfg)
        print(f"Countries filled for {r['filled']} orgs.")
        if r["unknown"]:
            print("  no OpenAlex match (left as is): " + ", ".join(r["unknown"]))
        for name, msg in r["failed"]:
            print(f"  failed: {name}: {msg}")
        return 0
    if a.people_cmd == "leads":
        rows = conn.execute("""SELECT p.id, p.name, p.role, p.pasted_text, o.name AS org FROM people p
                               LEFT JOIN organizations o ON o.id = p.org_id WHERE p.pool = 'lead' ORDER BY p.id""").fetchall()
        if not rows:
            print("No unconfirmed leads.")
        for r in rows:
            print(f"{r['id']:>4}  {r['name']} ({r['org'] or '-'}) {r['role'] or ''}  {(r['pasted_text'] or '')[:80]}")
        if rows:
            print("Confirm one you checked: python -m jobsearch people confirm <id> --url <page>")
        return 0
    try:
        if a.people_cmd == "confirm":
            people.confirm(conn, a.id, a.url)
            print(f"Person {a.id} is ready.")
        elif a.people_cmd == "dismiss":
            people.dismiss(conn, a.id)
            print(f"Person {a.id} will never be picked.")
        elif a.people_cmd == "tag":
            people.tag(conn, a.id, a.signal, a.note, cfg)
            score = people.rescore(conn, a.id, cfg)
            print(f"Tagged {a.id} as {a.signal} (you said). Score now {score:.2f}.")
        elif a.people_cmd == "add-recruiter":
            pid = people.add_recruiter(conn, a.name, a.org, a.url, cfg)
            print(f"Recruiter {a.name} added as person {pid}.")
    except ValueError as e:
        print("ERROR:", e)
        return 1
    if a.people_cmd in ("today", "skip", "sent"):
        return _people_today(conn, a, cfg)
    if a.people_cmd == "show":
        p = conn.execute("""SELECT p.*, o.name AS org FROM people p LEFT JOIN organizations o ON o.id = p.org_id
                            WHERE p.id = ?""", (a.id,)).fetchone()
        if not p:
            print(f"ERROR: no person with id {a.id}")
            return 1
        print(f"{p['name']} ({p['org'] or '-'}) {p['role'] or ''}")
        print(f"  pool: {p['pool'] or 'contact'}  status: {p['status']}  recruiter: {'yes' if p['is_recruiter'] else 'no'}")
        print(f"  email: {p['email'] or '-'}  found via: {p['found_via'] or '-'} {p['found_url'] or ''}")
        print(f"  score: {p['pick_score'] if p['pick_score'] is not None else '-'}  [{_tags(p)}]")
        for e in json.loads(p["evidence_json"] or "[]"):
            src = "you said" if e.get("source") == "candidate" else (e.get("url") or e.get("source"))
            print(f"  - {e.get('signal')}: \"{e.get('quote')}\" ({src})")
        print(f"  LinkedIn search (open it yourself): {people.linkedin_search_url(p['name'], p['org'] or '')}")
    elif a.people_cmd == "top":
        rows = conn.execute("""SELECT p.*, o.name AS org FROM people p LEFT JOIN organizations o ON o.id = p.org_id
                               WHERE (p.pool = 'ready' OR (p.pool IS NULL AND p.status = 'new'))
                                 AND coalesce(p.pick_parts, '') NOT LIKE '%"excluded"%'
                               ORDER BY coalesce(p.pick_score, 0) DESC, p.id LIMIT ?""", (a.limit,)).fetchall()
        if not rows:
            print("Pool is empty. Run: python -m jobsearch people discover")
        for r in rows:
            score = f"{r['pick_score']:.2f}" if r["pick_score"] is not None else "  -  "
            print(f"{r['id']:>4}  {score}  {r['name']} ({r['org'] or '-'}) {r['role'] or ''}  [{_tags(r)}]")
    return 0


def _print_picks(conn, rows) -> None:
    import json
    for r in rows:
        p = conn.execute("""SELECT p.name, p.role, o.name AS org FROM people p LEFT JOIN organizations o
                            ON o.id = p.org_id WHERE p.id = ?""", (r["person_id"],)).fetchone() if r["person_id"] else None
        head = f"[{r['id']}] slot {r['slot']} {r['kind']:<14}"
        if p:
            print(f"{head} {p['name']} ({p['org'] or '-'}) {p['role'] or ''}  status: {r['status']}")
        else:
            print(f"{head} {r['reason'] or ''}")
        if p and r["reason"]:
            print(f"      why picked: {r['reason']}")
        if r["draft_path"]:
            from pathlib import Path
            from .agents import reviewer
            print(f"      draft: {r['draft_path']}")
            print(f"      review: {reviewer.current_status(conn, Path(r['draft_path'])) or 'not reviewed (edited?)'}")
        for u in json.loads(r["links_json"] or "[]"):
            print(f"      search (open it yourself): {u}")


def _people_today(conn, a, cfg) -> int:
    from .agents import outreach, people
    try:
        if a.people_cmd == "today":
            rows = people.make_today(conn, cfg)
            earlier = people.open_earlier(conn, date.today())
            if earlier:
                print("Still open from earlier days (mark them sent or skip them):")
                _print_picks(conn, earlier)
                print()
        elif a.people_cmd == "skip":
            row = people.skip(conn, a.pick_id, cfg, never=a.never)
            rows = [row]
            print("Skipped" + (" for good." if a.never else " (not now).") + " Replacement:")
        else:
            people.mark_sent(conn, a.pick_id)
            print(f"Logged pick {a.pick_id} as sent; follow-up reminder set.")
            return 0
    except (ValueError, outreach.OutreachError, facts.FactBankError) as e:
        print("ERROR:", e)
        return 1
    _print_picks(conn, rows)
    print("Nothing was sent. Send each yourself, then: python -m jobsearch people sent <pick id>")
    return 0


if __name__ == "__main__":
    sys.exit(main())


# ---------------------------------------------------------------- Reviewer (stage 6)


def _print_review(rep, review_id: int | None = None) -> None:
    from .config import settings
    mx = settings.get("reviewer", {}).get("max_rounds", 3)
    print(f"REVIEW  {rep.path}   round {rep.round} of {mx}   {rep.verdict.upper()}")
    if rep.packet:
        print(f"  (packet: {rep.packet})")
    if rep.blocking:
        print("Blocking:")
        for i, it in enumerate(rep.blocking, 1):
            print(f"  {i}. {it.message}" + (f" ({it.where})" if it.where else ""))
    if rep.accepted:
        print("OK'd by you:")
        for it in rep.accepted:
            print(f"  - {it.token}: {_ok_note(rep.path, it.token)}")
    if rep.suggestions:
        print("Suggestions (optional):")
        for x in rep.suggestions:
            print(f"  - {x}")
    if rep.verdict == "needs_you":
        conn = _CONN.get("conn")
        if review_id is None and conn is not None:
            row = conn.execute("SELECT max(id) FROM reviews WHERE path = ?", (str(rep.path),)).fetchone()
            review_id = row[0] if row else None
        print(f"  Fix it yourself, or if an item is true: python -m jobsearch review accept "
              f"{review_id if review_id is not None else '<review id>'} <item> --note <where it's from>")


_CONN = {}


def _ok_note(path, token) -> str:
    conn = _CONN.get("conn")
    if conn is None:
        return ""
    row = conn.execute("SELECT note FROM review_oks WHERE path = ? AND item = ? ORDER BY id DESC LIMIT 1",
                       (str(path), token)).fetchone()
    return row["note"] if row else ""


def _auto_review(conn, path, packet_name: str | None = None) -> None:
    """Review a file the app just made (and its CV/letter partner, if both exist)."""
    from pathlib import Path
    from .agents import reviewer, reviewer_fix
    from .config import ROOT, settings
    _CONN["conn"] = conn
    try:
        rep = reviewer_fix.safe_loop(conn, Path(path))
        print()
        _print_review(rep)
        if packet_name:
            cv = ROOT / settings["tailor"].get("out_dir", "data/cvs") / f"{packet_name}.docx"
            cover = ROOT / settings["cover"].get("out_dir", "data/covers") / f"{packet_name}.docx"
            if cv.exists() and cover.exists():
                for r in reviewer.review_packet(conn, packet_name):
                    _print_review(r)
    except reviewer.ReviewError as e:
        print("REVIEW ERROR:", e)


def _review(conn, a) -> int:
    from pathlib import Path
    from .agents import reviewer, reviewer_fix
    from .config import ROOT, settings
    _CONN["conn"] = conn
    try:
        if a.review_cmd == "file":
            rep = reviewer.review(conn, Path(a.path), suggest=True)
            prev = conn.execute("SELECT max(round) FROM reviews WHERE path = ?", (rep.path,)).fetchone()[0]
            rep.round = 1 if prev is None else prev + 1
            reviewer.save_report(conn, rep)
            _print_review(rep)
        elif a.review_cmd == "loop":
            _print_review(reviewer_fix.run_loop(conn, Path(a.path)))
        elif a.review_cmd == "packet":
            for rep in reviewer.review_packet(conn, a.name):
                _print_review(rep)
        elif a.review_cmd == "accept":
            _print_review(reviewer_fix.accept(conn, a.review_id, a.item, a.note))
        elif a.review_cmd == "status":
            dirs = [settings["tailor"].get("out_dir", "data/cvs"), settings["cover"].get("out_dir", "data/covers"),
                    settings["outreach"].get("out_dir", "data/drafts")]
            for d in dirs:
                d = ROOT / d
                for f in sorted(list(d.glob("*.docx")) + list(d.glob("*.txt"))) if d.exists() else []:
                    print(f"{reviewer.current_status(conn, f) or 'none':<11} {f}")
    except reviewer.ReviewError as e:
        print("ERROR:", e)
        return 1
    return 0
