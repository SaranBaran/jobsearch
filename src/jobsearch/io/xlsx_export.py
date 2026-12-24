"""Export the tracker back to xlsx.

Rebuilds each imported tab: same tab name, same rows above the header (e.g. your template's
instruction text), same column order, your original status wording where the status hasn't changed
since import, and unmapped columns written back. If the workbook had no organizations tab, one is
added so the work-authorization field isn't lost.

Not carried over: cell styling, column widths, merged cells and the notes attached to header cells.
"""
from __future__ import annotations

import json
from datetime import date

import openpyxl
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from . import xlsx_map as m

_DEFAULT_PERSON_HEADERS = ["Name", "Organization", "Role", "Relationship", "LinkedIn", "Email",
                           "Status", "Date Contacted", "Follow Up", "Notes"]
_PERSON_CANON = ["name", "org", "role", "relationship", "profile_url", "email",
                 "status", "last_contacted", "follow_up", "notes"]
_DEFAULT_ORG_HEADERS = ["Organization", "Type", "Country", "Website", "Hires International", "Notes"]
_ORG_CANON = ["name", "type", "country", "url", "hires_international", "notes"]


def _d(iso_text):
    return date.fromisoformat(iso_text) if iso_text else None


def export_xlsx(conn, path) -> dict:
    meta = {r["sheet"]: r for r in conn.execute("SELECT * FROM sheet_meta")}
    by_role = lambda role: [s for s, r in meta.items() if r["role"] == role]
    people_tabs = by_role("people") or ["Networking Tracker"]
    warm_tabs = by_role("warm")
    org_tabs = by_role("orgs") or ["Organizations"]

    people = conn.execute(
        """SELECT p.*, o.name AS org_name,
                  (SELECT min(due_at) FROM follow_ups f WHERE f.person_id=p.id AND f.done=0) AS follow_up
           FROM people p LEFT JOIN organizations o ON o.id=p.org_id
           WHERE p.in_tracker = 1 ORDER BY p.id""").fetchall()   # pool people stay out until picked

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    counts = {}

    known = set(people_tabs) | set(warm_tabs)
    for tab in people_tabs + warm_tabs:
        # People whose original tab isn't exported (e.g. added in the app) go to the first people tab.
        rows = [p for p in people if p["source_sheet"] == tab or
                (tab == people_tabs[0] and p["source_sheet"] not in known)]
        headers, hmap, pre = _meta(meta, tab, _DEFAULT_PERSON_HEADERS, _PERSON_CANON)
        ws = wb.create_sheet(tab)
        _write_head(ws, headers, pre)
        for p in rows:
            extra = json.loads(p["extra_json"] or "{}")
            status_text = p["status"]
            # Keep the user's own wording unless the app has changed the status since import.
            if "_original_status" in extra and extra.get("_imported_status") == p["status"]:
                status_text = extra["_original_status"]
            canon = {"name": p["name"], "org": p["org_name"], "role": p["role"],
                     "relationship": p["relationship"], "profile_url": p["profile_url"], "email": p["email"],
                     "status": status_text,
                     "last_contacted": _d(p["last_contacted"]) or extra.get("_unparsed_last_contacted"),
                     # open app follow-up first, else the date that was in your sheet
                     "follow_up": _d(p["follow_up"]) or _d(extra.get("_sheet_follow_up"))
                                  or extra.get("_unparsed_follow_up"),
                     "notes": p["notes"]}
            ws.append([canon.get(hmap.get(h)) if hmap.get(h) else extra.get(h) for h in headers])
            for i, h in enumerate(headers, start=1):
                if hmap.get(h) in m.PERSON_DATE_FIELDS and isinstance(ws.cell(ws.max_row, i).value, date):
                    ws.cell(ws.max_row, i).number_format = "yyyy-mm-dd"
        counts[tab] = len(rows)

    orgs = conn.execute("SELECT * FROM organizations WHERE in_tracker = 1 ORDER BY name").fetchall()
    for tab in org_tabs:
        headers, hmap, pre = _meta(meta, tab, _DEFAULT_ORG_HEADERS, _ORG_CANON)
        ws = wb.create_sheet(tab)
        _write_head(ws, headers, pre)
        for o in orgs:
            extra = json.loads(o["extra_json"] or "{}")
            hires = o["hires_international"] if o["hires_international"] != "unknown" else (o["sponsorship_notes"] or "")
            canon = {"name": o["name"], "type": o["type"], "country": o["country"], "url": o["url"],
                     "hires_international": hires, "notes": o["notes"]}
            ws.append([canon.get(hmap.get(h)) if hmap.get(h) else extra.get(h) for h in headers])
        counts[tab] = len(orgs)

    wb.save(path)
    return counts


def _meta(meta, tab, default_headers, default_canon):
    r = meta.get(tab)
    if r:
        return json.loads(r["headers_json"]), json.loads(r["map_json"]), json.loads(r["preamble_json"] or "[]")
    return default_headers, dict(zip(default_headers, default_canon)), []


def _write_head(ws, headers, preamble):
    for row in preamble:
        ws.append(row)
    ws.append(headers)
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    ws.freeze_panes = f"A{ws.max_row + 1}"   # string, so no stray empty cell is created
    for i, h in enumerate(headers, start=1):
        ws.column_dimensions[get_column_letter(i)].width = max(14, min(40, len(h) + 6))
