"""Tracker service: the one place that changes org/person/opportunity state.

Design rules (why they exist):
- Every status change goes through record_event(), so the event log is the history and
  statuses can never drift from it.
- Statuses only move forward (new < drafted < sent < ...). A late "drafted" can't undo "replied".
- can_contact() is the single pacing/saturation check; agents must call it before drafting.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .config import settings

STATUSES = ("new", "drafted", "sent", "replied", "call booked", "applied", "rejected", "offer")
RANK = {s: i for i, s in enumerate(STATUSES)}
EVENT_TYPES = STATUSES[1:]
# Once any of these happens, waiting for a reply is over, so open follow-ups are closed.
ENDS_FOLLOWUP = {"replied", "call booked", "applied", "rejected", "offer"}

ORG_FIELDS = {"type", "country", "url", "notes", "hires_international", "sponsorship_notes", "extra_json",
              "in_tracker", "phone", "phone_note", "contact_email"}
PERSON_FIELDS = {"org_id", "role", "relationship", "profile_url", "email", "pasted_text", "warm",
                 "status", "last_contacted", "source_sheet", "notes", "extra_json", "salutation", "tone",
                 # stage 5b (People finder pool)
                 "pool", "is_recruiter", "found_via", "found_url", "openalex_id", "evidence_json",
                 "pick_score", "pick_parts", "in_tracker"}
OPP_FIELDS = {"org_id", "title", "level", "location", "deadline", "url", "track", "fit_score",
              "notes", "status",
              # stage 5 (Scout)
              "lists", "lists_manual", "converts", "paid", "source", "source_url", "ats", "external_id",
              "posting_text", "term", "screen", "screen_why", "rule_score", "score_parts", "dupe_of",
              "dedupe_key", "fetch_failed_at", "kind"}


def iso(d) -> str | None:
    if d is None:
        return None
    return d.isoformat() if isinstance(d, date) else str(d)


def _set(conn, table: str, row_id: int, allowed: set[str], fields: dict) -> None:
    """UPDATE only whitelisted, non-None fields (column names never come from user input)."""
    f = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not f:
        return
    sets = ", ".join(f"{k} = ?" for k in f)
    conn.execute(f"UPDATE {table} SET {sets} WHERE id = ?", (*f.values(), row_id))


# ---------- organizations / people / opportunities ----------

def get_or_create_org(conn, name: str, **fields) -> int:
    name = name.strip()
    row = conn.execute("SELECT id FROM organizations WHERE lower(name) = lower(?)", (name,)).fetchone()
    if row:
        _set(conn, "organizations", row["id"], ORG_FIELDS, fields)
        return row["id"]
    cur = conn.execute("INSERT INTO organizations (name) VALUES (?)", (name,))
    _set(conn, "organizations", cur.lastrowid, ORG_FIELDS, fields)
    return cur.lastrowid


def upsert_person(conn, name: str, org_id: int | None, **fields) -> int:
    name = name.strip()
    row = conn.execute(
        "SELECT id, status FROM people WHERE lower(name) = lower(?) AND coalesce(org_id, 0) = coalesce(?, 0)",
        (name, org_id)).fetchone()
    if row:
        # Re-imports must not move a status backwards.
        new_status = fields.get("status")
        if new_status and RANK[new_status] <= RANK[row["status"]]:
            fields = {**fields, "status": None}
        _set(conn, "people", row["id"], PERSON_FIELDS, fields)
        return row["id"]
    cur = conn.execute("INSERT INTO people (name, org_id) VALUES (?, ?)", (name, org_id))
    _set(conn, "people", cur.lastrowid, PERSON_FIELDS, fields)
    return cur.lastrowid


def add_opportunity(conn, org_id: int | None, title: str, **fields) -> int:
    cur = conn.execute("INSERT INTO opportunities (org_id, title) VALUES (?, ?)", (org_id, title.strip()))
    _set(conn, "opportunities", cur.lastrowid, OPP_FIELDS, fields)
    return cur.lastrowid


# ---------- events and follow-ups ----------

def add_followup(conn, due_at, person_id=None, org_id=None, note=None) -> None:
    due = iso(due_at)
    exists = conn.execute(
        "SELECT 1 FROM follow_ups WHERE coalesce(person_id,0)=coalesce(?,0) AND due_at=? AND done=0 "
        "AND (person_id IS NOT NULL OR coalesce(org_id,0)=coalesce(?,0))",      # two companies can share a day
        (person_id, due, org_id)).fetchone()
    if not exists:
        conn.execute("INSERT INTO follow_ups (person_id, org_id, due_at, note) VALUES (?,?,?,?)",
                     (person_id, org_id, due, note))


def record_event(conn, etype: str, *, person_id=None, opportunity_id=None, org_id=None,
                 at=None, notes=None) -> int:
    """Log an event and update statuses and follow-ups. This is how 'mark as sent' works."""
    if etype not in EVENT_TYPES:
        raise ValueError(f"unknown event type {etype!r}; expected one of {EVENT_TYPES}")
    at_d = at if isinstance(at, date) else (date.fromisoformat(at) if at else date.today())

    if person_id and org_id is None:
        org_id = conn.execute("SELECT org_id FROM people WHERE id=?", (person_id,)).fetchone()["org_id"]
    if opportunity_id and org_id is None:
        org_id = conn.execute("SELECT org_id FROM opportunities WHERE id=?", (opportunity_id,)).fetchone()["org_id"]

    cur = conn.execute(
        "INSERT INTO events (type, person_id, org_id, opportunity_id, at, notes) VALUES (?,?,?,?,?,?)",
        (etype, person_id, org_id, opportunity_id, at_d.isoformat(), notes))

    for table, row_id in (("people", person_id), ("opportunities", opportunity_id)):
        if not row_id:
            continue
        cur_status = conn.execute(f"SELECT status FROM {table} WHERE id=?", (row_id,)).fetchone()["status"]
        if RANK[etype] > RANK[cur_status]:
            conn.execute(f"UPDATE {table} SET status=? WHERE id=?", (etype, row_id))

    if person_id:
        if etype == "sent":
            conn.execute("UPDATE people SET last_contacted=? WHERE id=?", (at_d.isoformat(), person_id))
            status = conn.execute("SELECT status FROM people WHERE id=?", (person_id,)).fetchone()["status"]
            if status == "sent":  # still waiting on a reply
                days = settings["pacing"]["followup_days"]
                add_followup(conn, at_d + timedelta(days=days), person_id, org_id, "follow up if no reply")
        if etype in ENDS_FOLLOWUP:
            conn.execute("UPDATE follow_ups SET done=1 WHERE person_id=? AND done=0", (person_id,))
    conn.commit()
    return cur.lastrowid


# ---------- pacing / saturation ----------

@dataclass
class ContactCheck:
    ok: bool
    reasons: list[str] = field(default_factory=list)    # why NOT ok
    warnings: list[str] = field(default_factory=list)   # ok, but look first


def can_contact(conn, org_id: int | None, person_id: int | None = None, today: date | None = None,
                thread: bool = False) -> ContactCheck:
    """Agents must call this before drafting outreach. Blocks saturation; warns on work-auth risk.

    thread=True is for a reply in an existing conversation with this person (follow-up nudge,
    thank-you note): the org pacing rule is about NEW people at an org, so it is skipped, but only
    when the last message sent at the org went to this same person."""
    today = today or date.today()
    res = ContactCheck(ok=True)
    cooldown = settings["pacing"]["org_cooldown_days"]

    if org_id:
        row = conn.execute(
            "SELECT at, person_id FROM events WHERE org_id=? AND type='sent' ORDER BY at DESC, id DESC LIMIT 1",
            (org_id,)).fetchone()
        last = row["at"] if row else None
        same_thread = thread and person_id and row and row["person_id"] == person_id
        if last and not same_thread:
            next_ok = date.fromisoformat(last) + timedelta(days=cooldown)
            if today < next_ok:
                res.ok = False
                res.reasons.append(f"Message already sent at this org on {last}; "
                                   f"wait until {next_ok.isoformat()} ({cooldown}-day pacing).")
        org = conn.execute("SELECT name, hires_international FROM organizations WHERE id=?", (org_id,)).fetchone()
        if org and org["hires_international"] == "no":
            res.warnings.append(f"{org['name']} is marked as not hiring international students.")
        elif org and org["hires_international"] == "unknown":
            res.warnings.append(f"Work authorization / sponsorship policy at {org['name']} is not checked yet.")

    if person_id:
        p = conn.execute("SELECT status, name FROM people WHERE id=?", (person_id,)).fetchone()
        if p and p["status"] in ("rejected", "offer"):
            res.ok = False
            res.reasons.append(f"{p['name']} is already marked '{p['status']}'.")
        elif p and p["status"] == "sent":
            f = conn.execute("SELECT min(due_at) AS d FROM follow_ups WHERE person_id=? AND done=0",
                             (person_id,)).fetchone()["d"]
            if f and date.fromisoformat(f) > today:
                res.ok = False
                res.reasons.append(f"Already messaged; follow-up not due until {f}.")
    return res


# ---------- digest queries ----------

def set_followup(conn, person_id: int, due_at) -> None:
    """She picks the next follow-up date with someone herself; None = no follow-up planned."""
    conn.execute("UPDATE follow_ups SET done = 1 WHERE person_id = ? AND done = 0", (person_id,))
    if due_at:
        org = conn.execute("SELECT org_id FROM people WHERE id = ?", (person_id,)).fetchone()
        add_followup(conn, due_at, person_id, org["org_id"], "date you chose")
    conn.commit()


def move_followup(conn, followup_id: int, due_at) -> None:
    """A new date for one planned follow-up (with a person or only a company); None = done, or not needed any more."""
    if due_at:
        conn.execute("UPDATE follow_ups SET due_at = ? WHERE id = ?", (iso(due_at), followup_id))
    else:
        conn.execute("UPDATE follow_ups SET done = 1 WHERE id = ?", (followup_id,))
    conn.commit()


def followups_due(conn, today: date | None = None, within_days: int = 0) -> list[sqlite3.Row]:
    cutoff = ((today or date.today()) + timedelta(days=within_days)).isoformat()
    return conn.execute(
        """SELECT f.id, f.due_at, f.note, p.id AS person_id, p.name AS person, o.name AS org
           FROM follow_ups f LEFT JOIN people p ON p.id=f.person_id
           LEFT JOIN organizations o ON o.id=coalesce(f.org_id, p.org_id)
           WHERE f.done=0 AND f.due_at <= ? ORDER BY f.due_at""", (cutoff,)).fetchall()


def deadlines_soon(conn, today: date | None = None, days: int | None = None) -> list[sqlite3.Row]:
    today = today or date.today()
    days = days if days is not None else settings["digest"]["deadline_window_days"]
    return conn.execute(
        """SELECT op.id, op.title, op.deadline, op.status, o.name AS org
           FROM opportunities op LEFT JOIN organizations o ON o.id=op.org_id
           WHERE op.deadline BETWEEN ? AND ? AND op.status NOT IN ('rejected','offer','applied')
           ORDER BY op.deadline""",
        (today.isoformat(), (today + timedelta(days=days)).isoformat())).fetchall()


def unmessaged_contacts(conn, limit: int = 20) -> list[sqlite3.Row]:
    """People in the tracker I haven't messaged yet, warm leads first."""
    return conn.execute(
        """SELECT p.id, p.name, p.role, p.warm, o.name AS org FROM people p
           LEFT JOIN organizations o ON o.id=p.org_id
           WHERE p.status IN ('new','drafted') AND p.in_tracker = 1 ORDER BY p.warm DESC, p.id LIMIT ?""", (limit,)).fetchall()


def list_people(conn) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT p.*, o.name AS org,
                  (SELECT min(due_at) FROM follow_ups f WHERE f.person_id=p.id AND f.done=0) AS follow_up
           FROM people p LEFT JOIN organizations o ON o.id=p.org_id
           WHERE p.in_tracker = 1
           ORDER BY p.warm DESC, o.name, p.name""").fetchall()


def claim_person(conn, person_id: int) -> None:
    """You added or imported this person yourself: an ordinary contact from now on (leaves the pool)."""
    conn.execute("UPDATE people SET pool = NULL WHERE id = ?", (person_id,))
    show_in_tracker(conn, person_id)


def show_in_tracker(conn, person_id: int) -> None:
    """A pool person was picked for a day's list: from now on they (and their org) are tracker rows."""
    conn.execute("UPDATE people SET in_tracker = 1 WHERE id = ?", (person_id,))
    conn.execute("UPDATE organizations SET in_tracker = 1 WHERE id = (SELECT org_id FROM people WHERE id = ?)",
                 (person_id,))
    conn.commit()


def dumps(d: dict) -> str:
    return json.dumps(d, ensure_ascii=False)


# ---------- stage 5: Scout duplicate lookup ----------

def find_opportunity_dupes(conn, source_url: str | None, ats: str | None, external_id: str | None,
                           dedupe_key: str | None) -> dict:
    """{'hard': row or None, 'possible': row or None}.
    hard = same normalized URL or same (ats, job id): the same posting.
    possible = same org|title|location: maybe another team's identical title, so it is kept but flagged."""
    hard = None
    if ats and external_id:
        hard = conn.execute("SELECT * FROM opportunities WHERE ats = ? AND external_id = ?",
                            (ats, external_id)).fetchone()
    if hard is None and source_url:
        hard = conn.execute("SELECT * FROM opportunities WHERE source_url = ? ORDER BY id LIMIT 1",
                            (source_url,)).fetchone()
    possible = None
    if hard is None and dedupe_key:
        possible = conn.execute("SELECT * FROM opportunities WHERE dedupe_key = ? ORDER BY id LIMIT 1",
                                (dedupe_key,)).fetchone()
    return {"hard": hard, "possible": possible}


# ---------- scout widening: Gmail alert read position ----------

def get_mail_state(conn, account: str):
    """The last alert-email UID read for this account and the mailbox UIDVALIDITY it belongs to (or None)."""
    return conn.execute("SELECT * FROM mail_state WHERE account = ?", (account,)).fetchone()


def set_mail_state(conn, account: str, last_uid: int | None, uidvalidity: int | None) -> None:
    conn.execute(
        "INSERT INTO mail_state (account, last_uid, uidvalidity, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(account) DO UPDATE SET last_uid = excluded.last_uid, uidvalidity = excluded.uidvalidity, "
        "updated_at = excluded.updated_at",
        (account, last_uid, uidvalidity, datetime.now().isoformat(timespec="seconds")))
    conn.commit()
