"""Import your networking spreadsheet.

Which tabs are read is set in config/settings.toml [xlsx] (people_sheets, warm_sheets, org_sheets).
If none of the people tabs match and the workbook has exactly one tab, that tab is used as the people sheet.

Idempotent: running it twice updates rows instead of duplicating them (orgs matched by name,
people by name + org). Statuses never move backwards on re-import.
"""
from __future__ import annotations

import json
from datetime import date

import openpyxl

from .. import tracker
from ..config import settings
from . import xlsx_map as m


def _read_sheet(ws):
    """Find the header row (the row among the first 10 with the most text cells).
    Returns (headers, rows, preamble) where preamble = the rows above the header (template instructions etc.)."""
    rows = list(ws.iter_rows(values_only=True))
    best_i, best_n = None, 1
    for i, r in enumerate(rows[:10]):
        n = sum(1 for c in r if isinstance(c, str) and c.strip())
        if n > best_n:
            best_i, best_n = i, n
    if best_i is None:
        return [], [], []
    headers = [str(c).strip() if c is not None else "" for c in rows[best_i]]
    headers = [h if h else f"(column {i + 1})" for i, h in enumerate(headers)]
    data = [dict(zip(headers, r)) for r in rows[best_i + 1:] if any(c not in (None, "") for c in r)]
    preamble = [list(r) for r in rows[:best_i]]
    return headers, data, preamble


def _match_sheets(wb, names):
    wanted = {m.norm(n) for n in names}
    return [ws for ws in wb.worksheets if m.norm(ws.title) in wanted]


def import_xlsx(conn, path, today: date | None = None) -> dict:
    wb = openpyxl.load_workbook(path, data_only=True)
    cfg = settings["xlsx"]
    report = {"orgs": 0, "people": 0, "events": 0, "followups": 0, "missing_sheets": [],
              "tabs_found": [ws.title for ws in wb.worksheets], "unmapped_columns": {}, "warnings": [],
              "sheets_used": {}}

    org_ws = _match_sheets(wb, cfg["org_sheets"])
    people_ws = _match_sheets(wb, cfg["people_sheets"])
    warm_ws = _match_sheets(wb, cfg["warm_sheets"])
    if not people_ws and len(wb.worksheets) == 1:
        people_ws = [wb.worksheets[0]]
        report["warnings"].append(f"Only one tab ({wb.worksheets[0].title!r}); used it as the people sheet.")
    for role, found, label in (("people", people_ws, cfg["people_sheets"]), ("warm", warm_ws, cfg["warm_sheets"]),
                               ("orgs", org_ws, cfg["org_sheets"])):
        if not found:
            report["missing_sheets"].append(f"{role} (looked for: {', '.join(label)})")

    # 1) Organizations first so people can attach to them.
    for ws in org_ws:
        headers, rows, pre = _read_sheet(ws)
        hmap = m.build_header_map(headers, m.ORG_ALIASES)
        _save_meta(conn, ws.title, "orgs", headers, hmap, pre)
        report["sheets_used"][ws.title] = "orgs"
        report["unmapped_columns"][ws.title] = [h for h, c in hmap.items() if c is None]
        inv = {c: h for h, c in hmap.items() if c}
        for r in rows:
            name = r.get(inv.get("name", ""))
            if not name or not str(name).strip():
                continue
            raw_hires = r.get(inv["hires_international"]) if "hires_international" in inv else None
            fields = {
                "type": _s(r.get(inv.get("type", ""))), "country": _s(r.get(inv.get("country", ""))),
                "url": _s(r.get(inv.get("url", ""))), "notes": _s(r.get(inv.get("notes", ""))),
                "hires_international": m.normalize_hires(raw_hires) if raw_hires is not None else None,
                "sponsorship_notes": _s(raw_hires) if m.normalize_hires(raw_hires) == "unknown" else None,
                "extra_json": tracker.dumps(_extras(r, hmap)),
            }
            tracker.get_or_create_org(conn, str(name), **fields, in_tracker=1)   # your sheet: always visible
            report["orgs"] += 1

    # 2) People from people tabs and warm-lead tabs.
    for ws, role, warm in [(w, "people", 0) for w in people_ws] + [(w, "warm", 1) for w in warm_ws]:
        sheet = ws.title
        headers, rows, pre = _read_sheet(ws)
        hmap = m.build_header_map(headers, m.PERSON_ALIASES)
        _save_meta(conn, sheet, role, headers, hmap, pre)
        report["sheets_used"][sheet] = role
        report["unmapped_columns"][sheet] = [h for h, c in hmap.items() if c is None]
        inv = {c: h for h, c in hmap.items() if c}
        for n, r in enumerate(rows, start=1):
            name = r.get(inv.get("name", ""))
            if not name or not str(name).strip():
                continue
            org_name = _s(r.get(inv.get("org", "")))
            org_id = tracker.get_or_create_org(conn, org_name) if org_name else None

            extra = _extras(r, hmap)
            raw_status = _s(r.get(inv.get("status", "")))
            status, recognized = m.normalize_status(raw_status)
            sent_on, ok1 = m.parse_date(r.get(inv.get("last_contacted", "")))
            follow_on, ok2 = m.parse_date(r.get(inv.get("follow_up", "")))
            # Keep your wording (even a blank cell) so export can write it back unchanged.
            extra["_original_status"] = raw_status or ""
            # Keep the sheet's follow-up date too. The app only tracks follow-ups for people still
            # waiting on a reply, so without this a 'Connected' row would lose its date on export.
            if follow_on:
                extra["_sheet_follow_up"] = follow_on
            if not recognized:
                report["warnings"].append(f"{sheet} row {n}: status {raw_status!r} not recognized.")
            # A contact date means a message went out, even if the status text is blank or unfamiliar.
            if status == "new" and sent_on:
                status = "sent"
            extra["_imported_status"] = status
            for key, ok in (("last_contacted", ok1), ("follow_up", ok2)):
                if not ok:
                    extra[f"_unparsed_{key}"] = _s(r.get(inv[key]))
                    report["warnings"].append(f"{sheet} row {n}: could not read date in {inv[key]!r}; kept as text.")

            email = _s(r.get(inv.get("email", "")))
            profile = _s(r.get(inv.get("profile_url", "")))
            # 'Contact Information' can hold an email or a profile link; keep the raw text as email (for
            # round-trip) and also use a link as the profile URL.
            if email and email.lower().startswith("http") and not profile:
                profile = email

            pid = tracker.upsert_person(
                conn, str(name), org_id, role=_s(r.get(inv.get("role", ""))),
                relationship=_s(r.get(inv.get("relationship", ""))), profile_url=profile, email=email,
                notes=_s(r.get(inv.get("notes", ""))), warm=warm or None, source_sheet=sheet,
                status=status, last_contacted=sent_on, extra_json=tracker.dumps(extra))
            tracker.claim_person(conn, pid)     # rows in your sheet are your contacts, never hidden pool rows
            report["people"] += 1

            if sent_on and tracker.RANK[status] >= tracker.RANK["sent"]:
                dup = conn.execute("SELECT 1 FROM events WHERE person_id=? AND type='sent' AND at=?",
                                   (pid, sent_on)).fetchone()
                if not dup:
                    conn.execute("INSERT INTO events (type, person_id, org_id, at, notes) VALUES ('sent',?,?,?,?)",
                                 (pid, org_id, sent_on, "imported from xlsx"))
                    report["events"] += 1
            if follow_on and status not in tracker.ENDS_FOLLOWUP:
                before = conn.total_changes
                tracker.add_followup(conn, follow_on, pid, org_id, "imported from xlsx")
                report["followups"] += conn.total_changes - before
    conn.commit()
    return report


def _s(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _extras(row: dict, hmap: dict) -> dict:
    """Values of unmapped columns, keyed by their original header, JSON-safe."""
    out = {}
    for h, canon in hmap.items():
        v = row.get(h)
        if canon is None and v not in (None, ""):
            out[h] = v.isoformat() if hasattr(v, "isoformat") else v
    return out


def _json_safe(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def _save_meta(conn, sheet, role, headers, hmap, preamble):
    pre = [[_json_safe(c) for c in row] for row in preamble]
    conn.execute(
        "INSERT OR REPLACE INTO sheet_meta (sheet, role, headers_json, map_json, preamble_json) VALUES (?,?,?,?,?)",
        (sheet, role, json.dumps(headers, ensure_ascii=False), json.dumps(hmap, ensure_ascii=False),
         json.dumps(pre, ensure_ascii=False)))
