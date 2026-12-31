"""What the Status, job, person and list pages show. Reads only; nothing here changes a row."""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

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
    """Interviews first, then follow-ups due (overdue ones too) and deadlines of jobs on her Today list, by date."""
    rows = [{"kind": "Follow-up", "date": f["due_at"], "what": f["person"] or f["org"], "org": f["org"],
             "url": f"/people/{f['person_id']}" if f["person_id"] else None}
            for f in tracker.followups_due(conn, day, within_days=_window())]
    picked = _picked(conn)
    for d in tracker.deadlines_soon(conn, day):
        if picked.get(d["id"], "skipped") != "skipped":
            rows.append({"kind": "Deadline", "date": d["deadline"], "what": d["title"], "org": d["org"],
                         "url": f"/jobs/{d['id']}"})
    for i in conn.execute("""SELECT i.starts_at, o.id, o.title, g.name AS org FROM interviews i
                             JOIN opportunities o ON o.id = i.opportunity_id
                             LEFT JOIN organizations g ON g.id = o.org_id
                             WHERE substr(i.starts_at, 1, 10) BETWEEN ? AND ?""",
                          (day.isoformat(), (day + timedelta(days=_window())).isoformat())):
        rows.append({"kind": "Interview", "date": i["starts_at"], "what": i["title"], "org": i["org"],
                     "url": f"/jobs/{i['id']}"})
    for r in rows:
        r["days"] = (date.fromisoformat(r["date"][:10]) - day).days
    return sorted(rows, key=lambda r: (r["kind"] != "Interview", r["date"], r["kind"] != "Deadline"))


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


def stage(p) -> str:
    """A person's status in words, with where their LinkedIn request is."""
    if p["status"] in _MESSAGED:
        return "sent · connected" if p["status"] == "sent" and p["li_accepted_at"] else p["status"]
    return "connected" if p["li_accepted_at"] else "LinkedIn request sent" if p["li_request_at"] else "not messaged yet"


def people(conn: sqlite3.Connection) -> dict[str, list]:
    """Tracker people: 'contacted' (next follow-up first, then latest contact) and 'rest' (not messaged yet)."""
    rows = tracker.list_people(conn)
    done = [p for p in rows if p["status"] in _MESSAGED]
    done.sort(key=lambda p: p["last_contacted"] or "", reverse=True)
    done.sort(key=lambda p: (p["follow_up"] is None, p["follow_up"] or ""))
    rest = [p for p in rows if p["status"] not in _MESSAGED]
    return {"contacted": done, "rest": sorted(rest, key=lambda p: (not p["li_accepted_at"], not p["li_request_at"]))}


def job(conn: sqlite3.Connection, opp_id: int) -> dict | None:
    """One job with everything known about it; None if there is no such job."""
    r = conn.execute("""SELECT o.*, g.name AS org FROM opportunities o LEFT JOIN organizations g ON g.id = o.org_id
                        WHERE o.id = ?""", (opp_id,)).fetchone()
    if not r:
        return None
    return {"job": r, "result": next((a["state"] for a in applications(conn) if a["id"] == opp_id), None),
            "applied": tracker.RANK.get(r["status"], 0) >= tracker.RANK["applied"],
            "lists": (r["lists"] or "summer").split(","),
            "item": conn.execute("SELECT * FROM rundown_items WHERE opportunity_id = ?", (opp_id,)).fetchone(),
            "interviews": conn.execute("SELECT * FROM interviews WHERE opportunity_id = ? ORDER BY starts_at",
                                       (opp_id,)).fetchall(),
            "people": [p for p in tracker.list_people(conn)
                       if r["org_id"] and p["org_id"] == r["org_id"] and p["status"] in _MESSAGED],
            "events": conn.execute("SELECT type, at, notes FROM events WHERE opportunity_id = ? ORDER BY at, id",
                                   (opp_id,)).fetchall()}


def person(conn: sqlite3.Connection, person_id: int) -> dict | None:
    """One person with their history; None if there is no such person."""
    p = conn.execute("""SELECT p.*, g.name AS org,
                          (SELECT min(due_at) FROM follow_ups f WHERE f.person_id = p.id AND f.done = 0) AS follow_up
                        FROM people p LEFT JOIN organizations g ON g.id = p.org_id WHERE p.id = ?""",
                     (person_id,)).fetchone()
    if not p:
        return None
    return {"p": p,
            "events": conn.execute("""SELECT e.type, e.at, e.notes, o.id AS opp_id, o.title FROM events e
                                      LEFT JOIN opportunities o ON o.id = e.opportunity_id
                                      WHERE e.person_id = ? ORDER BY e.at, e.id""", (person_id,)).fetchall(),
            "replies": conn.execute("SELECT * FROM reply_hits WHERE person_id = ? ORDER BY id", (person_id,)).fetchall(),
            "pick": conn.execute("SELECT * FROM daily_picks WHERE person_id = ? ORDER BY id DESC LIMIT 1",
                                 (person_id,)).fetchone(),
            # The org's jobs she applied to or put on Today first; an org can have hundreds.
            "jobs": conn.execute("""SELECT o.id, o.title, o.status FROM opportunities o WHERE o.org_id = ?
                                    ORDER BY o.status = 'new', o.id NOT IN (SELECT opportunity_id FROM rundown_items),
                                             o.fit_score DESC LIMIT 10""", (p["org_id"],)).fetchall()}


def matches(q: str, *fields) -> bool:
    """Every word of the search is somewhere in the fields."""
    text = " ".join(f or "" for f in fields).lower()
    return all(w in text for w in q.lower().split())
