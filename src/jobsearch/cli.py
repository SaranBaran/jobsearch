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

    a = ap.parse_args(argv)
    if a.cmd == "facts":                     # no database needed
        return _facts(a)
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


if __name__ == "__main__":
    sys.exit(main())
