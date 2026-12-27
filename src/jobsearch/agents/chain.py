"""Per-org follow-up chain (item C): state and the next due step. Never sends or drafts anything.

A chain contacts one person at an org, follows up once after followup_days, then (after
org_cooldown_days) moves on to a new person. A reply, call, offer or rejection anywhere at the org
stops it. `applied` does not: applying and keeping the contact chain going are independent.
"""
from dataclasses import dataclass
from datetime import date, timedelta

from jobsearch.config import settings

STOPPERS = {"replied", "call booked", "offer", "rejected"}


@dataclass
class Step:
    kind: str                 # 'followup' | 'new_contact'
    person_id: int | None
    due: date


def _set(conn, org_id: int, status: str, today: date, note=None, restart=False) -> None:
    started = today.isoformat()
    conn.execute(
        "INSERT INTO org_chains (org_id, status, started_at, note, updated_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(org_id) DO UPDATE SET status=excluded.status, note=excluded.note, updated_at=excluded.updated_at"
        + (", started_at=excluded.started_at" if restart else ""),
        (org_id, status, started, note, started))
    conn.commit()


def start(conn, org_id: int, today: date) -> None:
    """Start the chain. Idempotent; a given-up or stopped chain restarts from today."""
    row = conn.execute("SELECT status FROM org_chains WHERE org_id=?", (org_id,)).fetchone()
    if row and row["status"] == "active":
        return
    _set(conn, org_id, "active", today, restart=True)


def give_up(conn, org_id: int, today: date) -> None:
    _set(conn, org_id, "given_up", today, note="given up by you")


def given_up_orgs(conn) -> set[int]:
    return {r["org_id"] for r in conn.execute("SELECT org_id FROM org_chains WHERE status='given_up'")}


def stop_reason(conn, org_id: int) -> str | None:
    """First stopper event at the org (any person or job) since the chain started, or None."""
    chain = conn.execute("SELECT started_at FROM org_chains WHERE org_id=?", (org_id,)).fetchone()
    if not chain:
        return None
    marks = ",".join("?" * len(STOPPERS))
    ev = conn.execute(
        f"SELECT e.type, e.at, p.name AS person, o.title AS job FROM events e "
        f"LEFT JOIN people p ON p.id=e.person_id LEFT JOIN opportunities o ON o.id=e.opportunity_id "
        f"WHERE e.org_id=? AND e.type IN ({marks}) AND e.at>=? ORDER BY e.at, e.id LIMIT 1",
        (org_id, *sorted(STOPPERS), chain["started_at"])).fetchone()
    if not ev:
        return None
    who = ev["person"] or ev["job"] or "org"
    return f"{ev['type']} ({who}, {ev['at']})"


def _done_people(conn, org_id: int, today: date | None = None) -> set[int]:
    """People the chain leaves alone: dismissed ("Never" anywhere), or a chain pick at this org you answered
    with Not now / Never, or that expired unsent. They get no follow-up; the chain moves to a new person.
    An expired pick whose LinkedIn request you sent is not done: the request is still out (it holds the org),
    and the 21-day no-answer rule below decides."""
    return {r["id"] for r in conn.execute(
        "SELECT id FROM people WHERE org_id = ? AND pool = 'dismissed' "
        "UNION SELECT d.person_id FROM daily_picks d JOIN people p ON p.id = d.person_id "
        "WHERE d.purpose = 'chain' AND d.org_id = ? "
        "AND (d.status IN ('not_now', 'never') OR (d.status = 'expired' AND p.li_request_at IS NULL)) "
        "UNION SELECT id FROM people WHERE org_id = ? AND li_request_at IS NOT NULL AND li_accepted_at IS NULL "
        "AND li_request_at <= ?",      # LinkedIn request unanswered for 21 days: no answer, move on
        (org_id, org_id, org_id, ((today or date.today()) - timedelta(days=21)).isoformat()))}


def next_step(conn, org_id: int, today: date, reply_check=None) -> Step | None:
    """The step due today for an active chain, or None. A stopper event marks the chain stopped.
    reply_check(addresses, since) -> address | None (e.g. mailer.check_replies): an email from someone the
    chain wrote to that is not marked yet pauses the chain until you mark it."""
    row = conn.execute("SELECT status, started_at FROM org_chains WHERE org_id=?", (org_id,)).fetchone()
    if not row or row["status"] != "active":
        return None
    reason = stop_reason(conn, org_id)
    if reason:
        _set(conn, org_id, "stopped", today, note=reason)
        return None

    followup_days = settings["pacing"]["followup_days"]
    cooldown = settings["pacing"]["org_cooldown_days"]
    sent = {}   # person_id -> sent dates, oldest first
    for r in conn.execute("SELECT person_id, at FROM events WHERE org_id=? AND type='sent' "
                          "AND person_id IS NOT NULL ORDER BY at, id", (org_id,)):
        sent.setdefault(r["person_id"], []).append(date.fromisoformat(r["at"]))

    if reply_check and sent:
        marks = ",".join("?" * len(sent))
        addresses = [r["email"] for r in conn.execute(
            f"SELECT email FROM people WHERE id IN ({marks}) AND email IS NOT NULL AND email != '' ORDER BY id",
            tuple(sent))]
        # From the first message, but never before the chain (re)started: an out-of-office reply that paused
        # the chain must not pause it again after you restart it.
        since = max(min(d[0] for d in sent.values()), date.fromisoformat(row["started_at"]))
        hit = reply_check(addresses, since) if addresses else None
        if hit:
            _set(conn, org_id, "paused", today, note=f"reply found from {hit}: mark it")
            return None

    done = _done_people(conn, org_id, today)
    due_followups = []
    waiting = False
    for pid, days in sent.items():
        if len(days) == 1 and pid not in done:   # one message so far: a follow-up is owed
            due = days[0] + timedelta(days=followup_days)
            if due <= today:
                due_followups.append(Step("followup", pid, due))
            else:
                waiting = True                   # still inside the reply window
    if due_followups:
        return min(due_followups, key=lambda s: (s.due, s.person_id))
    if waiting:
        return None

    # Everyone contacted is done: next new person, org_cooldown_days after the latest message of any kind
    # (same rule as tracker.can_contact; spec timeline: sent day 0, follow-up day 10, new contact day 24).
    if sent:
        due = max(days[-1] for days in sent.values()) + timedelta(days=cooldown)
    else:
        due = date.fromisoformat(row["started_at"])
    return Step("new_contact", None, due) if due <= today else None
