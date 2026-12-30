"""What the Status page shows: dates coming up, applications and people. Reads only; nothing here changes a row."""
from __future__ import annotations

import sqlite3
from datetime import date

from .. import tracker
from ..config import settings

# Result of an application, by its latest event. A new event replaces the old one, so a wrong click can be fixed.
STATES = {"call booked": "interview", "offer": "offer", "rejected": "rejected"}
_MESSAGED = ("sent", "replied", "call booked", "applied", "rejected", "offer")


def _window() -> int:
    return settings["digest"]["deadline_window_days"]


def _picked(conn: sqlite3.Connection) -> dict[int, str]:
    return {r["opportunity_id"]: r["status"] for r in conn.execute("SELECT opportunity_id, status FROM rundown_items")}


def coming_up(conn: sqlite3.Connection, day: date) -> list[dict]:
    """Follow-ups due (overdue ones too) and deadlines of jobs on her Today list, soonest first."""
    rows = [{"kind": "Follow-up", "date": f["due_at"], "what": f["person"] or f["org"], "org": f["org"], "url": None}
            for f in tracker.followups_due(conn, day, within_days=_window())]
    picked = _picked(conn)
    for d in tracker.deadlines_soon(conn, day):
        if picked.get(d["id"], "skipped") != "skipped":
            rows.append({"kind": "Deadline", "date": d["deadline"], "what": d["title"], "org": d["org"],
                         "url": conn.execute("SELECT url FROM opportunities WHERE id = ?", (d["id"],)).fetchone()[0]})
    for r in rows:
        r["days"] = (date.fromisoformat(r["date"][:10]) - day).days
    return sorted(rows, key=lambda r: (r["date"], r["kind"] != "Deadline"))


def other_deadlines(conn: sqlite3.Connection, day: date) -> list[sqlite3.Row]:
    """Saved jobs with a deadline soon that were never on Today."""
    picked = _picked(conn)
    return [d for d in tracker.deadlines_soon(conn, day) if d["id"] not in picked]


def applications(conn: sqlite3.Connection) -> list[dict]:
    """Every job she applied to, newest first, with its latest result and how many people she messaged there."""
    out = []
    for r in conn.execute("""SELECT o.id, o.title, o.url, g.name AS org, min(e.at) AS applied_on,
                                (SELECT count(DISTINCT s.person_id) FROM events s
                                  WHERE s.type = 'sent' AND s.org_id = o.org_id) AS contacted
                             FROM opportunities o JOIN events e ON e.opportunity_id = o.id AND e.type = 'applied'
                             LEFT JOIN organizations g ON g.id = o.org_id
                             GROUP BY o.id ORDER BY applied_on DESC, o.id DESC""").fetchall():
        last = conn.execute(f"SELECT type FROM events WHERE opportunity_id = ? AND type IN "
                            f"({','.join('?' * len(STATES))}) ORDER BY id DESC LIMIT 1", (r["id"], *STATES)).fetchone()
        out.append({**dict(r), "state": STATES[last["type"]] if last else "waiting"})
    return out


def people(conn: sqlite3.Connection) -> dict[str, list]:
    """Tracker people: 'contacted' (next follow-up first, then latest contact) and 'rest' (not messaged yet)."""
    rows = tracker.list_people(conn)
    done = [p for p in rows if p["status"] in _MESSAGED]
    done.sort(key=lambda p: p["last_contacted"] or "", reverse=True)
    done.sort(key=lambda p: (p["follow_up"] is None, p["follow_up"] or ""))
    return {"contacted": done, "rest": [p for p in rows if p["status"] not in _MESSAGED]}
