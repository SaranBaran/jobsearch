"""Stage 1 web UI: tracker table + daily digest. Plain server-rendered HTML, no JS, no external assets.
The approval queue arrives in a later stage and will live on the same page structure."""
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import db, tracker

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def create_app(db_path=None) -> FastAPI:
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
            tracker.upsert_person(c, name, org_id, role=role or None, profile_url=profile_url or None,
                                  warm=1 if warm else None)
            c.commit()
        finally:
            c.close()
        return RedirectResponse("/", status_code=303)

    return app
