"""Command line for stage 1. Run: python -m jobsearch <command> --help"""
import argparse
import sys
from datetime import date

from . import db, facts, tracker
from .io.xlsx_export import export_xlsx
from .io.xlsx_import import import_xlsx


def main(argv=None) -> int:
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
    p = sub.add_parser("serve", help="run the local web UI"); p.add_argument("--port", type=int, default=8000)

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
    p.add_argument("--job", required=True, help="text file with the job posting")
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
    p.add_argument("--salutation", help="what follows 'Dear', e.g. 'Professor Lopez' (saved for this person)")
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
    p.add_argument("--salutation", help="what follows 'Dear' if not --to")
    p.add_argument("--role", action="append", help="role fact id for paragraph 2, then 3 (default: best match)")
    p.add_argument("--relate", action="append", help="your sentence tying paragraph 2 (then 3) to the job")

    a = ap.parse_args(argv)
    if a.cmd == "facts":                     # no database needed
        return _facts(a)
    if a.cmd == "tailor":
        return _tailor(a)
    conn = db.connect(a.db)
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
        tracker.record_event(conn, a.event, person_id=a.person_id, at=a.date)
        print(f"Recorded '{a.event}' for person {a.person_id}.")
    elif a.cmd == "can-contact":
        r = tracker.can_contact(conn, a.org_id, a.person)
        print("OK to draft" if r.ok else "NOT OK")
        for x in r.reasons: print("  blocked:", x)
        for x in r.warnings: print("  check:", x)
    elif a.cmd == "outreach":
        return _outreach(conn, a)
    elif a.cmd == "cover":
        return _cover(conn, a)
    elif a.cmd == "serve":
        import uvicorn
        from .web.app import create_app
        # Bound to localhost only: this app holds personal data and has no login.
        uvicorn.run(create_app(a.db), host="127.0.0.1", port=a.port)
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
    from pathlib import Path
    from .agents import pagecheck, tailor
    from .config import ROOT, settings
    cfg = settings.get("tailor", {})
    try:
        if a.tailor_cmd == "pages":
            n = pagecheck.page_count(Path(a.docx))
            print(f"{n} page(s)" if n is not None else "soffice not found: install LibreOffice to check pages")
            return 0
        if a.tailor_cmd == "make":
            base = tailor.load_plan(ROOT / cfg.get("base", "data/cv_base.yaml"))
            plan = tailor.select(base, Path(a.job).read_text(encoding="utf-8"))
            out = ROOT / cfg.get("out_dir", "data/cvs") / f"{a.name}.docx"
        else:
            plan = tailor.load_plan(Path(a.plan))
            out = Path(a.out) if a.out else Path(a.plan).with_suffix(".docx")
        r = tailor.fit(plan, out)
        if a.tailor_cmd == "make":
            # Save the plan as it was rendered, so you can edit it and run `tailor render`.
            tailor.save_plan(r.pop("final_plan"), out.with_suffix(".plan.yaml"))
            print("Plan:", out.with_suffix(".plan.yaml"))
        else:
            r.pop("final_plan")
        print("CV:  ", out)
        print("Facts cited:", len(r["facts"]), "->", out.with_suffix(".facts.json"))
        for d in r["dropped"]:
            print("  dropped to fit:", d)
        if r["pages"] is None:
            print("PAGES NOT CHECKED: soffice not found. Install LibreOffice, then: python -m jobsearch tailor pages", out)
        elif r["pages"] > 1:
            print(f"STILL {r['pages']} PAGES: nothing left to drop. Edit the plan (remove entries) and run tailor render.")
            return 1
        else:
            print("1 page.")
    except (tailor.TailorError, facts.FactBankError) as e:
        print("ERROR:", e)
        return 1
    return 0


def _cover(conn, a) -> int:
    from pathlib import Path
    from .agents import coverletter, tailor
    from .config import ROOT, settings
    out = ROOT / settings["cover"].get("out_dir", "data/covers") / f"{a.name}.docx"
    try:
        r = coverletter.make(Path(a.job).read_text(encoding="utf-8"), out, org=a.org, position=a.position,
                             why=a.why, to=a.to, salutation=a.salutation, roles=a.role, relate=a.relate,
                             conn=conn)
    except (coverletter.CoverError, tailor.TailorError, facts.FactBankError) as e:
        print("ERROR:", e)
        return 1
    print("Cover letter:", r.path, f"({r.pages} page)" if r.pages == 1 else f"(pages: {r.pages})")
    print("Facts cited:", ", ".join(r.facts))
    for x in r.warnings: print("  check:", x)
    for x in r.problems: print("  fix:", x)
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
    print("Nothing was sent. After you send it yourself: python -m jobsearch mark", a.person_id or "<person>", "sent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
