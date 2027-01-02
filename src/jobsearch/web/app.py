"""Stage 1 web UI: tracker table + daily digest. Plain server-rendered HTML, no JS, no external assets.
The approval queue arrives in a later stage and will live on the same page structure."""
import hashlib
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode, urlparse

from fastapi import Body, FastAPI, Form, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import datasync, db, tracker
from ..agents import status as _status

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
TEMPLATES.env.globals["stage"] = _status.stage


_EMAIL = re.compile(r"^[\w.+-]+@[\w-]+(\.[\w-]+)+$")


def _go(path: str, anchor: str = "", msg: str = "", next_href: str = "", next_label: str = "",
        **extra) -> RedirectResponse:
    """303 to a page (+ #anchor). A message is only for errors or results that need her attention;
    next_href/next_label add one link after it (e.g. "Open Today"). With a message and an anchor, `at` names the
    anchor too, so the Today page shows the message inside the section the browser scrolls to."""
    at = anchor if msg and anchor else ""
    q = {k: v for k, v in {"msg": msg, "next": next_href, "nextlabel": next_label, **extra, "at": at}.items() if v}
    return RedirectResponse(path + ("?" + urlencode(q, doseq=True) if q else "") + (f"#{anchor}" if anchor else ""),
                            status_code=303)


def _safe_next(href: str) -> str:
    """Only a path on this site may be a message's next link (the value arrives in the URL)."""
    # "//host" and "/\\host" both leave the site in browsers.
    return href if href.startswith("/") and not href.startswith(("//", "/\\")) else ""


def _page(request, name: str, nav: str, msg: str, next: str, nextlabel: str, ctx: dict, at: str = ""):
    """Render a page inside base.html: nav highlight + the message box. `at` (Today only): the section or job row
    that shows the message; empty = the banner at the top of the page."""
    ctx = {**ctx, "nav": nav, "msg": msg, "next": _safe_next(next), "nextlabel": nextlabel, "at": at}
    return TEMPLATES.TemplateResponse(request, name, ctx)


def _split_draft(text: str) -> tuple[list[str], str]:
    """(warnings, message) of an outreach draft file. The app's notes (=== DRAFT, CHECK FIRST, NOTE, To, ...) sit
    above the first line made only of dashes; the message she copies is everything below it. CHECK FIRST /
    FIX BEFORE lines become warnings. A file without a dashes line is all message."""
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if len(ln.strip()) >= 3 and set(ln.strip()) == {"-"}:
            warn = [h for h in lines[:i] if h.startswith(("CHECK FIRST", "FIX BEFORE"))]
            return warn, "\n".join(lines[i + 1:]).strip("\n") + "\n"
    return [], text


def morning_due(now: datetime, at: str, last) -> bool:
    """Is it time for the morning run? Any time after `at` ("09:00"), so also when the Mac wakes later;
    once a day (last = day it last ran)."""
    start = datetime.combine(now.date(), datetime.strptime(at, "%H:%M").time())
    return last != now.date() and now >= start


def _notify(text: str) -> None:
    """A notification on the Mac or Windows (the text is an argument, never part of the script)."""
    import os
    import subprocess
    import sys
    if sys.platform == "win32":
        ps = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing; $n = New-Object System.Windows.Forms.NotifyIcon; "
              "$n.Icon = [System.Drawing.SystemIcons]::Information; $n.Visible = $true; "
              "$n.ShowBalloonTip(10000, 'Job search', $env:JOBSEARCH_NOTE, 'Info'); Start-Sleep 8; $n.Dispose()")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=False, capture_output=True, timeout=30,
                       env={**os.environ, "JOBSEARCH_NOTE": text}, creationflags=subprocess.CREATE_NO_WINDOW)
        return
    subprocess.run(["osascript", "-e", "on run a", "-e", 'display notification (item 1 of a) with title "Job search" sound name "Glass"',
                    "-e", "end run", text], check=False, capture_output=True, timeout=20)


def _open_tab(url: str) -> None:
    """Open a page in the owner's own Chrome, where the extension is (a web page may open only one tab per click)."""
    import os
    import subprocess
    import sys
    import webbrowser
    if sys.platform == "darwin":
        subprocess.run(["open", "-a", "Google Chrome", url], check=False, capture_output=True, timeout=20)
        return
    for base in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        exe = Path(os.environ.get(base) or "-") / "Google/Chrome/Application/chrome.exe"
        if exe.exists():
            subprocess.Popen([str(exe), url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
    webbrowser.open(url)


def create_app(db_path=None, *, draft_kw=None, people_cfg=None, today=None, send_kw=None,
               reply_check=None, accept_check=None, fetcher=None, allowed_hosts=(),
               people_search=None, people_lookup=None, company_about=None, more_jobs=None, discover=None, packet_runner=None, rundown_pick=None,
               reply_scan=None, chat_fn=None, prewrite=False, form_opener=None, mail_scan=None,
               labeler=None, board_check=None, postings_dir=None,
               morning_at=None, notify=None, to_pdf=None, sync=None, open_tab=None) -> FastAPI:
    """draft_kw / people_cfg / today: test overrides (default: real profile, data/people.yaml, the date).
    send_kw: kwargs for mailer.approve_and_send (smtp_factory, password_fn, sender, signature, signature_html, reply_to, bcc).
    reply_check: chain reply check (default: mailer.check_replies, read-only IMAP).
    people_search: Tavily people search, called as people_search(org, title) -> list[Hit] (default:
    people_search.find_people with the Keychain key; only on the Search button, rule 2 exception).
    people_lookup: the Look up page's people search, called as people_lookup(org) -> list[Hit] (default:
    people_search.look_up; only on her click, same rule).
    discover: Dive Deeper's one-org discovery (default: people._default_discover; tests pass a no-op).
    accept_check: LinkedIn acceptance check run by "Start today" (default: linkedin_flow.check_acceptances,
    read-only IMAP), called as accept_check(conn, today). fetcher: page fetcher for "Look for email" (default: the
    polite scout_fetch.Fetcher; tests pass a fake).
    packet_runner: starts the CV + letter job for a Today row, called as packet_runner(item_id) (default: a daemon
    thread with its own DB connection; tests pass one that runs inline).
    rundown_pick: "Start today"'s job pick, called as rundown_pick(conn, day) (default: rundown.pick with the scout
    profile and settings; tests pass a no-op). reply_scan: the Gmail replies check for step 1, called as
    reply_scan({address: since}) -> set of addresses (default: one read-only IMAP login).
    chat_fn: the local model call for the Why box's Auto-fill, called as chat_fn(messages) (default: llm.chat;
    tests pass a fake). prewrite: "Start today" also writes the Whys and makes CV + letter in the background (the serve command
    turns it on). form_opener: opens and fills an application form (default: formfill.open_and_fill).
    mail_scan: the Gmail spotter, called as mail_scan(conn, day) -> error line or None, in the background when Today
    or Status opens (at most every 15 minutes). Off by default; the serve command passes spotter.run.
    labeler: adds the Gmail label to emails the app sent, called as labeler(conn) -> error line or None, after a send.
    Off by default; the serve command passes network_label.run.
    board_check: looks at the flagged companies' job boards again, called as board_check(conn), in the background when
    Today or Jobs opens. Off by default; the serve command passes boards.daily. postings_dir: where the text of a
    flagged company's jobs is saved (default: the scout setting).
    morning_at: "09:00" = every day at that time: Start today, then open the ready forms filled in (off by default;
    `serve --morning`). notify: shows the result, called as notify(text) (default: a Mac notification).
    to_pdf: makes the PDF of a .docx, called as to_pdf(path) -> path or None (off by default: forms get the .docx; the
    serve command passes word_pdf.make).
    more_jobs: "5 more jobs", called as more_jobs(conn, day, n) -> new row ids (default: rundown.more).
    company_about: the Research button on a connection, called as company_about(company, role, ask) -> (phrase, page)
    (default: people_search.about_company; only on her click, rule 2 exception).
    sync: the datasync.Sync of two computers with the same data (off by default). While the other computer is in use,
    every page here is the "Use it on this computer" page and nothing runs in the background.
    allowed_hosts: extra Host header values to serve (tests: "testserver"); by default only
    127.0.0.1 / localhost on the server's own port."""
    app = FastAPI(title="Job search")
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"))       # the font
    extra_hosts = {h.lower() for h in (allowed_hosts or ())}

    def host_ok(request: Request) -> bool:
        """DNS rebinding guard: a page on evil.example that resolves to 127.0.0.1 is same-origin to the browser,
        but its requests still say Host: evil.example. Serve only our own loopback names on our own port."""
        host = request.headers.get("host", "").lower()
        server = request.scope.get("server") or (None, None)
        port = server[1]
        ok = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:
            ok |= {"127.0.0.1", "localhost"}
        return host in ok or host in extra_hosts

    @app.middleware("http")
    async def same_site_only(request: Request, call_next):
        """Rule 1: a page on another site must not be able to POST here (it could press "Approve & send").
        Every request must name this server in Host (all methods). For POSTs, browsers say where a request
        came from; clients that say nothing (curl, tests) are allowed. Origin "null" never matches."""
        if not host_ok(request):
            return PlainTextResponse("unknown host refused", status_code=403)
        if request.url.path.startswith("/ext/"):     # our own Chrome extension, by its fixed id, and nothing else
            from ..agents.extension import ORIGIN
            if request.headers.get("origin") != ORIGIN:
                return PlainTextResponse("cross-site request refused", status_code=403)
            if await run_in_threadpool(elsewhere) and request.url.path != "/ext/version":
                other = sync.active.get("name")
                return JSONResponse({"state": "error", "button": "Apply", "error": f"in use on your {other}",
                                     "text": f"The app is in use on your {other}. Open 127.0.0.1:8001 here and press the button there."})
            return await call_next(request)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            site = request.headers.get("sec-fetch-site")
            origin = request.headers.get("origin") or request.headers.get("referer")
            if site is not None:
                ok = site in ("same-origin", "none")
            elif origin is not None:
                ok = urlparse(origin).netloc.lower() == request.headers.get("host", "").lower()
            else:
                ok = True
            if not ok:
                return PlainTextResponse("cross-site request refused", status_code=403)
        if not request.url.path.startswith(("/static/", "/sync/")) and await run_in_threadpool(elsewhere):
            return sync_page(request)
        return await call_next(request)

    def elsewhere() -> bool:
        """Is the other computer in use? Asked again first when this one slept or the last look is old."""
        if sync is None:
            return False
        if time.time() - sync.checked > 2 * datasync.EVERY:
            sync.tick()
        return not sync.mine()

    def sync_page(request: Request, error: str = ""):
        when = sync.active.get("saved") or ""
        try:
            t = datetime.fromisoformat(when).astimezone()
            when = f"{'today' if t.date() == datetime.now().date() else 'on ' + t.date().isoformat()} at {t:%H:%M}"
        except ValueError:
            pass
        return TEMPLATES.TemplateResponse(request, "sync.html", {"nav": "", "other": sync.active.get("name"), "saved": when, "error": error})

    @app.post("/sync/here")
    def sync_here(request: Request):
        """Her click: bring the latest data and work on this computer from now on."""
        if sync is None or sync.mine():
            return _go("/today")
        try:
            kept = sync.take_over()
        except (datasync.SyncError, OSError, sqlite3.Error, ValueError) as e:
            sync.tick()
            return sync_page(request, str(e) or type(e).__name__)
        c = conn()
        try:                        # CVs the other computer had not finished
            db.migrate(c)           # its database can be from before this computer's code
            left = [r["id"] for r in c.execute("SELECT id FROM rundown_items WHERE status = 'making' ORDER BY started_at")]
        finally:
            c.close()
        for item_id in left:
            start_packet(item_id)
        return _go("/today", "", "Your data is here now." + (
            f" Some files had changed on both computers: this computer's versions are kept in {kept}." if kept else ""))

    if sync is not None:
        sync.tick()                 # who is in use? Before anything below starts work
        threading.Thread(target=sync.run, daemon=True).start()
    boot = db.connect(db_path)
    db.migrate(boot)
    from ..agents import rundown
    # A packet cut off by a server stop must not stay 'making': `serve` makes it again (below).
    unfinished = [r["id"] for r in boot.execute("SELECT id FROM rundown_items WHERE status = 'making' "
                                                "ORDER BY started_at")] if prewrite and not (sync and not sync.mine()) else []
    if not prewrite:
        rundown.reset_stale(boot, datetime.now())
    boot.close()

    threads: list = []          # packet threads started (tests join them)
    packet_lock = threading.Lock()      # one packet at a time: several at once made the whole computer slow

    def _thread_runner(item_id: int):
        """Default packet runner: a daemon thread with its own DB connection (SQLite connections are per thread)."""
        from ..agents import packet

        def run():
            c = db.connect(db_path)
            try:
                while True:                 # again when she changed the Why while it was being made
                    r = c.execute("SELECT opportunity_id, why, why_source, packet_name FROM rundown_items WHERE id = ?",
                                  (item_id,)).fetchone()
                    try:
                        with packet_lock:
                            res = packet.make(c, r["opportunity_id"], why=r["why"], why_source=r["why_source"],
                                              keep_cv=bool(r["packet_name"]))
                    except Exception as e:      # never leave the row 'making'
                        res = packet.Result("", None, None, "failed",
                                            [f"Something went wrong ({type(e).__name__}); try again."])
                    if rundown.finish(c, item_id, res, why=r["why"]):
                        break
            finally:
                c.close()
        t = threading.Thread(target=run, daemon=True)
        threads.append(t)
        t.start()
    # Gmail jobs: when each last started, its error line, and a lock so it never runs twice at once.
    mail = {"at": None, "error": None, "lock": threading.Lock()}        # the suggestions scan
    label = {"at": None, "error": None, "lock": threading.Lock()}       # the "Network" label on sent mail

    accepted = {"at": None, "error": None, "lock": threading.Lock()}    # LinkedIn's "accepted your invitation" emails
    board = {"at": None, "error": None, "lock": threading.Lock()}       # flagged companies' job boards

    def in_background(state: dict, job, force: bool):
        """Run job(conn) -> error line or None in a thread, so no page waits for Gmail. At most every 15 minutes
        unless forced."""
        now = datetime.now()
        if not force and state["at"] and (now - state["at"]).total_seconds() < 15 * 60:
            return
        if not state["lock"].acquire(blocking=False):
            return
        state["at"] = now

        def run():
            try:
                c = db.connect(db_path)
                try:
                    state["error"] = job(c)
                finally:
                    c.close()
            except Exception as e:      # noqa: BLE001 - a Gmail job must never stop the app
                state["error"] = f"Gmail check failed: {e.__class__.__name__}"
            finally:
                state["lock"].release()
        t = threading.Thread(target=run, daemon=True)
        threads.append(t)
        t.start()

    def look_at_mail(force: bool = False):
        if mail_scan is not None:
            in_background(mail, lambda c: mail_scan(c, _day()), force)
            in_background(accepted, look_for_accepted, force)

    def look_for_accepted(c):
        """New LinkedIn connections, from LinkedIn's emails: the tracker is updated and a notification says who."""
        from ..agents import linkedin_flow
        ids = (accept_check or linkedin_flow.check_acceptances)(c, _day())
        write_messages(c)
        ready = {p["id"] for p in linkedin_flow.connected_back(c)}
        for pid in ids:
            if pid in ready:
                p = c.execute("SELECT p.name, g.name AS org FROM people p LEFT JOIN organizations g ON g.id = p.org_id WHERE p.id = ?", (pid,)).fetchone()
                (notify or _notify)(f"{p['name']} ({p['org'] or 'no company'}) accepted your LinkedIn request. Your message for them is on Today.")
        if others := len([p for p in ids if p not in ready]):
            (notify or _notify)(f"{others} new LinkedIn connection{'s' if others > 1 else ''}. See Message connections on Today.")

    def look_at_boards():
        if board_check is not None:
            in_background(board, board_check, False)

    def label_sent(force: bool = False):
        if labeler is not None:
            in_background(label, labeler, force)
    start_packet = packet_runner or _thread_runner
    for item_id in unfinished:
        start_packet(item_id)

    def conn():
        # One short-lived connection per request: SQLite connections aren't shared across threads.
        return db.connect(db_path)

    def _chain_rows(c, org_id: int | None):
        """[the org's follow-up chain]: status and the next step (or the pause note). [] without an org."""
        from datetime import timedelta
        from ..agents import chain
        out = []
        for o in c.execute("""SELECT g.id, g.name, ch.status, ch.note FROM organizations g
                              LEFT JOIN org_chains ch ON ch.org_id = g.id
                              WHERE g.id = ?""", (org_id,)).fetchall():
            step = None
            if o["status"] == "active":
                # Far-future date: next_step then returns the next step with its due date, not only a due one.
                step = chain.next_step(c, o["id"], _day() + timedelta(days=3650))
            out.append({"org_id": o["id"], "org": o["name"], "status": o["status"], "note": o["note"],
                        "step": step})
        return out

    @app.get("/")
    def home():
        return _go("/today")

    @app.get("/tracker")
    def tracker_page(request: Request, q: str = "", show: str = "", msg: str = "", nxt: str = Query("", alias="next"),
                     nextlabel: str = ""):
        """Every company she applied to or contacted: jobs, people, each message with its date, the next follow-up."""
        from ..agents import status
        c = conn()
        try:
            rows = [x for x in status.companies(c, _day(), _drafts_dir()) if status.matches(
                q, x["name"], x["country"], *(j["title"] for j in x["jobs"]), *(p["name"] for p in x["people"]))]
        finally:
            c.close()
        tabs = [("", "All"), ("due", "Follow up now"), ("planned", "Follow-up planned"), ("none", "Messaged, no follow-up planned"), ("applied", "Applied"),
                ("messaged", "Messaged"), ("replied", "Replied")]
        return _page(request, "tracker.html", "tracker", msg, nxt, nextlabel, {
            "rows": [x for x in rows if not show or show in x["tags"]], "q": q, "show": show,
            "tabs": [(k, label, sum(1 for x in rows if not k or k in x["tags"])) for k, label in tabs]})

    @app.get("/followups")
    def followups_page(request: Request, msg: str = "", next: str = "", nextlabel: str = ""):
        """Every planned follow-up, with a person or only a company, by date."""
        c = conn()
        try:
            day = _day()
            rows = [{**dict(r), "days": (datetime.fromisoformat(r["due_at"][:10]).date() - day).days}
                    for r in tracker.followups_due(c, day, within_days=3650)]
            orgs = [r["name"] for r in c.execute("SELECT name FROM organizations WHERE in_tracker = 1 ORDER BY name")]
        finally:
            c.close()
        groups = [("Overdue", [r for r in rows if r["days"] < 0]), ("Next 7 days", [r for r in rows if 0 <= r["days"] <= 7]),
                  ("Later", [r for r in rows if r["days"] > 7])]
        return _page(request, "followups.html", "followups", msg, next, nextlabel, {"groups": groups, "total": len(rows), "orgs": orgs})

    @app.post("/followups")
    def followup_add(org: str = Form(""), date: str = Form(""), note: str = Form("")):
        """A follow-up with a company, when there is no person to attach it to. Nothing is sent."""
        if not org.strip() or not _when(date, ""):
            return _go("/followups", msg="Not saved: give a company and a date.")
        c = conn()
        try:
            tracker.add_followup(c, date, org_id=tracker.get_or_create_org(c, org), note=note.strip() or "date you chose")
            c.commit()
        finally:
            c.close()
        return _go("/followups", msg=f"Follow-up with {org.strip()} planned for {date}.")

    @app.post("/followups/{followup_id}")
    def followup_change(followup_id: int, date: str = Form(""), done: str = Form("")):
        """Another date, or done."""
        if not done and not _when(date, ""):
            return _go("/followups", msg="Not saved: pick a date.")
        c = conn()
        try:
            tracker.move_followup(c, followup_id, None if done else date)
        finally:
            c.close()
        return _go("/followups")

    @app.post("/people/{person_id}/followup")
    def person_followup(person_id: int, date: str = Form(""), back: str = Form("")):
        """The next follow-up with someone: a new date, or none (empty). Nothing is sent."""
        c = conn()
        try:
            if date and not _when(date, ""):
                return _back(back, "/tracker")
            tracker.set_followup(c, person_id, date or None)
        finally:
            c.close()
        return _back(back, "/tracker")

    @app.get("/status")
    def status_page(request: Request, msg: str = "", next: str = "", nextlabel: str = ""):
        from ..agents import linkedin_flow, spotter, status
        look_at_mail()
        label_sent()
        c = conn()
        try:
            day = _day()
            ctx = {
                "mail": [{"h": h, "url": _message_link(h["message_id"])} for h in spotter.open_hits(c)],
                "mail_error": mail["error"], "label_error": label["error"],
                "coming": status.coming_up(c, day),
                "other": status.other_deadlines(c, day),
                "apps": status.applications(c),
                "people": status.people(c),
                "waiting": [_li_row(c, p) for p in linkedin_flow.pending(c, day)],
                "no_answer": [_li_row(c, p) for p in linkedin_flow.no_answer(c, day)],
            }
        finally:
            c.close()
        return _page(request, "status.html", "status", msg, next, nextlabel, ctx)

    def _back(back: str, path: str, anchor: str = ""):
        """To the page the button was on (its form says which), else to `path`."""
        return _go(_safe_next(back)) if _safe_next(back) else _go(path, anchor)

    @app.post("/jobs/{opp_id}/result")
    def job_result(opp_id: int, etype: str = Form(...), back: str = Form("")):
        """She heard back about an application: interview, offer or rejection."""
        from fastapi import HTTPException
        from ..agents import status
        if etype not in status.STATES:
            raise HTTPException(400)
        c = conn()
        try:
            if not c.execute("SELECT 1 FROM events WHERE opportunity_id = ? AND type = 'applied'", (opp_id,)).fetchone():
                raise HTTPException(404)
            tracker.record_event(c, etype, opportunity_id=opp_id, at=_day())
        finally:
            c.close()
        return _back(back, "/status", "applications")

    def _when(day_text: str, time_text: str) -> str | None:
        """"YYYY-MM-DD" or "YYYY-MM-DD HH:MM" from a form's date and time; None if there is no valid date."""
        fmt = "%Y-%m-%d %H:%M" if time_text else "%Y-%m-%d"
        try:
            return datetime.strptime(f"{day_text} {time_text}".strip(), fmt).strftime(fmt)
        except ValueError:
            return None

    @app.post("/mail/label")
    def mail_label():
        """"Try again" after the "Network" label could not be added."""
        label_sent(force=True)
        return _go("/status", "gmail")

    @app.post("/mail/{hit_id}/{action}")
    def mail_decide(hit_id: int, action: str, job: str = Form(""), date: str = Form(""), time: str = Form("")):
        """Her click on a Gmail suggestion. Only this changes a status; the scan itself never does."""
        from fastapi import HTTPException
        from ..agents import replies, spotter, status
        if action not in ("interview", "rejected", "reply", "followup", "dismiss"):
            raise HTTPException(404)
        c = conn()
        try:
            h = c.execute("SELECT * FROM mail_hits WHERE id = ?", (hit_id,)).fetchone()
            if not h:
                raise HTTPException(404)
            opp = status.job(c, int(job)) if job.isdigit() else None
            pid, start = h["person_id"], _when(date, time)
            problem = {"interview": "Not added: pick a date for the interview." if not start
                       else "" if opp else "Not added: choose the job.",
                       "rejected": "" if opp else "Not saved: choose the job.",
                       "reply": "" if pid else "Not saved: the app does not know this person.",
                       "followup": "Not saved: pick a date to write again." if not start
                       else "" if pid else "Not saved: the app does not know this person."}.get(action, "")
            if problem:
                return _go("/status", "gmail", problem)
            if not spotter.close(c, hit_id, "dismissed" if action == "dismiss" else "confirmed", _day()):
                return _go("/status", "gmail")           # already decided (a double click)
            if action == "interview":
                c.execute("INSERT INTO interviews (opportunity_id, person_id, starts_at, note, source_message_id) "
                          "VALUES (?, ?, ?, ?, ?)", (opp["job"]["id"], pid, start, h["subject"], h["message_id"]))
                if opp["result"] != "interview":
                    tracker.record_event(c, "call booked", opportunity_id=opp["job"]["id"], at=_day())
            elif action == "rejected":
                tracker.record_event(c, "rejected", opportunity_id=opp["job"]["id"], at=_day())
            elif action == "reply":
                replies.add_manual(c, pid, _day())
            elif action == "followup":
                tracker.record_event(c, "replied", person_id=pid, at=_day())
                tracker.add_followup(c, start[:10], pid, note="they asked to hear from you then")
            c.commit()
        finally:
            c.close()
        return _go("/status", "gmail")

    @app.post("/jobs/{opp_id}/interview")
    def interview_add(opp_id: int, date: str = Form(""), time: str = Form(""), note: str = Form("")):
        """An interview with its date. The application's result becomes "interview" too."""
        from fastapi import HTTPException
        from ..agents import status
        start = _when(date, time)
        if not start:
            return _go(f"/jobs/{opp_id}", msg="Not added: pick a date for the interview.")
        c = conn()
        try:
            j = status.job(c, opp_id)
            if not j:
                raise HTTPException(404)
            c.execute("INSERT INTO interviews (opportunity_id, starts_at, note) VALUES (?, ?, ?)",
                      (opp_id, start, note.strip() or None))
            if j["result"] != "interview":
                tracker.record_event(c, "call booked", opportunity_id=opp_id, at=_day())
            c.commit()
        finally:
            c.close()
        return _go(f"/jobs/{opp_id}")

    @app.post("/jobs/{opp_id}/today")
    def job_to_today(opp_id: int):
        """"Put on Today": from there she approves it like any pick (why, CV + letter)."""
        from fastapi import HTTPException
        from ..agents import packet, scout_fetch, status
        c = conn()
        try:
            ctx = status.job(c, opp_id)
            if not ctx:
                raise HTTPException(404)
            if ctx["applied"]:
                return _go(f"/jobs/{opp_id}")
            j = ctx["job"]
            if (j["url"] or "").strip() and not (j["posting_text"] or "").strip():
                try:                            # so the warnings on Today come from the real posting
                    packet._fetch_text(c, j, fetcher or scout_fetch.Fetcher())
                except (scout_fetch.FetchError, OSError):
                    pass                        # the row says the posting was not read
            item_id = rundown.add(c, opp_id, _day())
        finally:
            c.close()
        if prewrite:
            _write_ahead()
        return _go("/today", f"job-{item_id}")

    @app.post("/interviews/{interview_id}/delete")
    def interview_delete(interview_id: int):
        """Typed wrong or cancelled. Only the date goes away; the application's result stays."""
        from fastapi import HTTPException
        c = conn()
        try:
            r = c.execute("SELECT opportunity_id FROM interviews WHERE id = ?", (interview_id,)).fetchone()
            if not r:
                raise HTTPException(404)
            c.execute("DELETE FROM interviews WHERE id = ?", (interview_id,))
            c.commit()
        finally:
            c.close()
        return _go(f"/jobs/{r['opportunity_id']}")

    @app.get("/scout")
    def scout_page(list: str = "summer"):
        return _go("/jobs", list=_lst(list))        # the old address of the Jobs list

    ranked: dict = {}           # list -> (what the scores depend on, (rows, warnings)): scoring takes over a second

    def _ranked(c, lst: str):
        """(every job of the list, {job id: why she may not be able to apply}); jobs with a warning come last."""
        from ..agents import eligible, scout
        from ..agents.scout_profile import load_profile
        from ..config import settings
        key = tuple(c.execute("SELECT (SELECT count(*) || '-' || coalesce(max(id), 0) FROM opportunities), "
                              "(SELECT count(posting_text) FROM opportunities), (SELECT count(*) FROM llm_scores), "
                              "(SELECT count(*) FROM opportunities WHERE status IN ('rejected', 'offer'))").fetchone())
        if ranked.get(lst, (None,))[0] != key:
            profile, cfg = load_profile(), settings.get("scout", {})
            rows = scout.rank(c, lst, profile, cfg, include_skipped=True, write=False)
            # Jobs whose posting was never read have only a title to go by.
            cant = {r["id"]: eligible.warnings(dict(r), lst, profile, cfg)
                    for r in c.execute("SELECT id, title, posting_text AS text, location FROM opportunities")}
            ranked[lst] = (key, (sorted(rows, key=lambda r: bool(cant[r.id])), cant))
        return ranked[lst][1]

    JOBS_SHOWN = 100

    @app.get("/jobs")
    def jobs_page(request: Request, list: str = "summer", q: str = "", show: str = "", msg: str = "", next: str = "",
                  nextlabel: str = ""):
        """All saved jobs of one list, best first: search, or only applied / ready / skipped / flagged-company ones."""
        from ..agents import boards, status
        look_at_boards()
        lst = _lst(list)
        c = conn()
        try:
            rows, cant = _ranked(c, lst)
            state = {r["opportunity_id"]: r["status"] for r in c.execute("SELECT opportunity_id, status FROM rundown_items")}
            for r in c.execute("SELECT DISTINCT opportunity_id FROM events WHERE type = 'applied' AND opportunity_id IS NOT NULL"):
                state[r["opportunity_id"]] = "applied"
            companies = boards.flagged(c)
            starred = {b["name"].lower() for b in companies}
            first = {b["name"].lower() for b in companies if b["first"]}
            rows = sorted(rows, key=lambda r: (r.org or "").lower() not in first)      # stable: best fit stays first
            if show == "flagged":
                rows = [r for r in rows if (r.org or "").lower() in starred]
            elif show in ("applied", "ready", "skipped"):
                rows = [r for r in rows if state.get(r.id) == show]
            elif not q.strip():
                rows = [r for r in rows if r.screen != "skip"]      # not a fit: only a search shows them
            rows = [r for r in rows if status.matches(q, r.org, r.title, r.location)]
        finally:
            c.close()
        return _page(request, "jobs.html", "jobs", msg, next, nextlabel,
                     {"rows": rows[:JOBS_SHOWN], "total": len(rows), "lst": lst, "q": q, "show": show, "state": state,
                      "cant": cant, "companies": companies, "starred": starred})

    @app.post("/companies")
    def flag_company(company: str = Form("")):
        """The company bar on the Jobs page: flag it, find its job board, save the jobs that can fit."""
        from ..agents import boards, scout_fetch
        from ..config import ROOT, settings
        cfg = settings.get("scout", {})
        c = conn()
        try:
            r = boards.flag(c, company, fetcher or scout_fetch.Fetcher(), cfg=cfg,
                            postings_dir=Path(postings_dir or ROOT / cfg.get("postings_dir", "data/postings")))
            n = {lst: c.execute("SELECT count(*) FROM opportunities WHERE org_id = ? AND lists LIKE ?",
                                (r.org_id, f"%{lst}%")).fetchone()[0] for lst in ("summer", "long")}
        except ValueError as e:
            return _go("/jobs", msg=str(e))
        finally:
            c.close()
        if r.site is None:
            return _go("/jobs", msg=f"No job board found for {r.name}. It is flagged, but the app can't check it for jobs. "
                                    "Paste a link to its job page if it has one.")
        where = f" in {r.places}" if r.places else ""
        return _go("/jobs", q=r.name, list="summer" if n["summer"] or not n["long"] else "long",
                   msg=f"★ {r.name}: {r.open} open job{'' if r.open == 1 else 's'}{where}. Worth a look: {n['summer']} summer, "
                       f"{n['long']} long-term. The app checks it again every day. Wrong company? Remove it below.")

    @app.post("/companies/{board_id}/first")
    def company_first(board_id: int):
        from ..agents import boards
        c = conn()
        try:
            boards.toggle_first(c, board_id)
        finally:
            c.close()
        return _go("/jobs", show="flagged")

    @app.post("/companies/{board_id}/remove")
    def unflag_company(board_id: int):
        from ..agents import boards
        c = conn()
        try:
            boards.unflag(c, board_id)
        finally:
            c.close()
        return _go("/jobs", show="flagged")

    @app.get("/jobs/{opp_id}")
    def job_page(request: Request, opp_id: int, msg: str = "", link: list[str] = Query(default=[]), next: str = "",
                 nextlabel: str = ""):
        from fastapi import HTTPException
        from ..agents import packet, people, reviewer, status
        from ..agents import people_search as ps
        c = conn()
        try:
            ctx = status.job(c, opp_id)
            if not ctx:
                raise HTTPException(404)
            j, item = ctx["job"], ctx["item"]
            lst = "summer" if "summer" in ctx["lists"] else "long"
            rows, cant = _ranked(c, lst)
            ctx["cant"] = cant[opp_id]
            ctx["fit"] = {r.id: r.final for r in rows}.get(opp_id)
            ctx["files"] = [(kind, label, reviewer.current_status(c, d / f"{item['packet_name']}.docx"))
                            for kind, label, d in zip(("cv", "letter"), ("CV", "Letter"), packet.out_dirs())
                            if (d / f"{item['packet_name']}.docx").exists() or item["status"] == "ready"] \
                if item and item["packet_name"] else []
            ctx["suggest"] = ps.suggestions(ps.hits_for(c, opp_id), j["org"] or "", j["title"] or "",
                                            j["posting_text"] or j["notes"] or "") if ctx["applied"] else []
            ctx["chains"] = _chain_rows(c, j["org_id"])
            ctx["apply"] = _apply_state(c, opp_id)
        finally:
            c.close()
        ctx["links"] = [(people.search_label(u), u) for u in link if u.startswith("https://www.google.com/search?q=")]
        ctx["track"] = rundown.track_label(j["track"])
        return _page(request, "job.html", "jobs", msg, next, nextlabel, ctx)

    @app.get("/lookup")
    def lookup_page(request: Request, org: int = 0, msg: str = "", next: str = "", nextlabel: str = ""):
        """One bar for a company or lab. Shows what is saved: only the button searches (rule 2)."""
        from fastapi import HTTPException
        from ..agents import eligible, people_search as ps
        from ..agents.scout_profile import load_profile
        from ..config import settings
        c = conn()
        try:
            ctx = {"org": None, "recent": c.execute("SELECT l.org_id, g.name FROM lookups l JOIN organizations g ON g.id = l.org_id "
                                                    "ORDER BY l.looked_at DESC, l.rowid DESC LIMIT 12").fetchall()}
            if org:
                ctx["org"] = c.execute("SELECT id, name FROM organizations WHERE id = ?", (org,)).fetchone()
                if not ctx["org"]:
                    raise HTTPException(404)
                rows = c.execute("SELECT id, title, location, lists, posting_text AS text FROM opportunities WHERE org_id = ? "
                                 "AND status IN ('new', 'drafted') AND dupe_of IS NULL AND coalesce(screen, '') != 'skip' "
                                 "ORDER BY lists NOT LIKE '%summer%', coalesce(fit_score, rule_score, 0) DESC, id", (org,)).fetchall()
                try:
                    profile, cfg = load_profile(), settings.get("scout", {})
                    cant = {r["id"]: eligible.warnings(dict(r), "summer" if "summer" in r["lists"] else "long", profile, cfg) for r in rows}
                except Exception:                    # noqa: BLE001 - a broken profile must not take the page down
                    cant = {r["id"]: [] for r in rows}
                hits = ps.lookup_hits(c, org)
                found = ps.worth_knowing(hits or [], ctx["org"]["name"], settings["people"].get("lookup_areas", []))
                known = {(r["profile_url"] or "").lower(): r["id"] for r in c.execute("SELECT id, profile_url FROM people WHERE org_id = ?", (org,))}
                for p in found:
                    p["person_id"] = known.get(p["url"].lower())
                mine = c.execute("SELECT id, name, role, relationship, status FROM people WHERE org_id = ? AND in_tracker = 1 "
                                 "ORDER BY last_contacted IS NULL, last_contacted DESC, id", (org,)).fetchall()
                found = [p for p in found if p["person_id"] not in {m["id"] for m in mine}]
                ctx |= {"jobs": sorted(rows, key=lambda r: bool(cant[r["id"]]))[:10], "total": len(rows), "cant": cant,
                        "people": found, "mine": mine,
                        "counts": [(k, label, n) for k, label in (("summer", "summer"), ("long", "long-term"))
                                   if (n := sum(k in r["lists"].split(",") for r in rows))], "looked": hits is not None}
        finally:
            c.close()
        return _page(request, "lookup.html", "lookup", msg, next, nextlabel, ctx)

    @app.post("/lookup")
    def lookup(place: str = Form("")):
        """Find a place's jobs (flags it, like the bar on Jobs) and people there (rule 2 exception: her click)."""
        from ..agents import boards, people_search as ps, scout_fetch
        from ..config import ROOT, settings
        cfg, areas = settings.get("scout", {}), settings["people"].get("lookup_areas", [])
        c = conn()
        try:
            r = boards.flag(c, place, fetcher or scout_fetch.Fetcher(), cfg=cfg,
                            postings_dir=Path(postings_dir or ROOT / cfg.get("postings_dir", "data/postings")))
            try:
                hits = (people_lookup or (lambda org: ps.look_up(org, areas)))(r.name)
                ps.save_lookup(c, r.org_id, hits, _day().isoformat())
                msg = ""
            except (ps.NoKey, ps.SearchError) as e:
                msg = f"People: {e}"
        except ValueError as e:
            return _go("/lookup", msg=str(e))
        finally:
            c.close()
        return _go("/lookup", org=r.org_id, msg=msg)

    @app.post("/lookup/{org_id}/use")
    def lookup_use(org_id: int, url: str = Form("")):
        """Add one of the people found there and draft a message to them. Nothing is sent."""
        from fastapi import HTTPException
        from ..agents import people_search as ps
        c = conn()
        try:
            hit = next((h for h in ps.lookup_hits(c, org_id) or [] if h.url == url), None)
            if hit is None:
                raise HTTPException(404)
            return _chosen(c, org_id, hit.name, hit.headline, hit.url, hit.snippet)
        finally:
            c.close()

    @app.post("/lookup/{org_id}/add")
    def lookup_add(org_id: int, name: str = Form(""), role: str = Form(""), url: str = Form(""), brown: str = Form("")):
        """Someone she found herself (LinkedIn's alumni list, BrownConnect): typed in by her, never fetched."""
        from ..agents.people_pages import LINKEDIN_IN
        url = url.strip()
        url = url if "://" in url else f"https://{url}"
        if not name.strip() or not LINKEDIN_IN.match(url):
            return _go("/lookup", org=org_id, msg="Type their name and the link of their LinkedIn profile (linkedin.com/in/...)")
        c = conn()
        try:
            return _chosen(c, org_id, name.strip(), role, url, "", brown=bool(brown))
        finally:
            c.close()

    def _chosen(c, org_id: int, name: str, role: str, url: str, bio: str, brown: bool = False):
        """Add a person she chose at a place and draft a message to them (sends nothing)."""
        from fastapi import HTTPException
        from ..agents import people, people_search as ps
        org = c.execute("SELECT name FROM organizations WHERE id = ?", (org_id,)).fetchone()
        if not org:
            raise HTTPException(404)
        pid = people.add_at_org(c, org["name"], name, role, url, bio, _pcfg())
        if ps.RECRUITER.search(role or ""):
            c.execute("UPDATE people SET is_recruiter = 1 WHERE id = ?", (pid,))
        c.execute("UPDATE people SET in_tracker = 1 WHERE id = ?", (pid,))
        c.commit()
        if brown:
            people.tag(c, pid, "brown", "Brown alum", _pcfg())
        why_not = people.draft_for(c, pid, _pcfg(), _day(), draft_kw or {})
        if why_not:
            return _go("/lookup", org=org_id, msg=f"Added {name}. No message yet: {why_not}")
        return _go("/lookup", org=org_id, msg=f"Added {name}. Their message is on Today.", next_href="/today#step-4", next_label="Open Today")

    @app.get("/people")
    def people_page(request: Request, q: str = "", show: str = "", sel: int = 0, msg: str = "", nxt: str = Query("", alias="next"), nextlabel: str = ""):
        """Everyone in the tracker, next follow-up first; people not messaged yet at the end."""
        from ..agents import status
        look_at_mail()
        c = conn()
        try:
            got = status.people(c)
            found = [p for p in got["contacted"] + got["rest"] if status.matches(q, p["name"], p["org"], p["role"], status.stage(p))]
            tabs = [("new", "To message"), ("waiting", "Waiting"), ("messaged", "Messaged"), ("replied", "Replied"),
                    ("rest", "Not contacted"), ("", "All")]
            rows = [p for p in found if not show or status.group(p) == show]
            # Beside the list: who she clicked, else the first one with a message to send.
            chosen = next((p for p in rows if p["id"] == sel), None) or next(
                (p for p in rows if show == "new" and p["li_message_path"]), None)
            ctx = {"rows": rows, "q": q, "show": show, "group": status.group, "sel": _li_row(c, chosen) if chosen else None,
                   "groups": [(k, label, sum(1 for p in found if not k or status.group(p) == k)) for k, label in tabs]}
        finally:
            c.close()
        return _page(request, "people.html", "people", msg, nxt, nextlabel, ctx)

    @app.get("/people/{person_id}")
    def person_page(request: Request, person_id: int, msg: str = "", next: str = "", nextlabel: str = ""):
        from fastapi import HTTPException
        from ..agents import status
        c = conn()
        try:
            ctx = status.person(c, person_id)
            if not ctx:
                raise HTTPException(404)
            ctx["li"] = _li_row(c, ctx["p"])
            ctx["chains"] = _chain_rows(c, ctx["p"]["org_id"])
        finally:
            c.close()
        ctx["draft"] = ""
        if ctx["pick"] and ctx["pick"]["draft_path"]:
            path = _Path(ctx["pick"]["draft_path"]).resolve()
            if path.parent == _drafts_dir() and path.exists():
                ctx["draft"] = path.read_text(encoding="utf-8", errors="replace")
        return _page(request, "person.html", "people", msg, next, nextlabel, {**ctx, "types": tracker.EVENT_TYPES})

    def _lst(lst: str) -> str:
        return lst if lst in ("summer", "long") else "summer"

    def _job_back(opp_id: int, msg: str = "", links=(), next_href: str = "", next_label: str = ""):
        return _go(f"/jobs/{opp_id}", msg=msg, next_href=next_href, next_label=next_label, link=[*links])

    @app.post("/scout/{opp_id}/applied")
    def scout_applied(opp_id: int):
        from ..agents import people
        c = conn()
        try:
            people.mark_applied(c, opp_id, _day())
        finally:
            c.close()
        return _job_back(opp_id)        # the row updates in place

    def _dive(c, opp_id: int):
        """Dive Deeper for one applied job (shared by the Scout button and the Today applied form).
        Returns (res, outcome): outcome is None (res.reason says what happened), ("suggest", org) when the people
        search found names to pick from, or ("error", text) / ("none", org) when the search failed / found nobody."""
        from ..agents import people
        res = people.dive(c, opp_id, _pcfg(), today=_day(), draft_kw=draft_kw or {}, discover_fn=discover)
        if res.pick_id is None and res.reason.startswith("nobody found"):
            # Nobody known there: the same click runs the people search (rule 2 exception) and the
            # suggestions show at the top of the page. Google links stay as the backup.
            from ..agents import people_search as ps
            o = c.execute("""SELECT o.title, g.name FROM opportunities o JOIN organizations g ON g.id = o.org_id
                             WHERE o.id = ?""", (opp_id,)).fetchone()
            try:
                hits = (people_search or ps.find_people)(o["name"], o["title"] or "")
            except (ps.NoKey, ps.SearchError) as e:
                return res, ("error", str(e))
            ps.save_hits(c, opp_id, hits, _day().isoformat())
            return res, ("suggest" if hits else "none", o["name"])
        return res, None

    @app.post("/scout/{opp_id}/dive")
    def scout_dive(opp_id: int):
        c = conn()
        try:
            res, out = _dive(c, opp_id)
        finally:
            c.close()
        if out and out[0] == "error":
            return _job_back(opp_id, f"{res.reason}. {out[1]}", res.links)
        if out and out[0] == "suggest":
            return _job_back(opp_id, f"Suggested people at {out[1]}: pick one")
        if out:
            return _job_back(opp_id, f"{res.reason}; the search found nobody either", res.links)
        return _job_back(opp_id, res.reason, res.links, "/today#step-4", "Open Today")

    @app.post("/scout/{opp_id}/add-person")
    def scout_add_person(opp_id: int, name: str = Form(""), role: str = Form(""), url: str = Form("")):
        """Someone you found yourself for an applied job (name, role, profile link you pasted): add them, then
        Dive Deeper drafts to them. The link is stored, never opened by the app (rule 2)."""
        from ..agents import people
        c = conn()
        try:
            if not people.is_applied(c, opp_id):
                return _job_back(opp_id, 'click "✓ I applied on their site" first')
            try:
                pid = people.add_found_person(c, opp_id, name, role, url, _pcfg())
            except ValueError as e:
                return _job_back(opp_id, f"not added: {e}")
            res = people.dive(c, opp_id, _pcfg(), today=_day(), draft_kw=draft_kw or {},
                              discover_fn=lambda conn_, org: None, prefer_id=pid)
            picked = res.pick_id and c.execute("SELECT person_id FROM daily_picks WHERE id = ?",
                                               (res.pick_id,)).fetchone()[0] == pid
        finally:
            c.close()
        if picked:
            return _job_back(opp_id, f"added {name.strip()}: their draft is on Today (Applied jobs)",
                               next_href="/today#step-4", next_label="Open Today")
        if res.reason == "already picked":
            return _job_back(opp_id, f"added {name.strip()}. Another person's Dive draft is still open: "
                                     "skip it on Today, then click Dive deeper again",
                               next_href="/today#step-4", next_label="Open Today")
        return _job_back(opp_id, f"added {name.strip()}, not drafted: {res.reason}")

    @app.post("/scout/{opp_id}/laidlaw")
    def scout_laidlaw(opp_id: int, on: str = Form("0")):
        c = conn()
        try:
            c.execute("UPDATE opportunities SET laidlaw = ? WHERE id = ?", (1 if on == "1" else 0, opp_id))
            c.commit()
        finally:
            c.close()
        return _job_back(opp_id)

    @app.post("/orgs/{org_id}/chain/start")
    def chain_start(org_id: int, back: str = Form("")):
        from ..agents import chain
        c = conn()
        try:
            chain.start(c, org_id, _day())
        finally:
            c.close()
        return _back(back, "/status")

    @app.post("/orgs/{org_id}/chain/give-up")
    def chain_give_up(org_id: int, back: str = Form("")):
        from ..agents import chain
        c = conn()
        try:
            chain.give_up(c, org_id, _day())
        finally:
            c.close()
        return _back(back, "/status")

    # ---------- People finder: today's 5 + 1 (stage 5b). Nothing is ever sent from here.
    import json
    from datetime import date as _date
    from pathlib import Path as _Path

    def _pcfg():
        from ..agents import people
        return people_cfg if people_cfg is not None else people.load_config()

    def _day():
        return today() if today else _date.today()

    def _li_row(c, p):
        """A LinkedIn-flow person for a list: stored message text, profile link or a Google search link."""
        from ..agents import people
        text = ""
        if p["li_message_path"]:
            path = _Path(p["li_message_path"]).resolve()
            if path.parent == _drafts_dir() and path.exists():
                text = path.read_text(encoding="utf-8", errors="replace")
        org = c.execute("SELECT name, interest, interest_source FROM organizations WHERE id = ?", (p["org_id"],)).fetchone() \
            if p["org_id"] else None
        url = next((u for u in (p["profile_url"], p["email"]) if u and "linkedin.com/in/" in u.lower()), "")
        # No direct /in/ link: a Google search for their profile (built, never fetched).
        search = people.linkedin_search_url(p["name"], org["name"] if org else "")
        warnings, message = _split_draft(text) if text else ([], "")      # Copy copies the message only
        blocked = "" if message else people.connection_blocked(c, p, _day())
        return {"p": p, "org": org["name"] if org else "", "message": message, "warnings": warnings,
                "url": url, "search": search, "blocked": blocked, "interest": (org["interest"] or "") if org else "",
                "source": (org["interest_source"] or "") if org else ""}

    # ---- Today jobs: approve (CV + letter in the background), skip, retry, applied ----

    def _jobs_back(msg: str = "", next_href: str = "", next_label: str = ""):
        return _go("/today", "step-3", msg, next_href, next_label)

    def _start(c, item_id: int, why: str, why_source: str | None, only_new: bool = False, remake: bool = False):
        """approve() is the only gate: the runner starts only when it moved the row to 'making'."""
        if rundown.approve(c, item_id, why, why_source, datetime.now(), only_new=only_new, remake=remake):
            if form_state.get(item_id, {}).get("busy") or form_state.get(item_id, {}).get("open"):
                outdated.add(item_id)
                form_state[item_id] = {"error": OLD_LETTER}
            start_packet(item_id)

    @app.post("/today/job/{item_id}/approve")
    def job_approve(item_id: int, why: str = Form(""), why_source: str = Form("")):
        why = why.strip()
        if not why:      # the letter needs her reason: nothing starts without one
            return _go("/today", "step-3", "Type a sentence on why this job, or click Auto-fill.",
                       f"/today#job-{item_id}", "Go to the job")
        c = conn()
        try:
            # Her text is 'llm' only if it is exactly the stored Auto-fill; any edit makes it hers ('typed').
            # The form's why_source field is ignored.
            r = c.execute("SELECT why, why_source FROM rundown_items WHERE id = ?", (item_id,)).fetchone()
            same = bool(r and why and r["why_source"] == "llm" and r["why"] == why)
            making = c.execute("SELECT 1 FROM rundown_items WHERE id = ? AND status = 'making'", (item_id,)).fetchone()
            _start(c, item_id, why, "llm" if same else ("typed" if why else None))
        finally:
            c.close()
        return _jobs_back("Saved: your Why goes into the letter being made now." if making and not same else "")

    @app.post("/today/job/{item_id}/letter-company")
    def job_letter_company(item_id: int, name: str = Form("")):
        """She corrects the company's name as letters write it (empty = the saved name again). Every open letter to that
        company is made again, and the name changes in their Whys too; the Reviewer checks them as always."""
        here, name = f"job-{item_id}", " ".join(name.split())[:120]
        c = conn()
        try:
            g = c.execute("SELECT g.id, g.name, COALESCE(g.letter_name, g.name) AS now FROM rundown_items i "
                          "JOIN opportunities o ON o.id = i.opportunity_id JOIN organizations g ON g.id = o.org_id WHERE i.id = ?",
                          (item_id,)).fetchone()
            new = name or (g["name"] if g else "")
            if not g or new == g["now"]:
                return _go("/today", here)
            rows = c.execute("SELECT i.id, i.status, i.why, i.why_source FROM rundown_items i JOIN opportunities o ON o.id = i.opportunity_id "
                             "WHERE o.org_id = ? AND i.status IN ('shown', 'making', 'failed', 'ready', 'needs_you')", (g["id"],)).fetchall()
            if any(r["status"] == "making" for r in rows):
                return _go("/today", here, f"Not changed yet: a letter to {g['now']} is being made right now. Try again in a minute.")
            c.execute("UPDATE organizations SET letter_name = ? WHERE id = ?", (None if new == g["name"] else new, g["id"]))
            # The new name first: "Org" -> "Org Labs" must not turn an "Org Labs" into "Org Labs Labs".
            old = re.compile(rf"(?<!\w)(?:{re.escape(new)}|{re.escape(g['now'])})(?!\w)")
            whys = {r["id"]: old.sub(lambda _: new, r["why"] or "") for r in rows}
            again = [r for r in rows if r["status"] in ("ready", "needs_you") and whys[r["id"]]]
            for r in rows:
                if r not in again and whys[r["id"]] != (r["why"] or ""):
                    c.execute("UPDATE rundown_items SET why = ? WHERE id = ?", (whys[r["id"]], r["id"]))
            c.commit()
            for r in again:
                _start(c, r["id"], whys[r["id"]], r["why_source"], remake=True)
        finally:
            c.close()
        n = len(again)
        return _go("/today", here, f"Letters to this company now say {new}." + (
            f" Making {n} letter{'' if n == 1 else 's'} again, about 30 seconds each." if n else ""))

    model_lock = threading.Lock()       # one posting at a time: the local model is slow enough already

    picked: dict = {}       # rundown item -> [posting text, the model's reply, wordings shown]: a second click needs no model

    def _write_why(c, item_id: int, ahead: bool = False, again: bool = False) -> tuple[str, str, str] | None:
        """Write a complete 'Why this job?': the LOCAL model picks two things from the posting, coverletter.auto_why
        writes the rest from her approved facts. Returns None when stored (or already there), else (message, link, link label).
        ahead: written before she asks, so only an empty box of a job she has not decided on is filled.
        again: she clicked with the text already on the page, so give the next wording."""
        import httpx
        from .. import llm
        from ..agents import coverletter, tailor
        from ..facts import FactBankError
        from ..config import ROOT, settings
        r = c.execute("SELECT i.status, i.why, i.why_source, o.id, o.title, o.url, o.posting_text, COALESCE(g.letter_name, g.name) AS org "
                      "FROM rundown_items i JOIN opportunities o ON o.id = i.opportunity_id "
                      "LEFT JOIN organizations g ON g.id = o.org_id WHERE i.id = ?", (item_id,)).fetchone()
        if not r or r["status"] not in ("shown", "failed", "needs_you"):
            return None
        if r["why"] and (ahead or (r["why_source"] == "llm" and not again)):
            return None
        host = urlparse(settings.get("llm", {}).get("base_url", "http://localhost:11434/v1")).hostname
        if host not in ("localhost", "127.0.0.1"):
            return "Auto-fill only uses a model running on this computer; type it instead.", "", ""
        text = (r["posting_text"] or "").strip()
        if not text:            # fetch it once (same helper as the packet), so the model has it to go on
            from ..agents import packet, scout_fetch
            try:
                if not (r["url"] or "").strip():
                    raise scout_fetch.FetchError("no link")
                text = packet._fetch_text(c, r, fetcher).strip()
            except (scout_fetch.FetchError, OSError):
                text = ""
            if not text:        # nothing to ground it in: the model would invent
                return ("Couldn't get the posting text; type it instead.",
                        f"/today/job/{item_id}/posting" if r["url"] else "", "Open posting")
        head = f"{r['org'] or ''}: {r['title'] or ''}\n\n"
        known = picked.get(item_id)
        if known and known[0] == text:
            reply, turn = known[1], known[2] + 1
        else:
            prompt = (ROOT / "prompts" / "why_autofill.txt").read_text(encoding="utf-8")
            turn = 1 if again else 0
            try:
                ask = chat_fn or (lambda m: llm.chat(m, timeout=300))     # can take a minute on a busy Intel laptop
                reply = ask([{"role": "system", "content": prompt},
                             {"role": "user", "content": head + coverletter.focus(text)}])
            except (httpx.HTTPError, llm.LLMUnavailable, OSError):
                return "Auto-fill needs the local model (Ollama) running; type it instead.", "", ""
        try:
            why = coverletter.auto_why(head + text, reply, org=r["org"] or "your organization", turn=turn)
            if not why and not (known and known[0] == text):       # unusable: ask once more, saying what was wrong
                reply = ask([{"role": "system", "content": prompt}, {"role": "user", "content": head + coverletter.focus(text)},
                             {"role": "assistant", "content": reply},
                             {"role": "user", "content": "Write both lines again, DETAIL: and HELP:, each under 18 words, from the posting. "
                                                         "Do not use the words I, we, you, candidate or applicant."}])
                why = coverletter.auto_why(head + text, reply, org=r["org"] or "your organization", turn=turn)
        except (httpx.HTTPError, llm.LLMUnavailable):
            return "Auto-fill needs the local model (Ollama) running; type it instead.", "", ""
        except (FactBankError, tailor.TailorError, coverletter.CoverError, OSError) as e:
            return f"Couldn't use your approved facts: {e}", "", ""
        if not why:
            return "The local model gave no suggestion; type it instead.", "", ""
        picked[item_id] = [text, reply, turn]
        only = " AND status = 'shown' AND COALESCE(why, '') = ''" if ahead else ""
        c.execute(f"UPDATE rundown_items SET why = ?, why_source = 'llm' WHERE id = ?{only}", (why, item_id))
        c.commit()
        return None

    writing = {"n": 0, "again": False, "after": 0.0, "lock": threading.Lock()}   # is a _write_ahead run on; run once more after it; when opening Today may start one
    waiting: set = set()        # rows whose empty Why box is being written now
    unwritten: dict = {}        # row -> why its box could not be written ahead (e.g. the posting can't be read)
    preparing: set = set()      # rows the app is about to make ready by itself (shown on Today as such)

    def _by_itself(c, item_id: int) -> bool:
        """May this job be made ready without a click (owner decision 2026-12-31: every job, she edits after)?
        Not one outside summer, which she will probably skip."""
        from ..agents.scout_profile import load_profile
        from ..config import settings
        try:
            it = next(iter([x for x in rundown.items(c, _day())["decide"] if x.id == item_id]), None)
            return it is not None and not any(w.startswith("Not summer") for w in rundown.warnings_for(
                c, it, load_profile(), settings.get("scout", {})))
        except Exception:                            # noqa: BLE001 - e.g. a broken profile: she decides
            return False

    def _write_ahead():
        """Write the empty Why boxes one by one and go straight on to CV + letter, so she only checks, changes and
        submits."""
        with writing["lock"]:
            ids = _boxes()
            if writing["n"]:                    # one run at a time: the one that is on takes the new rows too
                writing["again"] = True
                return
            writing["n"] = 1

        def run():
            c = db.connect(db_path)
            todo = ids
            try:
                while True:
                    _write_boxes(c, todo)
                    with writing["lock"]:
                        if not writing["again"]:
                            writing["n"] = 0
                            return
                        writing["again"] = False
                        todo = _boxes()
            finally:
                with writing["lock"]:
                    preparing.clear()
                    waiting.clear()
                    writing.update(n=0, again=False, after=time.monotonic() + 120)
                c.close()
        t = threading.Thread(target=run, daemon=True)
        threads.append(t)
        t.start()

    def _boxes() -> list[int]:
        """The undecided rows to write or make now; their empty boxes are marked as waiting."""
        c = conn()
        try:
            rows = c.execute("SELECT i.id, i.why FROM rundown_items i "
                             "WHERE i.status = 'shown' AND (COALESCE(i.why, '') = '' OR i.why_source = 'llm') ORDER BY i.id").fetchall()
        finally:
            c.close()
        for r in rows:
            unwritten.pop(r["id"], None)
            if not r["why"]:
                waiting.add(r["id"])
        return [r["id"] for r in rows]

    def _write_boxes(c, ids: list[int]):
        down = 0                                # times in a row the model did not answer
        auto = {i for i in ids if _by_itself(c, i)}
        preparing.update(auto)
        for i in sorted(ids, key=lambda i: (i not in auto, i)):
            with model_lock:
                problem = _write_why(c, i, ahead=True)
            no_model = bool(problem) and "(Ollama)" in problem[0]
            if problem and not no_model:
                unwritten[i] = problem[0]
            if i in auto:
                r = c.execute("SELECT why, why_source FROM rundown_items WHERE id = ?", (i,)).fetchone()
                if r["why"] and not problem:
                    _start(c, i, r["why"], r["why_source"], only_new=True)
                preparing.discard(i)
            waiting.discard(i)
            # One slow answer (the laptop just woke up) must not leave the other boxes empty; two = no model.
            down = down + 1 if no_model else 0
            if down == 2:
                break
            time.sleep(0.2)                     # let a waiting Auto-fill click go first
        preparing.difference_update(ids)
        waiting.difference_update(ids)

    @app.post("/today/job/{item_id}/autofill")
    def job_autofill(item_id: int, again: str = Form("")):
        c = conn()
        try:
            with model_lock:
                problem = _write_why(c, item_id, again=bool(again))
        finally:
            c.close()
        return _go("/today", f"job-{item_id}", *(problem or ()))

    @app.post("/today/job/{item_id}/retry")
    def job_retry(item_id: int):
        c = conn()
        try:
            r = c.execute("SELECT why, why_source FROM rundown_items WHERE id = ?", (item_id,)).fetchone()
            if r:
                _start(c, item_id, r["why"] or "", r["why_source"])
        finally:
            c.close()
        return _jobs_back()

    @app.post("/today/job/{item_id}/skip")
    def job_skip(item_id: int):
        c = conn()
        try:
            rundown.skip(c, item_id, _day())
        finally:
            c.close()
        return _jobs_back()

    @app.post("/today/job/{item_id}/applied")
    def job_applied(item_id: int, dive: str = Form("")):
        c = conn()
        try:
            row = c.execute("SELECT list FROM rundown_items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                return _jobs_back("No such job.", "/today#step-3", "Back to jobs")
            opp_id = rundown.applied(c, item_id, _day(), dive=bool(dive))
            if not dive:
                return _jobs_back()
            res, out = _dive(c, opp_id)
        finally:
            c.close()
        # Every message links onward. Without a pick, the job page carries the suggestions or the Google backup links.
        if out and out[0] == "suggest":
            return _jobs_back(f"Marked applied. Suggested people at {out[1]}: pick one",
                              f"/jobs/{opp_id}", "Choose a person")
        if res.pick_id:
            return _jobs_back(f"Marked applied. {res.reason}", "/today#step-4", "Open Today")
        why = f"{res.reason}. {out[1]}" if out and out[0] == "error" else (
            f"{res.reason}; the search found nobody either" if out else res.reason)
        return _jobs_back(f"Marked applied. {why}",
                          f"/jobs/{opp_id}?" + urlencode({"link": list(res.links)}, doseq=True), "Find people myself")

    @app.post("/today/job/{item_id}/right-company")
    def job_right_company(item_id: int):
        """She confirms the company name the posting spells differently. Clears only that warning, then the CV and
        letter are reviewed again, so any other problem still blocks."""
        from ..agents import packet, reviewer
        here = f"job-{item_id}"
        c = conn()
        try:
            r = c.execute("SELECT status, packet_name FROM rundown_items WHERE id = ?", (item_id,)).fetchone()
            if not r or r["status"] != "needs_you" or not r["packet_name"]:
                return _go("/today", here)
            try:
                reviewer.confirm_org(c, packet.out_dirs()[1] / f"{r['packet_name']}.docx")
                problems = packet.open_problems(reviewer.review_packet(c, r["packet_name"]))
            except reviewer.ReviewError as e:
                return _go("/today", here, f"Nothing changed: {e}.")
            except Exception as e:      # noqa: BLE001 - the row stays "needs you"
                return _go("/today", here, f"The review couldn't run ({type(e).__name__}); try again.")
            # Only the packet that was just reviewed: a Remake started meanwhile keeps its own result.
            c.execute("UPDATE rundown_items SET status = ?, error = ? "
                      "WHERE id = ? AND status = 'needs_you' AND packet_name = ?",
                      ("needs_you" if problems else "ready", " ".join(problems) or None, item_id, r["packet_name"]))
            c.commit()
        finally:
            c.close()
        return _go("/today", here)

    @app.get("/today/job/{item_id}/posting")
    def job_posting(item_id: int):
        """Open a job's posting: a redirect to the link stored for it (message links stay on this site)."""
        from fastapi import HTTPException
        c = conn()
        try:
            r = c.execute("SELECT o.url FROM rundown_items i JOIN opportunities o ON o.id = i.opportunity_id "
                          "WHERE i.id = ?", (item_id,)).fetchone()
        finally:
            c.close()
        url = (r["url"] or "").strip() if r else ""
        if not url.lower().startswith(("https://", "http://")):
            raise HTTPException(404)
        return RedirectResponse(url, status_code=303)

    FORMS_AT_ONCE = 5
    own_chrome: dict = {}       # rundown item -> its tab in the owner's own Chrome: {'open', 'filling'} | {'error'}
    ext_seen: dict = {}         # {'yes': True} once the Chrome extension has asked something
    outdated: set = set()       # rows whose open form holds the letter from before her last change
    OLD_LETTER = "You changed the Why: the form open in Chrome has the old letter. Close that tab, then fill in the form again."
    form_state: dict = {}       # rundown item -> what happened to its form: {'busy'} | {'filled', 'left', 'open'} | {'error'}

    @app.get("/answers")
    def answers_page(request: Request, msg: str = "", next: str = "", nextlabel: str = ""):
        from ..agents import formfill
        return _page(request, "answers.html", "answers", msg, next, nextlabel,
                     {"questions": formfill.questions(), "answers": formfill.load_answers(),
                      "learned": formfill.load_learned(), "prefer_not": formfill.PREFER_NOT})

    @app.post("/answers")
    async def answers_save(request: Request):
        from ..agents import formfill
        form = await request.form()
        formfill.save_answers({k: "; ".join(str(v) for v in form.getlist(k) if v) for k in form if k not in ("question", "learned")})
        pairs = dict(zip(map(str, form.getlist("question")), map(str, form.getlist("learned"))))
        if pairs:
            formfill.learn(pairs, forget=True)
        return _go("/answers", msg="Saved.", next_href="/today#step-3", next_label="Back to the jobs")

    def _form_job(c, item_id: int, answers: dict, by_app: bool = True) -> dict | tuple:
        """What open_and_fill needs for this row, or the message (as _go arguments) saying why its form stays shut.
        by_app=False: for the Chrome extension, which works on other sites."""
        from ..agents import coverletter, formfill, formrules, packet, reviewer
        r = c.execute("SELECT i.status, i.packet_name, i.why, o.id AS opp, o.url, o.posting_text, g.name AS org FROM rundown_items i "
                      "JOIN opportunities o ON o.id = i.opportunity_id LEFT JOIN organizations g ON g.id = o.org_id "
                      "WHERE i.id = ?", (item_id,)).fetchone()
        if not r or r["status"] != "ready" or not r["packet_name"]:
            return ("The CV and letter must pass the review first.",)
        files = {k: d / f"{r['packet_name']}.docx" for k, d in zip(("cv", "letter"), packet.out_dirs())}
        if any(reviewer.current_status(c, p) not in ("pass", "pass_with_ok") for p in files.values()):
            return ("The CV or letter changed since its review, so I didn't open the form.",)
        transcript = formfill.transcript_path()
        files |= {"transcript": transcript} if transcript.exists() else {}
        if by_app and not formfill.site(r["url"]):
            return ("I can only fill in Greenhouse and Ashby forms.",)
        if not answers:
            return ("Type your answers first.", "/answers", "Open Answers")
        why = (r["why"] or "").strip()
        try:
            project = coverletter.project_story(r["posting_text"] or "", why)
        except Exception:                            # noqa: BLE001 - e.g. a broken fact bank: that box stays hers
            project = ""
        return {"url": r["url"], "files": files, "why": why, "answers": formfill.for_job(answers, r["posting_text"], formrules.about_job(c, r["opp"])), "project": project, "org": r["org"] or "",
                "write": lambda f: _write_box(f, r["org"] or "", r["posting_text"] or ""),
                "report": lambda res: _form_result(item_id, res)}

    def _write_box(f: dict, org: str, posting: str) -> str:
        """An answer for a box nothing fits, from her approved facts (LOCAL model only), and kept for next time."""
        import httpx
        from .. import llm
        from ..agents import formfill, formwrite
        from ..config import settings
        if f["kind"] in ("yesno", "choice", "combo", "menu"):
            return formwrite.experience(f["label"])
        host = urlparse(settings.get("llm", {}).get("base_url", "http://localhost:11434/v1")).hostname
        if host not in ("localhost", "127.0.0.1") or not formwrite.writable(f):
            return ""
        try:
            with model_lock:
                text, general = formwrite.write(f["label"], f.get("hint") or "", org=org, posting=posting, room=int(f.get("max") or 0),
                                                short=f["kind"] == "text", ask=chat_fn or (lambda m: llm.chat(m, timeout=300)))
        except (httpx.HTTPError, llm.LLMUnavailable):
            return ""
        if text:
            formfill.remember(f["label"], f["kind"], text, org, general)
        return text

    ext_boxes: dict = {}        # (company, question) -> "writing", or "no" when nothing could be written

    def _write_for_ext(fields: list[dict], org: str, posting: str) -> list[int]:
        """The extension can't wait for the model: these boxes are written in the background, and it asks again for the
        ones (their numbers) that are still being written."""
        from ..agents import formwrite
        todo = [f for f in fields if formwrite.writable(f) and (org, f["label"]) not in ext_boxes]
        ext_boxes.update({(org, f["label"]): "writing" for f in todo})
        waiting_for = [f["i"] for f in fields if ext_boxes.get((org, f["label"])) == "writing"]     # before any is finished

        def run():
            for f in todo:
                text = ""
                try:
                    text = _write_box(f, org, posting)
                finally:
                    if text:
                        ext_boxes.pop((org, f["label"]))
                    else:
                        ext_boxes[(org, f["label"])] = "no"
        if todo:
            t = threading.Thread(target=run, daemon=True)
            threads.append(t)
            t.start()
        return waiting_for

    def _ext_job(c, url: str):
        """(row, _form_job result) of the ready job whose application is open in the owner's Chrome, or (None, None)."""
        from ..agents import extension, formfill
        rows = [r for r in c.execute("SELECT i.id, o.id AS opp, o.url, o.title, o.posting_text, g.name AS org FROM rundown_items i "
                                     "JOIN opportunities o ON o.id = i.opportunity_id LEFT JOIN organizations g ON g.id = o.org_id "
                                     "WHERE i.status = 'ready'") if extension.same_job(r["url"], url)]
        return (rows[0], _form_job(c, rows[0]["id"], formfill.load_answers(), by_app=False)) if len(rows) == 1 else (None, None)

    @app.post("/ext/answers")
    def ext_answers(body: dict = Body(...)):
        """The Chrome extension's questions -> an answer or null for each. She presses Next and Submit herself."""
        from ..agents import extension, formfill, formrules, formwrite
        fields = formrules.surname([f for f in body.get("fields") or [] if isinstance(f, dict)][:300])
        c = conn()
        try:
            row, job = _ext_job(c, str(body.get("url") or ""))
            about = formrules.about_job(c, row["opp"]) if row else None
        finally:
            c.close()
        ext_seen["yes"] = True
        if row:
            own_chrome[row["id"]] = {"open": True, "filling": True}
        name = f"{row['title']} · {row['org']}" if row else ""
        rule = formfill.ai_rule(row["posting_text"] if row else "") or formfill.ai_rule(str(body.get("text") or ""))
        note = "" if isinstance(job, dict) else job[0] if job else \
            "This job isn't ready on Today, so I only use your saved answers (no Why, CV or letter)."
        if rule:
            note = f"Check everything: this job asks applicants not to use AI (\u201c{rule}\u201d). {note}".strip()
        job = job if isinstance(job, dict) else {}
        answers, learned = formfill.for_job(formfill.load_answers(), row["posting_text"] if row else "", about), formfill.load_learned()
        out = [extension.reply(f, answers, learned=learned, why=job.get("why", ""), project=job.get("project", ""),
                               org=job.get("org", ""), code_apart=extension.code_apart(fields)) for f in fields]
        for i, f in enumerate(fields):               # "Do you have experience with Docker?": yes when an approved fact says so
            if not out[i] and f.get("kind") in ("menu", "choice") and (yes := formwrite.experience(str(f.get("label") or ""))):
                out[i] = extension.reply(f, {}, learned={formfill._ask(f["label"]): yes}, why="", project="", org="")
        have = job.get("files", {})
        writing = _write_for_ext([{**f, "i": i} for i, (f, a) in enumerate(zip(fields, out)) if not a and f.get("label")],
                                 job["org"], row["posting_text"] or "") if job else []
        if writing:
            note = f"{note} Still writing {len(writing)}, about half a minute each.".strip()
        return {"writing": writing, "job": name, "note": note, "answers": [None if a and "file" in a and a["file"] not in have else a for a in out]}

    applying: dict = {}         # opportunity -> what "Apply" is doing now, or why it stopped

    def _find_jobs(c, url: str) -> list:
        """The saved job of this posting's page, with its copies (two lists can link to it differently); one that was on
        Today comes first. The page's own form counts as the posting."""
        from ..agents import scout_fetch
        page = re.sub(r"/(application|apply)$", "", scout_fetch.normalize_url(url))
        ats, key = scout_fetch.detect_ats(url) or (None, {})
        find = lambda where, *a: c.execute(f"SELECT id, status, url FROM opportunities WHERE {where} ORDER BY id NOT IN "
                                           "(SELECT opportunity_id FROM rundown_items), id", a).fetchall()
        if key.get("id"):
            if rows := find("ats = ? AND external_id = ?", ats, key["id"]):
                return rows
        if m := re.match(r"https://(jobs\.smartrecruiters\.com)/[^/]+/(\d+)", page, re.I):     # some links have the title behind the number
            return find("url LIKE ? OR url LIKE ? OR url LIKE ?", *(f"https://{m[1]}/%/{m[2]}{end}" for end in ("", "-%", "?%")))
        from ..agents import extension
        if extension._site(page) == "amazon.jobs" and (n := extension.amazon_id(page)):       # its links have several forms
            return [x for x in find("url LIKE ?", f"%amazon%/{n}%") if extension.same_job(x["url"], page)]
        rows = find("source_url = ? OR url = ?", page, page)
        if rows or not key.get("id"):
            return rows
        # Saved from a list, with other things in its link ("?embed=true").
        return [x for x in find("url LIKE ?", f"%{key['id']}%") if scout_fetch.detect_ats(x["url"]) == (ats, key)]

    def _find_job(c, url: str):
        return next(iter(_find_jobs(c, url)), None)

    def _apply_state(c, opp_id: int) -> dict:
        """What the Apply button shows for this job: {state, text, button}."""
        r = c.execute("SELECT o.status, o.url, i.id AS item, i.status AS made, i.error, (SELECT max(at) FROM events WHERE opportunity_id = o.id "
                      "AND type = 'applied') AS at FROM opportunities o LEFT JOIN rundown_items i ON i.opportunity_id = o.id WHERE o.id = ?", (opp_id,)).fetchone()
        now = applying.get(opp_id)
        if r["at"] or r["made"] == "applied":
            return {"state": "applied", "text": f"\u2713 Applied{' on ' + r['at'][:10] if r['at'] else ''}. It is in your tracker."}
        if now and now["busy"]:
            return {"state": "working", "text": now["text"]}
        if r["made"] == "skipped":
            return {"state": "skipped", "text": "Not interested: the app won't show this job again.", "button": "Apply after all"}
        form = form_state.get(r["item"], {})
        if form.get("busy"):
            return {"state": "working", "text": "Filling in the form in a new Chrome window\u2026"}
        if form.get("open"):
            return {"state": "open", "text": "The form is filled in, in the other Chrome window: check it and press Submit. The tracker then says applied."
                    + (f" Check first: {now['check']}." if now and now.get("check") else "")}
        from ..agents import extension
        if r["made"] == "ready" and extension.works_on(r["url"]):
            return {"state": "ready", "text": "CV and letter are ready. The extension fills in the form, you press Submit.", "button": "Open the form", "form": True, "no": True}
        if r["made"] == "ready" and (site := extension.by_hand(r["url"])):
            return {"state": "ready", "no": True, "text": f"CV and letter are ready on Today, with your answers to copy. {site} wants you to sign in, so fill in "
                    "this form yourself: press Apply on this page. Then press \u201cI applied on their site\u201d on Today."}
        if now and now["text"]:
            return {"state": "stopped", "text": now["text"], "button": "Apply", "no": True}
        if r["made"] == "making":
            return {"state": "working", "text": "Writing your CV and letter\u2026"}
        if r["made"] in ("needs_you", "failed"):
            return {"state": "stopped", "text": f"Needs you on Today: {r['error'] or 'the CV or letter is not ready'}", "button": "Apply", "no": True}
        return {"state": "new", "text": "", "button": "Apply", "no": True}

    def _apply(opp_id: int):
        """One click: on Today, Why, CV and letter, then the form opens filled in. She presses Submit (rule 1: the forms run
        a bot check). The job becomes "applied" when the site confirms it."""
        from ..agents import extension, formfill, packet, scout_fetch
        from ..agents.scout_profile import load_profile
        from ..config import settings
        with applying_lock:
            if applying.get(opp_id, {}).get("busy"):
                return
            applying[opp_id] = {"busy": True, "text": "Writing your CV and letter\u2026 about a minute or two."}

        def go(c) -> str:
            """Returns why it stopped, or "" when the form is open."""
            o = c.execute("SELECT * FROM opportunities WHERE id = ?", (opp_id,)).fetchone()
            if not (o["posting_text"] or "").strip():
                try:
                    packet._fetch_text(c, o, fetcher or scout_fetch.Fetcher())
                except (scout_fetch.FetchError, OSError):
                    return "I couldn't read this posting, so there is no CV and letter for it."
            item = rundown.add(c, opp_id, _day())
            try:
                it = next(x for k in rundown.items(c, _day()).values() for x in k if x.id == item)
                applying[opp_id]["check"] = "; ".join(rundown.warnings_for(c, it, load_profile(), settings.get("scout", {})))
            except Exception:                        # noqa: BLE001 - e.g. a broken profile: Today shows its own warnings
                pass
            row = lambda: c.execute("SELECT status, why, why_source, error FROM rundown_items WHERE id = ?", (item,)).fetchone()
            if row()["status"] in ("shown", "failed") or (row()["status"] == "needs_you" and not row()["why"]):
                if not row()["why"]:
                    with model_lock:
                        problem = _write_why(c, item)
                    if problem:
                        return problem[0]
                _start(c, item, row()["why"], row()["why_source"])
            for _ in range(20 * 60):                 # at most twenty minutes
                if row()["status"] != "making":
                    break
                time.sleep(1)
            if row()["status"] != "ready":
                return f"Needs you on Today: {row()['error'] or 'the CV or letter is not ready'}"
            if not formfill.site(o["url"]):
                return ("CV and letter are ready. Open the form on this page: the extension fills it in, you press Submit."
                        if extension.works_on(o["url"]) else "CV and letter are ready on Today. The app can't fill in this site's form.")
            answers = formfill.load_answers()
            job = _form_job(c, item, answers)
            if isinstance(job, tuple):
                return job[0]
            if not (form_state.get(item, {}).get("busy") or form_state.get(item, {}).get("open")):
                _open_forms({item: job}, answers)
            return ""

        def run():
            text = "Something went wrong; look at the job on Today."
            c = db.connect(db_path)
            try:
                text = go(c)
            finally:
                c.close()
                applying[opp_id] = {**applying[opp_id], "busy": False, "text": text}
        t = threading.Thread(target=run, daemon=True)
        threads.append(t)
        t.start()

    applying_lock = threading.Lock()

    @app.post("/jobs/{opp_id}/apply")
    def job_apply(opp_id: int):
        from fastapi import HTTPException
        c = conn()
        try:
            if not c.execute("SELECT 1 FROM opportunities WHERE id = ?", (opp_id,)).fetchone():
                raise HTTPException(404)
            if _apply_state(c, opp_id)["state"] in ("applied", "open"):
                return _go(f"/jobs/{opp_id}")
        finally:
            c.close()
        _apply(opp_id)
        return _go(f"/jobs/{opp_id}")

    @app.post("/ext/job")
    def ext_job(body: dict = Body(...)):
        """What the Apply button on this posting shows."""
        c = conn()
        try:
            r = _find_job(c, str(body.get("url") or ""))
            return _apply_state(c, r["id"]) if r else {"state": "new", "text": "", "button": "Apply", "no": True}
        finally:
            c.close()

    @app.post("/ext/apply")
    def ext_apply(body: dict = Body(...)):
        """She pressed Apply on a posting: save the job when it is new, then _apply."""
        c = conn()
        try:
            r = _find_or_save(c, str(body.get("url") or ""))
            if "state" in r:
                return r
            if _apply_state(c, r["id"])["state"] not in ("applied", "open"):
                _apply(r["id"])
            return _apply_state(c, r["id"])
        finally:
            c.close()

    @app.post("/ext/skip")
    def ext_skip(body: dict = Body(...)):
        """She pressed Not interested on a posting: saved too, so that no later run brings it back."""
        c = conn()
        try:
            r = _find_or_save(c, str(body.get("url") or ""))
            if "state" in r:
                return r
            if _apply_state(c, r["id"])["state"] not in ("applied", "working", "open"):
                for i in {r["id"], *(x["id"] for x in _find_jobs(c, str(body.get("url") or "")) if x["status"] != "applied")}:
                    rundown.skip(c, rundown.add(c, i, _day()), _day())
            return _apply_state(c, r["id"])
        finally:
            c.close()

    def _find_or_save(c, url: str) -> dict:
        """{"id"} of this posting's job, saved now when it is new; or what the button shows when that fails."""
        from ..agents import extension, scout, scout_fetch
        from ..config import ROOT, settings
        stop = lambda text: {"state": "stopped", "text": text, "button": "Apply", "no": True}
        r = _find_job(c, url)
        if not r:
            if not (scout_fetch.detect_ats(url) or extension.works_on(url) or extension.by_hand(url)):
                return stop("The app doesn't know this job site.")
            try:
                p = scout_fetch.fetch_posting(re.sub(r"/(application|apply)/?$", "", url.split("?")[0]) if not re.search(r"gh_jid=", url) else url,
                                              fetcher or scout_fetch.Fetcher())
            except (scout_fetch.FetchError, OSError):
                return stop("I couldn't read this posting. It may be closed.")
            if not (p.org and p.title):
                return stop("I couldn't read the company or the job title here.")
            r = {"id": scout.save_posting(c, p, postings_dir=Path(
                postings_dir or ROOT / settings.get("scout", {}).get("postings_dir", "data/postings"))).id}
        return {"id": r["id"]}

    @app.post("/ext/submitted")
    def ext_submitted(body: dict = Body(...)):
        """She pressed Submit in her own Chrome and the page now says the application was received."""
        from ..agents import formfill
        c = conn()
        try:
            row, _ = _ext_job(c, str(body.get("url") or ""))
            if not row or not formfill._RECEIVED.search(str(body.get("text") or "")):
                return {"applied": False}
            rundown.applied(c, row["id"], _day(), dive=False)
            return {"applied": True}
        finally:
            c.close()

    @app.post("/ext/typed")
    def ext_typed(body: dict = Body(...)):
        """What she typed or changed on a page of a form in her own Chrome, sent when she presses Next or Submit."""
        from ..agents import formfill
        c = conn()
        try:
            row, _ = _ext_job(c, str(body.get("url") or ""))
        finally:
            c.close()
        kept = formfill.to_keep([f for f in body.get("fields") or [] if isinstance(f, dict)][:300], formfill.load_answers(), (row["org"] if row else "") or "")
        if kept:
            formfill.learn(kept)
        return {"kept": len(kept)}

    @app.post("/ext/version")
    def ext_version():
        """The extension's version on disk: when it is newer than the loaded one, the extension loads it by itself."""
        import json
        from ..config import ROOT
        ext_seen["yes"] = True
        return {"version": json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))["version"]}

    @app.post("/ext/file")
    def ext_file(body: dict = Body(...)):
        """The reviewed CV or letter of the job on the open page."""
        from fastapi import HTTPException
        c = conn()
        try:
            _, job = _ext_job(c, str(body.get("url") or ""))
        finally:
            c.close()
        path = job["files"].get(body.get("which")) if isinstance(job, dict) else None
        if not path:
            raise HTTPException(404)
        path = (to_pdf and path.suffix == ".docx" and to_pdf(path)) or path
        return FileResponse(path, filename=path.name)

    def _form_result(item_id: int, res: dict):
        """What the form window says about this row. Submitted (by her, confirmed by the site) = applied."""
        if res.get("typed"):                         # her own answers: use them again for the same question
            from ..agents import formfill
            formfill.learn(res["typed"])
            if not res.get("submitted"):
                return
        if res.get("submitted"):
            c = conn()
            try:
                rundown.applied(c, item_id, _day(), dive=False)
            finally:
                c.close()
            res = form_state.get(item_id, {})
            form_state[item_id] = {**res, "open": False}
        else:
            form_state[item_id] = {"error": OLD_LETTER} if item_id in outdated else {**res, "open": "error" not in res}

    def _open_forms(jobs: dict, answers: dict, more=None):
        """Fill in these rows' forms ({row id: job}) in one Chrome window, in the background (rule 1): she checks each
        and presses Submit herself."""
        from ..agents import formfill
        for i in jobs:
            outdated.discard(i)
            form_state[i] = {"busy": True}

        def with_pdf(j: dict) -> dict:
            return {**j, "files": {k: (to_pdf and p.suffix == ".docx" and to_pdf(p)) or p for k, p in j["files"].items()}}

        def next_one() -> dict | None:
            j = more() if more else None
            return with_pdf(j) if j else None

        def run():
            error = None
            try:
                (form_opener or formfill.open_and_fill)([with_pdf(j) for j in jobs.values()], answers, next_one)
            except formfill.FormError as e:
                error = str(e)
            except Exception as e:      # noqa: BLE001 - never leave a row saying "filling in"
                error = f"Something went wrong ({type(e).__name__}); fill it in yourself."
            for i in list(jobs):        # the window is closed now
                if form_state[i].get("busy"):
                    form_state[i] = {"error": error or "The window was closed before this form was filled in."}
                form_state[i]["open"] = False
        t = threading.Thread(target=run, daemon=True)
        threads.append(t)
        t.start()

    def _forms_to_open(jobs, cant: dict) -> list[int]:
        """Ready rows with a form the app can fill that is not open in Chrome already, without a "Check first"."""
        from ..agents import formfill
        return [it.id for it in jobs["submit"] if it.status == "ready" and formfill.site(it.url) and not cant.get(it.id)
                and not (form_state.get(it.id, {}).get("busy") or form_state.get(it.id, {}).get("open"))]

    @app.post("/today/job/{item_id}/fill")
    def job_fill(item_id: int):
        """Fill in one job's application form. She checks it and presses Submit herself."""
        from ..agents import formfill
        answers = formfill.load_answers()
        c = conn()
        try:
            job = _form_job(c, item_id, answers)
        finally:
            c.close()
        if isinstance(job, tuple):
            return _go("/today", f"job-{item_id}", *job)
        if not form_state.get(item_id, {}).get("busy"):
            _open_forms({item_id: job}, answers)
        return _go("/today", f"job-{item_id}")

    @app.post("/today/fill-all")
    def job_fill_all():
        """Apply to all: the next FORMS_AT_ONCE forms the app fills in, and as many in her own Chrome for the extension.
        Still one Submit click per job, by her."""
        from ..agents import formfill
        n, why_not = _open_next()
        c = conn()
        try:
            rows = rundown.items(c, _day())
            answers = formfill.load_answers()
            mine = {it.id: (it.url, _form_job(c, it.id, answers, by_app=False))
                    for it in _tabs_to_open(rows, _job_warnings(c, rows))[:FORMS_AT_ONCE]}
        finally:
            c.close()
        for i, (url, job) in mine.items():
            if isinstance(job, tuple):
                own_chrome[i] = {"error": job[0]}
                continue
            try:
                (open_tab or _open_tab)(url)
                own_chrome[i] = {"open": True}
                n += 1
            except OSError:
                own_chrome[i] = {"error": "Couldn't open Google Chrome."}
        return _go("/today", "step-3", *(() if n else why_not))

    def _tabs_to_open(jobs, cant: dict) -> list:
        """Ready rows whose form the Chrome extension fills in, not opened yet, without a "Check first"."""
        from ..agents import extension
        return [it for it in jobs["submit"] if it.status == "ready" and extension.works_on(it.url) and it.url.startswith("https://")
                and not cant.get(it.id) and not own_chrome.get(it.id, {}).get("open")]

    def _apply_all(jobs, cant: dict) -> dict:
        """What the "Apply to all" panel shows: the button's numbers and one line per job."""
        from ..agents import extension, formfill
        from ..config import ROOT
        rows = []
        for it in jobs["submit"]:
            form, tab, again = form_state.get(it.id, {}), own_chrome.get(it.id, {}), None
            if it.status != "ready":
                state, text = "first", "Needs you first: " + re.sub(r"^(.+) \1$", r"\1", it.error or "look at the job below")
            elif form.get("busy"):
                state, text = "busy", "Filling in the form\u2026"
            elif form.get("open"):
                left, empty = len(form.get("must", form.get("left") or [])), len(form.get("left") or [])
                state, text = "check", f"Filled in, {left} left for you (orange). Check it and press Submit." if left else \
                    "Filled in. " + (f"{empty} empty, not marked as required. " if empty else "") + "Check it and press Submit."
            elif tab.get("open"):
                state, again = "check", it.url
                text = "The extension is filling it in, in your Chrome. Check each page." if tab.get("filling") else \
                    "Open in your Chrome: press Apply there, sign in if it asks."
            elif cant.get(it.id):
                w = cant[it.id][0]
                state, text = "first", f"Probably skip: {w}" if w.startswith("Not summer") else f"Check first: {w}"
            elif form.get("error") or tab.get("error"):
                state, text = "first", form.get("error") or tab["error"]
            elif "filled" in form:
                state, text = "ready", "You closed this form before sending it."
            elif formfill.site(it.url):
                state, text = "ready", "Ready. Opens filled in, in a new window."
            elif extension.works_on(it.url):
                state, text = "ready", "Ready. Opens in your Chrome."
            else:
                state, text = "first", "The app can't fill in this site: use \u201cAnswers to copy\u201d below."
            rows.append({"id": it.id, "title": it.title, "org": it.org, "state": state, "text": text, "again": again})
        rows.sort(key=lambda r: ("busy", "check", "ready", "first").index(r["state"]))
        a, b = len(_forms_to_open(jobs, cant)), len(_tabs_to_open(jobs, cant))
        started = any(r["state"] in ("busy", "check") for r in rows)
        no_ext = not ext_seen and any(it.status == "ready" and extension.works_on(it.url) for it in jobs["submit"])
        return {"rows": rows, "applied": sum(it.status == "applied" for it in jobs["done"]), "total": a + b, "n": min(a, FORMS_AT_ONCE) + min(b, FORMS_AT_ONCE),
                "started": started, "live": started or no_ext, "no_extension": no_ext, "folder": str(ROOT / "extension")}

    @app.get("/today/apply-all")
    def apply_all_panel(request: Request):
        """The panel alone: Today's script puts it in place while forms are open."""
        c = conn()
        try:
            jobs = rundown.items(c, _day())
            cant = _job_warnings(c, jobs)
        finally:
            c.close()
        return TEMPLATES.TemplateResponse(request, "_apply_all.html", {"all": _apply_all(jobs, cant)})

    def _open_next(only: list | None = None) -> tuple[int, tuple]:
        """Open the next ready forms (only: of these rows): (how many, the message when there are none). Each one she
        submits makes room for the next."""
        from ..agents import formfill
        answers = formfill.load_answers()

        def ready() -> dict:
            c = conn()
            try:
                rows = rundown.items(c, _day())
                return {i: _form_job(c, i, answers) for i in _forms_to_open(rows, _job_warnings(c, rows)) if only is None or i in only}
            finally:
                c.close()
        jobs = ready()
        ok = {i: j for i, j in jobs.items() if isinstance(j, dict)}
        for i in jobs.keys() - ok.keys():
            form_state[i] = {"error": jobs[i][0]}
        if not ok:
            return 0, next(iter(jobs.values()), ("No forms to open.",))
        batch = dict(list(ok.items())[:FORMS_AT_ONCE])

        def more() -> dict | None:
            for i, j in ready().items():
                if isinstance(j, dict) and i not in batch:
                    outdated.discard(i)
                    batch[i] = j                    # _open_forms tidies up every row in batch when the window closes
                    form_state[i] = {"busy": True}
                    return j
            return None
        _open_forms(batch, answers, more)
        return len(batch), ()

    five = {"busy": False, "lock": threading.Lock()}      # "5 more jobs" is on

    @app.post("/today/more")
    def today_more():
        """5 more jobs: found, Why + CV + letter made, forms opened filled in. She checks each and presses Submit
        (rule 1: these forms run a bot check, so the app never submits them)."""
        with five["lock"]:
            if five["busy"]:
                return _go("/today", "step-3", "Already on it: the 5 jobs are being made.")
            five["busy"] = True
        ids: list = []
        try:
            c = conn()
            try:
                from ..agents import packet, scout_fetch
                from ..agents.scout_profile import load_profile
                from ..config import settings
                web = fetcher or scout_fetch.Fetcher()
                ids = (more_jobs or (lambda c, day, n: rundown.more(
                    c, day, load_profile(), settings.get("scout", {}), n,
                    fetch=lambda conn_, opp: packet._fetch_text(conn_, opp, web))))(c, _day(), 5)
            finally:
                c.close()
        except Exception as e:                       # noqa: BLE001 - YAML, sqlite, ranking errors
            return _go("/today", "step-3", f"Couldn't look for more jobs ({type(e).__name__}).")
        finally:
            five["busy"] = bool(ids)
        if not ids:
            return _go("/today", "step-3", "Found no more jobs whose form the app can fill in. New ones come in every morning.")
        _write_ahead()

        def run():
            try:
                c = db.connect(db_path)
                try:
                    marks = ",".join("?" * len(ids))
                    for _ in range(20 * 60):         # at most twenty minutes
                        if not writing["n"] and not c.execute(
                                f"SELECT 1 FROM rundown_items WHERE status = 'making' AND id IN ({marks})", ids).fetchone():
                            break
                        time.sleep(1)
                finally:
                    c.close()
                # One window at a time: an open one takes the next ready form after each Submit.
                n = 0 if any(s.get("busy") or s.get("open") for s in form_state.values()) else _open_next(ids)[0]
                (notify or _notify)(f"{n} of {len(ids)} new forms filled in: check each and press Submit." if n else
                                    f"{len(ids)} more job{' is' if len(ids) == 1 else 's are'} on Today, under Apply to jobs.")
            finally:
                five["busy"] = False
        t = threading.Thread(target=run, daemon=True)
        threads.append(t)
        t.start()
        return _go("/today", "step-3", f"Added {len(ids)} more job{'' if len(ids) == 1 else 's'}. The app writes each CV and "
                   "letter, then opens the filled-in forms in Chrome. That takes a few minutes. You check each one and press Submit.")

    def _morning():
        """The daily run: Start today, wait until the CVs and letters are made, open the filled-in forms, say so."""
        c = conn()
        try:
            started = c.execute("SELECT 1 FROM rundown_items WHERE first_shown = ? AND added = 0",
                                (_day().isoformat(),)).fetchone()
            if started:                             # she was faster, or the app was restarted after the run
                return
            today_start()
            for _ in range(30 * 60):                # at most half an hour
                if not writing["n"] and not c.execute("SELECT 1 FROM rundown_items WHERE status = 'making'").fetchone():
                    break
                time.sleep(1)
            n, _why = _open_next()
            wait = len(rundown.items(c, _day())["decide"])
        finally:
            c.close()
        s = lambda k, word: f"{k} {word}{'' if k == 1 else 's'}"
        (notify or _notify)(f"{s(n, 'form')} filled in: check and press Submit. {s(wait, 'job')} on Today "
                            f"{'waits' if wait == 1 else 'wait'} for your Why.")

    @app.get("/today/job/{item_id}/copy")
    def job_copy(request: Request, item_id: int):
        """Everything a form may ask, each with a Copy button: for sites the app does not fill in (Workday and others)."""
        from fastapi import HTTPException
        from ..agents import coverletter, formfill
        c = conn()
        try:
            r = c.execute("SELECT i.packet_name, i.why, i.why_source, o.title, o.url, o.posting_text, g.name AS org "
                          "FROM rundown_items i JOIN opportunities o ON o.id = i.opportunity_id "
                          "LEFT JOIN organizations g ON g.id = o.org_id WHERE i.id = ?", (item_id,)).fetchone()
        finally:
            c.close()
        if not r:
            raise HTTPException(404)
        answers = formfill.for_job(formfill.load_answers(), r["posting_text"])
        no_ai = formfill.ai_rule(r["posting_text"])
        why = (r["why"] or "").strip()
        project = answers.get("project", "")
        if not project:
            try:
                project = coverletter.project_story(r["posting_text"] or "", why)
            except Exception:                        # noqa: BLE001 - e.g. a broken fact bank: the rest still helps
                pass
        # The hints in brackets ("(Yes / No)") are for the Answers page.
        rows = lambda personal: [(re.sub(r"\s*\([^()]*\)$", "", q["ask"]), answers[q["id"]]) for q in formfill.questions()
                                 if q["id"] in answers and q["id"] not in ("project", "company_rights", "company_graphics") and not q.get("all")
                                 and bool(q.get("personal") or q.get("number")) == personal]
        sections = [("Texts for this job", [x for x in (("Why this job", why), ("Project you are proudest of", project)) if x[1]]),
                    ("Your answers", rows(False)), ("Remembered from other forms", list(formfill.load_learned().items())),
                    ("Personal questions", rows(True))]
        return _page(request, "copy.html", "today", "", "", "",
                     {"job": r, "item_id": item_id, "no_ai": no_ai, "sections": sections})

    @app.get("/today/job/{item_id}/{kind}")
    def job_file(item_id: int, kind: str, pdf: str = ""):
        """Serve one packet file (CV or letter) and nothing else: the name comes from the row, and the resolved
        path must sit directly inside the CV / letter folder."""
        from fastapi import HTTPException
        from ..agents import packet
        if kind not in ("cv", "letter"):
            raise HTTPException(404)
        c = conn()
        try:
            r = c.execute("SELECT packet_name FROM rundown_items WHERE id = ?", (item_id,)).fetchone()
        finally:
            c.close()
        if not r or not r["packet_name"]:
            raise HTTPException(404)
        folder = packet.out_dirs()[0 if kind == "cv" else 1].resolve()
        path = (folder / f"{r['packet_name']}.docx").resolve()
        if path.parent != folder or not path.is_file():
            raise HTTPException(404)
        if pdf:
            path = to_pdf(path) if to_pdf else None
            if path is None:
                return PlainTextResponse("Word couldn't make the PDF. Go back and use the .docx link instead.", status_code=503)
        return FileResponse(path, filename=path.name)

    def _dive_reasons(c, jobs) -> dict:
        """{row id: why it is a "Dive deeper" job}, for the rows to decide on or submit."""
        from ..agents.scout_profile import load_profile
        try:
            profile = load_profile()
            return {it.id: why for k in ("decide", "submit") for it in jobs[k] if (why := rundown.dive_reason(c, it.opportunity_id, profile))}
        except Exception:                            # noqa: BLE001 - "Start today" already reports a broken profile
            return {}

    def _job_warnings(c, jobs) -> dict:
        """{row id: why she may not be able to apply}. A broken profile must not take the page down."""
        from ..agents.scout_profile import load_profile
        from ..config import settings
        try:
            profile = load_profile()
            return {it.id: rundown.warnings_for(c, it, profile, settings.get("scout", {}))
                    for k in ("decide", "making", "submit") for it in jobs[k]}
        except Exception:                            # noqa: BLE001 - "Start today" already reports a broken profile
            return {}

    @app.get("/today")
    def today_page(request: Request, msg: str = "", next: str = "", nextlabel: str = "", at: str = ""):
        from ..agents import people, spotter
        look_at_mail()
        look_at_boards()
        c = conn()
        try:
            day = _day()
            rows = [r for r in people._today_rows(c, day.isoformat()) if r["slot"] > 0]
            earlier_rows = people.open_earlier(c, day)     # unsent picks from earlier days, still holding their org

            def view(r):
                p = c.execute("""SELECT p.*, o.name AS org FROM people p LEFT JOIN organizations o ON o.id = p.org_id
                                 WHERE p.id = ?""", (r["person_id"],)).fetchone() if r["person_id"] else None
                draft, warnings, draft_hash = "", [], ""
                if r["draft_path"] and _Path(r["draft_path"]).exists():
                    raw = _Path(r["draft_path"]).read_bytes()
                    draft = raw.decode("utf-8", errors="replace")
                    draft_hash = hashlib.sha256(raw).hexdigest()   # "Approve & send" posts it: sends only this text
                    warnings = [ln for ln in draft.splitlines() if ln.startswith(("CHECK FIRST", "FIX BEFORE"))]
                from ..agents import reviewer
                verdict = reviewer.current_status(c, _Path(r["draft_path"])) if r["draft_path"] else None
                is_email = False
                if r["draft_path"] and _Path(r["draft_path"]).with_suffix(".facts.json").exists():
                    try:
                        is_email = json.loads(_Path(r["draft_path"]).with_suffix(".facts.json")
                                              .read_text(encoding="utf-8")).get("channel") == "email"
                    except (OSError, ValueError):
                        pass
                return {"is_email": is_email, "row": r, "person": p, "tags": people.tags(p) if p else [], "verdict": verdict,
                        "evidence": [e for e in json.loads(p["evidence_json"] or "[]")] if p else [],
                        "links": json.loads(r["links_json"] or "[]"), "draft": draft, "warnings": warnings,
                        "draft_hash": draft_hash}
            from ..agents import linkedin_flow, replies

            # Each person appears once on Today, in the first step that matches (RF5): step 1, then 2, then 4.
            # Open rows claim their person first; "Done today" rows only show people not shown anywhere else.
            seen: set = set()

            def first_time(pid) -> bool:
                if pid is None:                      # e.g. a "find a recruiter" task: no person to repeat
                    return True
                if pid in seen:
                    return False
                seen.add(pid)
                return True

            suggestions = len(spotter.open_hits(c))
            hits = [{"h": h, "gmail": _gmail_link(h["from_addr"])} for h in replies.open_hits(c)
                    if first_time(h["person_id"])]
            connected = [_li_row(c, p) for p in [*linkedin_flow.connected_back(c), *linkedin_flow.new_connections(c, day)]
                         if first_time(p["id"])]
            invited = linkedin_flow.pending(c, _day())
            def requested(r) -> bool:
                """A LinkedIn pick whose connection request she sent (waiting to be accepted): done for Today."""
                return bool(r["person_id"]) and bool(c.execute(
                    "SELECT 1 FROM people WHERE id = ? AND li_request_at IS NOT NULL", (r["person_id"],)).fetchone())

            groups, done5 = [], []
            for label, src in (("New people", rows), ("From Dive deeper", people.purpose_rows(c, day, "dive")),
                               ("From Look up", people.purpose_rows(c, day, "lookup")),
                               ("Follow-ups due", people.purpose_rows(c, day, "chain")),
                               ("Still open from earlier", earlier_rows)):
                open_rows = []
                for r in src:
                    if r["status"] != "open":
                        done5.append(r)
                    elif requested(r):
                        # Today's request goes to the Done fold; an earlier day's simply leaves the open list
                        # (Status keeps it under "Waiting for LinkedIn acceptance"). The pick stays open in the DB.
                        if label != "Still open from earlier":
                            done5.append(r)
                    elif first_time(r["person_id"]):
                        open_rows.append(r)
                groups.append((label, [view(r) for r in open_rows]))
            done5 = [view(r) for r in done5 if first_time(r["person_id"])]
            hits_done = [h for h in replies.done_on(c, day) if first_time(h["person_id"])]
            connected_done = [r for r in _messaged_on(c, day) if first_time(r["id"])]
            jobs = rundown.items(c, day)
            # Boxes a stopped or failed run left empty: opening Today tries again.
            if prewrite and not writing["n"] and time.monotonic() >= writing["after"] and any(
                    it.status == "shown" and not it.why and it.id not in unwritten for it in jobs["decide"]):
                _write_ahead()
            from ..agents import packet, reviewer
            places = [r["name"] for r in c.execute("""SELECT g.name FROM organizations g
                      LEFT JOIN boards b ON b.org_id = g.id AND b.first = 1
                      LEFT JOIN (SELECT o.org_id, max(i.decided_at) AS at FROM rundown_items i JOIN opportunities o ON o.id = i.opportunity_id
                                 WHERE i.status = 'applied' GROUP BY o.org_id) a ON a.org_id = g.id
                      WHERE (b.id IS NOT NULL OR a.org_id IS NOT NULL) AND g.id NOT IN (SELECT org_id FROM lookups)
                      ORDER BY b.id IS NULL, a.at DESC, g.name LIMIT 5""")]
            cant = _job_warnings(c, jobs)
            from ..agents import formfill
            no_ai = {it.id: rule for k in ("decide", "making", "submit") for it in jobs[k] if (rule := formfill.ai_rule(
                c.execute("SELECT posting_text FROM opportunities WHERE id = ?", (it.opportunity_id,)).fetchone()[0]))}
            dive = _dive_reasons(c, jobs)
            org_asks = {it.id: reviewer.org_question(c, packet.out_dirs()[1] / f"{it.packet_name}.docx")
                        for it in jobs["submit"] if it.status == "needs_you" and it.packet_name}
            made = bool(rows) or bool(c.execute("SELECT 1 FROM rundown_items WHERE first_shown = ? AND added = 0",
                                                (day.isoformat(),)).fetchone())
        finally:
            c.close()
        job_fail = [f for f in reply_failures if f.startswith("Job list failed")]
        people_fail = [f for f in reply_failures if f.startswith("People list failed")]
        # The message shows inside the section (or job row) the redirect scrolls to; an unknown target -> top.
        shown_jobs = {f"job-{it.id}" for k in ("decide", "making", "submit") for it in jobs[k]}
        if at not in {f"step-{n}" for n in range(1, 5)} | shown_jobs:
            at = ""
        steps = {
            1: {"rows": hits, "done": hits_done,
                "notes": [f for f in reply_failures if f.startswith("Gmail check failed")], "mail": suggestions},
            2: {"rows": connected, "done": connected_done,
                "notes": [f for f in reply_failures if f.startswith(("LinkedIn check failed", "LinkedIn messages failed"))],
                "waiting": invited},
            3: {"count": len(jobs["decide"]) + len(jobs["making"]) + len(jobs["submit"]), "done": jobs["done"],
                "notes": job_fail},
            4: {"groups": [g for g in groups if g[1]], "count": sum(len(g[1]) for g in groups), "done": done5, "places": places,
                "notes": people_fail},
        }
        # Start today again after a failed job or people list (pick and make_today add only what is missing).
        show_start = not made or bool(job_fail or people_fail)
        from ..agents import extension, formfill
        return _page(request, "today.html", "today", msg, next, nextlabel,
                     {"steps": steps, "jobs": jobs, "made": made, "show_start": show_start,
                      "dive": dive, "preparing": set(preparing), "waiting": set(waiting), "unwritten": dict(unwritten), "all": _apply_all(jobs, cant),
                      "forms": form_state, "can_fill": formfill.site, "can_extend": extension.works_on, "org_asks": org_asks, "cant": cant, "no_ai": no_ai,
                      "day": day.isoformat()}, at)

    def _message_link(message_id: str) -> str:
        """A Gmail search for exactly this email (opens in her browser)."""
        from urllib.parse import quote
        return f"https://mail.google.com/mail/u/0/#search/rfc822msgid%3A{quote(message_id.strip('<>'), safe='')}"

    def _gmail_link(addr) -> str:
        """A Gmail search for mail from this address (opens in her browser; the app never fetches it)."""
        from urllib.parse import quote
        return f"https://mail.google.com/mail/u/0/#search/from%3A{quote(addr, safe='')}" if addr else ""

    def _messaged_on(c, day):
        """People who connected back and got their LinkedIn message (a 'sent' event) on `day`."""
        return c.execute("""SELECT DISTINCT p.id, p.name, g.name AS org FROM people p
                            JOIN events e ON e.person_id = p.id AND e.type = 'sent'
                            LEFT JOIN organizations g ON g.id = p.org_id
                            WHERE p.li_accepted_at IS NOT NULL AND e.at >= p.li_accepted_at
                              AND substr(e.at, 1, 10) = ? ORDER BY p.id""", (day.isoformat(),)).fetchall()

    reply_failures: list = []

    def safe_accept_check(c):
        """LinkedIn acceptance check (read-only Gmail). Any error becomes a one-line note, never a crash."""
        from ..agents import linkedin_flow, mail_alerts
        try:
            (accept_check or linkedin_flow.check_acceptances)(c, _day())
        except Exception as e:                       # noqa: BLE001 - LoginFailed, NoPassword, OSError, imaplib.error
            short = str(e) if isinstance(e, mail_alerts.NoPassword) else e.__class__.__name__
            reply_failures.append(f"LinkedIn check failed: {short}")
        write_messages(c)

    def write_messages(c):
        """A message for each new connection without one (drafts only). An error becomes a line on Today."""
        from ..agents import people
        reply_failures[:] = [f for f in reply_failures if not f.startswith("LinkedIn messages failed")]
        try:
            people.write_connection_messages(c, _pcfg(), _day(), draft_kw or {})
        except Exception as e:                       # noqa: BLE001 - OutreachError, YAML, sqlite
            reply_failures.append(f"LinkedIn messages failed: {e.__class__.__name__}")

    def safe_reply_check(addresses, since):
        """The chain's reply check must never break the page: on any error skip it and say why (no secrets)."""
        from ..agents import mail_alerts, mailer
        try:
            return (reply_check or mailer.check_replies)(addresses, since)
        except Exception as e:                       # noqa: BLE001 - LoginFailed, NoPassword, OSError, ...
            short = str(e) if isinstance(e, mail_alerts.NoPassword) else e.__class__.__name__
            msg = f"reply check failed: {short}"
            if msg not in reply_failures:
                reply_failures.append(msg)
            return None

    def _drafts_dir():
        from ..agents import outreach
        d = (draft_kw or {}).get("out_dir")
        return _Path(d if d else outreach.ROOT / outreach._cfg().get("out_dir", "data/drafts")).resolve()

    def _own_draft(c, pick_id: int):
        """(pick, draft path) when the pick's draft file sits inside the drafts folder, else (pick, None)."""
        pick = c.execute("SELECT * FROM daily_picks WHERE id = ?", (pick_id,)).fetchone()
        if not pick or not pick["draft_path"] or pick["status"] != "open":   # a sent/skipped pick is final
            return pick, None
        path = _Path(pick["draft_path"]).resolve()
        if path.parent != _drafts_dir() or not path.exists():
            return pick, None
        return pick, path

    @app.post("/today/{pick_id}/edit")
    def today_edit(pick_id: int, text: str = Form(...)):
        from ..agents import reviewer_fix
        c = conn()
        try:
            pick, path = _own_draft(c, pick_id)
            if path is None:
                return _go("/today", "step-4", "no open draft for this pick in the drafts folder")
            path.write_text(text.replace("\r\n", "\n"), encoding="utf-8")     # new text: the old approval no longer matches
            src = {k: (draft_kw or {})[k] for k in ("facts_path", "profile_path", "templates") if (draft_kw or {}).get(k)}
            reviewer_fix.safe_loop(c, path, check_pages=False, suggest=False, **src)
        finally:
            c.close()
        return _go("/today", f"pick-{pick_id}")        # the card shows the new review verdict itself

    @app.post("/today/{pick_id}/email")
    def today_email(pick_id: int, email: str = Form("")):
        from ..agents import people
        email = email.strip()
        if not _EMAIL.match(email):
            return _go("/today", "step-4", "that does not look like an email address")
        c = conn()
        try:
            pick = c.execute("SELECT * FROM daily_picks WHERE id = ?", (pick_id,)).fetchone()
            person = c.execute("SELECT * FROM people WHERE id = ?", (pick["person_id"],)).fetchone() if pick else None
            if not person or pick["status"] != "open":
                return _go("/today", "step-4", "this pick is no longer open")
            people.save_email(c, person["id"], email)     # by id; also leaves the LinkedIn flow
            person = c.execute("SELECT * FROM people WHERE id = ?", (person["id"],)).fetchone()
            ok = people._draft_pick(c, pick_id, person, _pcfg(), draft_kw or {}, _day())
        finally:
            c.close()
        if ok:
            return _go("/today", f"pick-{pick_id}")    # the card shows the new email draft
        return _go("/today", "step-4", "email saved; the drafter blocked a new draft",
                   f"/today#pick-{pick_id}", "Open the draft")

    @app.post("/today/{pick_id}/send")
    def today_send(pick_id: int, draft_hash: str = Form("")):
        # The only place an email can leave the app: ONE draft, after this click. No bulk route exists.
        # draft_hash = the text the page showed; a different file now (or no hash) sends nothing.
        from ..agents import mailer
        if not draft_hash:
            return _go("/today", "step-4", "no draft text was shown with this click: reload the page")
        c = conn()
        try:
            pick, path = _own_draft(c, pick_id)
            if path is None:
                return _go("/today", "step-4", "no open draft for this pick in the drafts folder")
            res = mailer.approve_and_send(c, path, today=_day(), expected_hash=draft_hash, **(send_kw or {}))
            if res.sent and pick["person_id"]:
                from ..agents import replies
                replies.close_after_send(c, pick["person_id"], _day())    # a new message answers their reply
        finally:
            c.close()
        if res.sent:
            label_sent(force=True)
        # Sent: the card moves to Done today; not sent: the reason, with a link back to the draft.
        return _go("/today", "step-4", res.reason, "" if res.sent else f"/today#pick-{pick_id}",
                   "" if res.sent else "Open the draft")

    @app.post("/today/{pick_id}/find-email")
    def today_find_email(pick_id: int):
        # Reads only pages already stored for this person (never LinkedIn). Found: saved and redrafted as email.
        from ..agents import people
        c = conn()
        try:
            pick = c.execute("SELECT * FROM daily_picks WHERE id = ?", (pick_id,)).fetchone()
            if not pick or not pick["person_id"] or pick["status"] != "open":
                return _go("/today", "step-4", "this pick is no longer open")
            fetch = fetcher
            if fetch is None:
                from ..agents.scout_fetch import Fetcher
                fetch = Fetcher()
            addr = people.look_for_email(c, pick["person_id"], fetch)
            if not addr:
                return _go("/today", "step-4", "no email found on the pages we have for them; use LinkedIn",
                           f"/today#pick-{pick_id}", "Open the draft")
            person = c.execute("SELECT * FROM people WHERE id = ?", (pick["person_id"],)).fetchone()
            ok = people._draft_pick(c, pick_id, person, _pcfg(), draft_kw or {}, _day())
        finally:
            c.close()
        if ok:
            return _go("/today", f"pick-{pick_id}")    # the card shows the new email draft
        return _go("/today", "step-4", f"found {addr}; the drafter blocked a new draft",
                   f"/today#pick-{pick_id}", "Open the draft")

    @app.post("/today/{pick_id}/requested")
    def today_requested(pick_id: int):
        from ..agents import linkedin_flow
        c = conn()
        try:
            pick = c.execute("SELECT * FROM daily_picks WHERE id = ?", (pick_id,)).fetchone()
            if not pick or not pick["person_id"] or pick["status"] != "open":
                return _go("/today", "step-4", "this pick is no longer open")
            linkedin_flow.mark_requested(c, pick["person_id"], _day())
        finally:
            c.close()
        return _go("/today", "step-4")        # the card updates in place

    @app.post("/people/{person_id}/accepted")
    def person_accepted(person_id: int):
        from ..agents import linkedin_flow
        c = conn()
        try:
            p = c.execute("SELECT li_request_at FROM people WHERE id = ?", (person_id,)).fetchone()
            if not p or not p["li_request_at"]:        # e.g. an email was saved since: no LinkedIn request open
                return _go("/status", msg="no LinkedIn request noted for them")
            linkedin_flow.mark_accepted(c, person_id, _day())
        finally:
            c.close()
        return _go("/today", "step-2")        # their message now waits in step 2, New connections

    @app.post("/people/{person_id}/messaged")
    def person_messaged(person_id: int, back: str = Form("")):
        from ..agents import linkedin_flow
        c = conn()
        try:
            p = c.execute("SELECT li_accepted_at, li_request_at, li_message_path, email FROM people WHERE id = ?",
                          (person_id,)).fetchone()
            if not p:
                return _go("/today", "step-2", "no such person")
            from ..agents import outreach
            if not p["li_request_at"] and not p["li_message_path"] and outreach.valid_email(p["email"]):
                # An email pick: it is sent with Approve & send, never logged from the LinkedIn list.
                return _go("/today", "step-2", "they have an email: use Approve & send")
            if not p["li_accepted_at"]:
                linkedin_flow.mark_accepted(c, person_id, _day())
            linkedin_flow.mark_messaged(c, person_id, _day())
        finally:
            c.close()
        return _back(back, "/today", "step-2")        # the row updates in place

    @app.post("/people/{person_id}/skip")
    def person_skip(person_id: int, back: str = Form(""), undo: str = Form("")):
        """Skip a connection (off Today, still on People), or put them back."""
        from ..agents import linkedin_flow
        c = conn()
        try:
            (linkedin_flow.unskip if undo else linkedin_flow.skip)(c, person_id, _day())
            write_messages(c)                    # someone else at that company may have one now
        finally:
            c.close()
        return _back(back, "/today", "step-2")

    @app.post("/people/{person_id}/company")
    def person_company(person_id: int, company: str = Form(""), interest: str = Form(""), research: str = Form("")):
        """Their company and what interests her there, typed or (Research, her click) found on the web. Writes the unsent
        message again."""
        import httpx
        from .. import llm
        from ..agents import linkedin_flow, outreach, people_search as ps
        from ..config import settings
        c, msg, source = conn(), "", ""
        try:
            p = c.execute("SELECT p.id, p.org_id, g.name AS org, g.interest, g.interest_source FROM people p "
                          "LEFT JOIN organizations g ON g.id = p.org_id WHERE p.id = ?", (person_id,)).fetchone()
            if not p:
                return _go("/today", "step-2", "no such person")
            name = p["org"] or company.strip()
            if not name:
                return _go("/today", f"conn-{person_id}", "Type where they work first.")
            if research:
                host = urlparse(settings.get("llm", {}).get("base_url", "http://localhost:11434/v1")).hostname
                try:
                    if not chat_fn and host not in ("localhost", "127.0.0.1"):
                        raise llm.LLMUnavailable
                    found, source = (company_about or ps.about_company)(
                        name, outreach.role_words(outreach.load_recipient(c, person_id)), chat_fn or (lambda m: llm.chat(m, timeout=300)))
                    msg = "" if found else f"Found nothing clear about {name}. Type what interests you there."
                except (ps.NoKey, ps.SearchError) as e:
                    found, msg = "", str(e)
                except (httpx.HTTPError, llm.LLMUnavailable, OSError):
                    found, msg = "", "Research needs the local model (Ollama) running. Type it instead."
                if not found and p["org_id"]:      # nothing new: keep what is there
                    return _go("/today", f"conn-{person_id}", msg)
                interest = found
            elif interest.strip().rstrip(".") == (p["interest"] or ""):
                source = p["interest_source"] or ""
            linkedin_flow.set_company(c, person_id, company, interest, source)
            write_messages(c)
        finally:
            c.close()
        return _go("/today", f"conn-{person_id}", msg)

    def safe_pick(c):
        """Today's jobs (step 3). A broken profile or ranking becomes a one-line note, never a crash."""
        try:
            if rundown_pick is not None:
                rundown_pick(c, _day())
            else:
                from ..agents.scout_profile import load_profile
                from ..config import settings
                from ..agents import packet, scout_fetch
                web = fetcher or scout_fetch.Fetcher()
                rundown.pick(c, _day(), load_profile(), settings.get("scout", {}),
                             fetch=lambda conn_, opp: packet._fetch_text(conn_, opp, web))
        except Exception as e:                       # noqa: BLE001 - YAML, sqlite, ranking errors
            reply_failures.append(f"Job list failed: {e.__class__.__name__}")

    @app.post("/today/start")
    def today_start():
        """Start today: people (5 + 1 and chain steps), jobs, LinkedIn acceptances, Gmail replies. Each part
        that fails adds one line to the message; the others still run and the page shows every step."""
        from ..agents import people
        reply_failures.clear()
        c = conn()
        try:
            try:
                people.make_today(c, _pcfg(), today=_day(), draft_kw=draft_kw or {}, reply_check=safe_reply_check)
            except Exception as e:                   # noqa: BLE001 - OutreachError, YAML, sqlite: the rest still runs
                reply_failures.append(f"People list failed: {e.__class__.__name__}")
            safe_pick(c)
            safe_checks(c)
        finally:
            c.close()
        if prewrite:
            _write_ahead()
        return _go("/today", "step-1", "; ".join(reply_failures))

    def safe_checks(c):
        """The read-only Gmail checks: LinkedIn acceptances (step 2) and replies (step 1). Errors become lines."""
        from ..agents import replies
        safe_accept_check(c)
        err = replies.scan(c, _day(), check=reply_scan)
        if err:
            reply_failures.append(err)

    @app.post("/today/check")
    def today_check():
        """"Check Gmail again": only the read-only checks, no new picks or jobs."""
        look_at_mail(force=True)
        reply_failures[:] = [f for f in reply_failures
                             if not f.startswith(("Gmail check failed", "LinkedIn check failed"))]
        c = conn()
        try:
            safe_checks(c)
        finally:
            c.close()
        return _go("/today", "step-1", "; ".join(f for f in reply_failures
                                                 if f.startswith(("Gmail check failed", "LinkedIn check failed"))))

    @app.post("/today/make")
    def today_make():
        return today_start()            # old name, kept so old bookmarks and forms still work

    # ---- Step 1: replies ----

    @app.post("/replies/{hit_id}/answered")
    def reply_answered(hit_id: int):
        from ..agents import replies
        c = conn()
        try:
            replies.answered(c, hit_id, _day())
        finally:
            c.close()
        return _go("/today", "step-1")       # the row moves into "Done today"

    @app.post("/replies/{hit_id}/dismiss")
    def reply_dismiss(hit_id: int):
        from ..agents import replies
        c = conn()
        try:
            replies.dismiss(c, hit_id, _day())
        finally:
            c.close()
        return _go("/today", "step-1")

    @app.post("/people/{person_id}/replied")
    def person_replied(person_id: int, back: str = Form("")):
        """"They replied" on the Status page (e.g. a LinkedIn reply): the person shows in Today step 1."""
        from ..agents import replies
        c = conn()
        try:
            replies.add_manual(c, person_id, _day())
        finally:
            c.close()
        return _go(_safe_next(back) or "/status", msg="Added to Today, under Answer replies.", next_href="/today#step-1",
                   next_label="Open Today")

    @app.post("/today/{pick_id}/{action}")
    def today_action(pick_id: int, action: str):
        from ..agents import people
        c = conn()
        try:
            if action in ("not-now", "never"):
                people.skip(c, pick_id, _pcfg(), never=action == "never", today=_day(), draft_kw=draft_kw or {})
            else:
                return _go("/today", "step-4")
        finally:
            c.close()
        return _go("/today", "step-4")

    @app.post("/people/{person_id}/event")
    def mark(person_id: int, etype: str = Form(...), back: str = Form("")):
        c = conn()
        try:
            tracker.record_event(c, etype, person_id=person_id)  # ValueError -> 500 for unknown types
        finally:
            c.close()
        return _back(back, "/status", "people")

    @app.post("/people")
    def add_person(name: str = Form(...), org: str = Form(""), role: str = Form(""),
                   profile_url: str = Form(""), warm: bool = Form(False)):
        c = conn()
        try:
            org_id = tracker.get_or_create_org(c, org) if org.strip() else None
            pid = tracker.upsert_person(c, name, org_id, role=role or None, profile_url=profile_url or None,
                                        warm=1 if warm else None)
            tracker.claim_person(c, pid)        # a pool row with this name becomes your contact
            c.commit()
        finally:
            c.close()
        return _go(f"/people/{pid}")

    @app.post("/people/connected")
    def people_connected(names: str = Form("")):
        """New LinkedIn connections she pastes (LinkedIn does not email about everyone), each with a drafted message."""
        from ..agents import linkedin_flow
        c = conn()
        try:
            said = linkedin_flow.add_pasted(c, names, _day())
            write_messages(c)
        finally:
            c.close()
        return _go("/today", "step-2", said)

    def _every_morning():
        last = None
        while True:
            if elsewhere():                         # the other computer does all this now
                time.sleep(30)
                continue
            look_at_mail()                          # also with no page open (at most every 15 minutes)
            if morning_due(datetime.now(), morning_at, last):
                last = datetime.now().date()
                try:
                    _morning()
                except Exception as e:              # noqa: BLE001 - tomorrow it tries again
                    (notify or _notify)(f"The morning run stopped ({type(e).__name__}). Open Today and click Start today.")
            time.sleep(30)

    app.state.packet_threads = threads
    app.state.morning = _morning
    if morning_at:
        threading.Thread(target=_every_morning, daemon=True).start()
    if prewrite and not elsewhere():
        _write_ahead()          # boxes still empty from before (a stopped server, a posting that wouldn't download)
    return app
