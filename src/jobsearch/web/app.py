"""Stage 1 web UI: tracker table + daily digest. Plain server-rendered HTML, no JS, no external assets.
The approval queue arrives in a later stage and will live on the same page structure."""
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import db, tracker

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def create_app(db_path=None, *, draft_kw=None, people_cfg=None, today=None) -> FastAPI:
    """draft_kw / people_cfg / today: test overrides (default: real profile, data/people.yaml, the date)."""
    app = FastAPI(title="Job search")
    boot = db.connect(db_path)
    db.migrate(boot)
    boot.close()

    def conn():
        # One short-lived connection per request: SQLite connections aren't shared across threads.
        return db.connect(db_path)

    @app.get("/")
    def home(request: Request):
        c = conn()
        try:
            ctx = {
                "people": tracker.list_people(c),
                "followups": tracker.followups_due(c),
                "deadlines": tracker.deadlines_soon(c),
                "unmessaged": tracker.unmessaged_contacts(c, 8),
                "events": tracker.EVENT_TYPES,
            }
        finally:
            c.close()
        return TEMPLATES.TemplateResponse(request, "tracker.html", ctx)

    @app.get("/scout")
    def scout_page(request: Request, list: str = "summer"):
        # Read-only ranked lists (stage 5). Same scoring as `scout rank`.
        from ..agents import scout
        from ..agents.scout_profile import load_profile
        from ..config import settings
        lst = list if list in ("summer", "long") else "summer"
        c = conn()
        try:
            rows = scout.rank(c, lst, load_profile(), settings.get("scout", {}), include_skipped=True,
                              write=False)
        finally:
            c.close()
        return TEMPLATES.TemplateResponse(request, "scout.html", {"rows": rows, "lst": lst})

    # ---------- People finder: today's 5 + 1 (stage 5b). Nothing is ever sent from here.
    import json
    from datetime import date as _date
    from pathlib import Path as _Path

    def _pcfg():
        from ..agents import people
        return people_cfg if people_cfg is not None else people.load_config()

    def _day():
        return today() if today else _date.today()

    @app.get("/today")
    def today_page(request: Request):
        from ..agents import people
        c = conn()
        try:
            day = _day()
            rows = [r for r in people._today_rows(c, day.isoformat()) if r["slot"] > 0]
            earlier_rows = people.open_earlier(c, day)     # unsent picks from earlier days, still holding their org

            def view(r):
                p = c.execute("""SELECT p.*, o.name AS org FROM people p LEFT JOIN organizations o ON o.id = p.org_id
                                 WHERE p.id = ?""", (r["person_id"],)).fetchone() if r["person_id"] else None
                draft, warnings = "", []
                if r["draft_path"] and _Path(r["draft_path"]).exists():
                    draft = _Path(r["draft_path"]).read_text(encoding="utf-8")
                    warnings = [ln for ln in draft.splitlines() if ln.startswith(("CHECK FIRST", "FIX BEFORE"))]
                from ..agents import reviewer
                verdict = reviewer.current_status(c, _Path(r["draft_path"])) if r["draft_path"] else None
                return {"row": r, "person": p, "tags": people.tags(p) if p else [], "verdict": verdict,
                        "evidence": [e for e in json.loads(p["evidence_json"] or "[]")] if p else [],
                        "links": json.loads(r["links_json"] or "[]"), "draft": draft, "warnings": warnings}
            picks = [view(r) for r in rows]
            earlier = [view(r) for r in earlier_rows]
        finally:
            c.close()
        return TEMPLATES.TemplateResponse(request, "today.html",
                                          {"picks": picks, "earlier": earlier, "day": day.isoformat()})

    @app.post("/today/make")
    def today_make():
        from ..agents import people
        c = conn()
        try:
            people.make_today(c, _pcfg(), today=_day(), draft_kw=draft_kw or {})
        finally:
            c.close()
        return RedirectResponse("/today", status_code=303)

    @app.post("/today/{pick_id}/{action}")
    def today_action(pick_id: int, action: str):
        from ..agents import people
        c = conn()
        try:
            if action == "sent":
                people.mark_sent(c, pick_id, today=_day())
            elif action in ("not-now", "never"):
                people.skip(c, pick_id, _pcfg(), never=action == "never", today=_day(), draft_kw=draft_kw or {})
            else:
                return RedirectResponse("/today", status_code=303)
        finally:
            c.close()
        return RedirectResponse("/today", status_code=303)

    @app.post("/people/{person_id}/event")
    def mark(person_id: int, etype: str = Form(...)):
        c = conn()
        try:
            tracker.record_event(c, etype, person_id=person_id)  # ValueError -> 500 for unknown types
        finally:
            c.close()
        return RedirectResponse("/", status_code=303)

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
        return RedirectResponse("/", status_code=303)

    return app
