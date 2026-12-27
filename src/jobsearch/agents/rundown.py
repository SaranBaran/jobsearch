"""Today rundown (UI part 1, task 3): picks the day's 10 jobs and reads them back for the page.

Picking rules: undecided 'shown' items from earlier days carry over first and count toward their list.
New places fill per list (targets up to the target quota, then generics; a short kind or a short list gives
its places away). A job is eligible if screen is not skip, final >= min_fit, its status is below 'applied',
its deadline has not passed, and it never had a rundown_items row (a job is never shown twice).
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from .. import tracker
from . import scout

DEFAULTS = {
    "season": [{"until": "02-28", "summer": 7, "long": 3},
               {"until": "04-30", "summer": 4, "long": 6},
               {"until": "12-31", "summer": 0, "long": 10}],
    "target_share": {"summer": 0.5, "long": 0.4},
    "min_fit": 0.3,
    "deadline_days": 14,
}
LISTS = ("summer", "long")


@dataclass
class Item:
    id: int
    opportunity_id: int
    list: str
    kind: str | None
    status: str
    org: str
    title: str
    location: str
    url: str
    deadline: str | None
    due_days: int | None
    why_fit: str
    packet_name: str | None
    error: str | None
    first_shown: str


def settings_from(profile: dict) -> dict:
    """The profile's `rundown:` block merged over the defaults (target_share merges key by key)."""
    out = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
           for k, v in DEFAULTS.items()}
    block = (profile or {}).get("rundown") or {}
    for k, v in block.items():
        if k == "target_share" and isinstance(v, dict):
            out[k].update(v)
        else:
            out[k] = v
    return out


def season_counts(day: date, rcfg: dict) -> tuple[int, int]:
    """(summer, long) places for `day`: the first season row whose `until` (MM-DD) is on or after the day."""
    rows = (rcfg or {}).get("season") or DEFAULTS["season"]
    md = f"{day.month:02d}-{day.day:02d}"
    for r in rows:
        if md <= str(r["until"]):
            return int(r["summer"]), int(r["long"])
    return int(rows[-1]["summer"]), int(rows[-1]["long"])      # past the last row: keep the last split


def target_split(n: int, share: float) -> tuple[int, int]:
    """(target, generic) places out of n; target = floor(n*share + 0.5), so halves round up."""
    t = min(n, int(n * share + 0.5))
    return t, n - t


def _due_days(deadline: str | None, day: date) -> int | None:
    """Days from `day` to an ISO YYYY-MM-DD deadline (first 10 chars); anything else is None."""
    try:
        return (date.fromisoformat(str(deadline)[:10]) - day).days
    except (ValueError, TypeError):
        return None


def _why_fit(r: "scout.Ranked") -> str:
    return r.llm_why or (r.notes[0] if r.notes else "") or r.track


def _kind(k: str | None) -> str:
    return "target" if k == "target" else "generic"          # None counts as generic


def _fill(places: int, want_t: int, want_g: int, targets: list, generics: list) -> list:
    """Take targets up to want_t, then generics up to want_g; leftover places go to whichever kind remains."""
    places = max(places, 0)
    t = targets[:min(max(want_t, 0), places)]
    g = generics[:min(max(want_g, 0), places - len(t))]
    rest = [x for x in targets[len(t):] + generics[len(g):]]
    return t + g + rest[:places - len(t) - len(g)]


def pick(conn: sqlite3.Connection, day: date, profile: dict, cfg: dict, *, rank_fn=scout.rank) -> list[Item]:
    """Make sure `day` has its rundown rows and return them. Calling it again the same day adds nothing
    that was already counted (rows first shown today count even if decided since)."""
    rcfg = settings_from(profile)
    d = day.isoformat()
    quota = dict(zip(LISTS, season_counts(day, rcfg)))
    ever = {r["opportunity_id"] for r in conn.execute("SELECT opportunity_id FROM rundown_items")}

    # Rows that already use up places: carried-over undecided ones and everything first shown today.
    used: dict[str, list] = {L: [] for L in LISTS}
    for r in conn.execute("SELECT * FROM rundown_items WHERE first_shown = ? OR (status = 'shown' AND first_shown < ?)",
                          (d, d)):
        used[r["list"]].append(r)

    # Eligible new jobs per list, best order first. A job eligible in both lists stays with summer.
    ranked, meta, seen = {}, {}, set()
    for L in LISTS:
        rows = [r for r in rank_fn(conn, L, profile, cfg, write=False)
                if r.screen != "skip" and r.final >= rcfg["min_fit"] and r.id not in ever and r.id not in seen]
        info = {m["id"]: m for m in conn.execute(
            f"SELECT id, status FROM opportunities WHERE id IN ({','.join('?' * len(rows))})",
            [r.id for r in rows])} if rows else {}
        rows = [r for r in rows if r.id in info and tracker.RANK.get(info[r.id]["status"], 0) < tracker.RANK["applied"]]
        keep = []
        for r in rows:
            due = _due_days(r.deadline, day)
            if due is not None and due < 0:
                continue                                     # deadline passed
            soon = due is not None and due <= rcfg["deadline_days"]
            keep.append((not soon, due if soon else 0, -r.final, r.id, r))
        keep.sort(key=lambda x: x[:4])
        ranked[L] = [x[4] for x in keep]
        seen |= {r.id for r in ranked[L]}

    # A short list gives its places to the other list.
    total = {L: quota[L] for L in LISTS}
    for a, b in (("summer", "long"), ("long", "summer")):
        have = len(used[a]) + len(ranked[a])
        if have < total[a]:
            total[b] += total[a] - have
            total[a] = have

    why = {}
    for L in LISTS:
        places = total[L] - len(used[L])
        want_t, want_g = target_split(total[L], rcfg["target_share"].get(L, 0.5))
        want_t -= sum(1 for r in used[L] if _kind(r["kind"]) == "target")
        want_g -= sum(1 for r in used[L] if _kind(r["kind"]) == "generic")
        targets = [r for r in ranked[L] if _kind(r.kind) == "target"]
        generics = [r for r in ranked[L] if _kind(r.kind) == "generic"]
        for r in _fill(places, want_t, want_g, targets, generics):
            cur = conn.execute("INSERT INTO rundown_items (opportunity_id, list, kind, first_shown) "
                               "VALUES (?, ?, ?, ?)", (r.id, L, _kind(r.kind), d))
            why[cur.lastrowid] = _why_fit(r)
    conn.commit()
    return _load(conn, day, why, rcfg["deadline_days"])


_SELECT = ("SELECT i.*, o.org_id, o.title, o.location, o.url, o.deadline, o.track, g.name AS org, "
           "(SELECT s.why FROM llm_scores s WHERE s.opportunity_id = i.opportunity_id AND s.list = i.list) AS llm_why "
           "FROM rundown_items i JOIN opportunities o ON o.id = i.opportunity_id "
           "LEFT JOIN organizations g ON g.id = o.org_id ")


def _item(r: sqlite3.Row, day: date, why: dict | None = None) -> Item:
    return Item(id=r["id"], opportunity_id=r["opportunity_id"], list=r["list"], kind=r["kind"], status=r["status"],
                org=r["org"] or "", title=r["title"] or "", location=r["location"] or "", url=r["url"] or "",
                deadline=r["deadline"], due_days=_due_days(r["deadline"], day),
                why_fit=(why or {}).get(r["id"]) or r["llm_why"] or r["track"] or "",
                packet_name=r["packet_name"], error=r["error"], first_shown=r["first_shown"])


def _sorted(its: list[Item], day: date, window: int) -> list[Item]:
    """Per list: due soon (by deadline) first, then carried-over rows, then the rest in the order added."""
    def key(it: Item):
        soon = it.due_days is not None and 0 <= it.due_days <= window
        return (LISTS.index(it.list), not soon, it.due_days if soon else 0, it.first_shown == day.isoformat(), it.id)
    return sorted(its, key=key)


def _load(conn, day: date, why: dict | None = None, window: int = DEFAULTS["deadline_days"]) -> list[Item]:
    """The rows pick() returns: first shown today, plus earlier ones still undecided."""
    d = day.isoformat()
    rows = conn.execute(_SELECT + "WHERE i.first_shown = ? OR (i.status = 'shown' AND i.first_shown < ?)",
                        (d, d)).fetchall()
    return _sorted([_item(r, day, why) for r in rows], day, window)


def items(conn: sqlite3.Connection, day: date) -> dict[str, list[Item]]:
    """Rows grouped by page step: decide (shown), making (making/failed), submit (ready/needs_you),
    done (applied/skipped, decided on `day`). Undecided rows from earlier days stay in their step."""
    d = day.isoformat()
    rows = conn.execute(_SELECT + "WHERE i.status NOT IN ('applied', 'skipped') "
                        "OR substr(i.decided_at, 1, 10) = ?", (d,)).fetchall()
    step = {"shown": "decide", "making": "making", "failed": "making", "ready": "submit",
            "needs_you": "submit", "applied": "done", "skipped": "done"}
    out: dict[str, list[Item]] = {"decide": [], "making": [], "submit": [], "done": []}
    for it in _sorted([_item(r, day) for r in rows], day, DEFAULTS["deadline_days"]):
        out[step[it.status]].append(it)
    return out
