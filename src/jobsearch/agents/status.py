"""What the Status, job, person and list pages show. Reads only; nothing here changes a row."""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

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
    for r in conn.execute("""SELECT o.id, o.title, o.url, g.name AS org, g.phone, g.phone_note, g.contact_email, min(e.at) AS applied_on,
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


def group(p) -> str:
    """Which People tab they are on: new (connected, to message), waiting, messaged, replied, or rest (not contacted)."""
    if p["status"] in _MESSAGED:
        return "messaged" if p["status"] == "sent" else "replied"
    return "rest" if p["skipped_at"] else "new" if p["li_accepted_at"] else "waiting" if p["li_request_at"] else "rest"


def people(conn: sqlite3.Connection) -> dict[str, list]:
    """Tracker people: 'contacted' (next follow-up first, then latest contact) and 'rest' (not messaged yet)."""
    rows = tracker.list_people(conn)
    done = [p for p in rows if p["status"] in _MESSAGED]
    done.sort(key=lambda p: p["last_contacted"] or "", reverse=True)
    done.sort(key=lambda p: (p["follow_up"] is None, p["follow_up"] or ""))
    rest = [p for p in rows if p["status"] not in _MESSAGED]
    return {"contacted": done, "rest": sorted(sorted(rest, key=lambda p: p["li_accepted_at"] or p["li_request_at"] or "", reverse=True),
                                                 key=lambda p: (not p["li_accepted_at"], not p["li_request_at"]))}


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


# ---- Tracker page: one entry per company ----

def _channel(notes: str | None, by_app: bool) -> str:
    return "Email" if by_app or "sent by app" in (notes or "") else "LinkedIn message" if "LinkedIn" in (notes or "") else "Message"


def _history(conn: sqlite3.Connection, p, drafts: Path) -> tuple[list[dict], str]:
    """(what happened with this person, oldest first; the last message that was sent, when its text is stored)."""
    log = [{"at": p["li_request_at"], "what": "LinkedIn request sent"}] if p["li_request_at"] else []
    log += [{"at": p["li_accepted_at"], "what": "Accepted on LinkedIn"}] if p["li_accepted_at"] else []
    mails = {r["sent_at"][:10]: r["draft_path"] for r in conn.execute(
        "SELECT sent_at, draft_path FROM sends WHERE person_id = ? ORDER BY id", (p["id"],))}
    sent, path = 0, None
    for e in conn.execute("SELECT type, at, notes FROM events WHERE person_id = ? AND type != 'drafted' ORDER BY at, id", (p["id"],)):
        if e["type"] == "sent":
            sent += 1
            what = _channel(e["notes"], e["at"] in mails) + (" sent" if sent == 1 else f" sent (message {sent})")
            path = mails.get(e["at"]) or (p["li_message_path"] if what.startswith("LinkedIn") else None)
        else:
            what = {"replied": "They replied", "call booked": "Call booked"}.get(e["type"], e["type"].capitalize())
        log.append({"at": e["at"], "what": what})
    for r in conn.execute("SELECT found_at, answered_at FROM reply_hits WHERE person_id = ? AND dismissed_at IS NULL", (p["id"],)):
        if not any(x["what"] == "They replied" for x in log):
            log.append({"at": r["found_at"][:10], "what": "They replied"})
        log += [{"at": r["answered_at"][:10], "what": "You answered"}] if r["answered_at"] else []
    if p["last_contacted"] and not sent:              # imported from her old sheet: a date and a status, no history
        log.append({"at": p["last_contacted"], "what": "Last contact"})
    text = ""
    if path and Path(path).resolve().parent == drafts and Path(path).exists():
        text = Path(path).read_text(encoding="utf-8", errors="replace").split("-" * 60, 1)[-1].strip()
    return sorted(log, key=lambda x: x["at"]), text


def companies(conn: sqlite3.Connection, day: date, drafts: Path) -> list[dict]:
    """Every company she applied to or was in touch with: its jobs, everyone she knows there with each step dated, and what
    comes next. The nearest date first, then the latest contact. People without a company come under "Company unknown"."""
    apps, people = applications(conn), tracker.list_people(conn)
    orgs = {r["id"]: r for r in conn.execute("SELECT * FROM organizations")}
    job_org = {r["id"]: r["org_id"] for r in conn.execute(
        "SELECT id, org_id FROM opportunities WHERE id IN (SELECT opportunity_id FROM events WHERE type = 'applied')")}
    touched = {p["org_id"] for p in people if p["status"] in _MESSAGED or p["li_request_at"] or p["li_accepted_at"] or p["follow_up"]}
    touched |= {job_org[a["id"]] for a in apps}
    out = []
    for oid in touched:
        o, jobs, known, dates = orgs.get(oid), [], [], []
        for a in apps:
            if job_org[a["id"]] == oid:
                meet = [r["starts_at"] for r in conn.execute(
                    "SELECT starts_at FROM interviews WHERE opportunity_id = ? ORDER BY starts_at", (a["id"],))]
                dates += [(m, f"Interview: {a['title']}") for m in meet if m[:10] >= day.isoformat()]
                jobs.append({**a, "interviews": meet})
        for p in people:
            if p["org_id"] != oid or (oid is None and not (p["status"] in _MESSAGED or p["li_request_at"] or p["li_accepted_at"])):
                continue
            log, text = _history(conn, p, drafts)
            if p["follow_up"]:
                dates.append((p["follow_up"], f"Follow up with {p['name']}"))
            if conn.execute("SELECT 1 FROM reply_hits WHERE person_id = ? AND answered_at IS NULL AND dismissed_at IS NULL", (p["id"],)).fetchone():
                dates.append((day.isoformat(), f"Answer {p['name']}"))
            elif group(p) == "new" and p["li_message_path"]:
                dates.append((day.isoformat(), f"Send {p['name']} your message"))
            known.append({**dict(p), "stage": stage(p), "log": log, "message": text})
        known.sort(key=lambda p: (p["follow_up"] is None, p["follow_up"] or "", not p["log"], p["name"]))
        past = [a["applied_on"] for a in jobs] + [x["at"] for p in known for x in p["log"]]
        at, what = min(dates, default=(None, ""))
        days = (date.fromisoformat(at[:10]) - day).days if at else None
        tags = {"due"} if days is not None and days <= 0 else {"planned"} if at else set()
        tags |= ({"applied"} if jobs else set()) | ({"messaged"} if any(p["status"] in _MESSAGED for p in known) else set())
        tags |= {"replied"} if any(p["status"] in _MESSAGED[1:] or x["what"] == "They replied" for p in known for x in p["log"]) else set()
        tags |= {"none"} if any(p["status"] == "sent" and not p["follow_up"] for p in known) else set()
        out.append({"id": oid, "name": o["name"] if o else "Company unknown", "country": (o["country"] or "") if o else "",
                    "interest": (o["interest"] or "") if o else "", "notes": (o["notes"] or "") if o else "",
                    "visa": o["hires_international"] if o else "unknown", "jobs": jobs, "people": known,
                    "next_at": at, "next": what, "days": days, "last": max(past, default=""), "tags": tags})
    out.sort(key=lambda x: x["last"], reverse=True)
    return sorted(out, key=lambda x: (x["next_at"] is None, x["next_at"] or ""))
