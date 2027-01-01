"""Today rundown (UI part 1, task 3): picks the day's 10 jobs and reads them back for the page.

Picking rules: undecided 'shown' items from earlier days carry over first and count toward their list.
New places fill per list (targets up to the target quota, then generics; a short kind or a short list gives
its places away). A job is eligible if screen is not skip, final >= min_fit, its status is below 'applied',
its deadline has not passed, and it never had a rundown_items row (a job is never shown twice).
A job she may not be able to apply to (agents/eligible.py: degree, work permit) is taken only when nothing else is left;
one outside summer never takes a summer place.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime

from .. import tracker
from . import eligible, formfill, packet, people, scout, scout_fetch

DEFAULTS = {
    "season": [{"until": "02-28", "summer": 7, "long": 3},
               {"until": "04-30", "summer": 4, "long": 6},
               {"until": "08-31", "summer": 0, "long": 10}],
    "target_share": {"summer": 0.5, "long": 0.4},
    "min_fit": 0.3,
    "deadline_days": 14,
}
LISTS = ("summer", "long")
FORM_BONUS = 0.5          # head start (scores run 0-10) for an industry job whose form the app can fill in
READ_LIMIT = 25           # postings read from the web per Start today (about a second each)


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
    why: str | None = None          # the Why box text (typed or Auto-filled)
    why_source: str | None = None   # 'typed' | 'llm' | None
    first: bool = False             # a company she put first (boards.first)
    letter_org: str = ""            # the company's name as letters write it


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
    """(summer, long) places for `day`: the first season row whose `until` (MM-DD) is on or after the day.
    The season is a yearly cycle, so a date after the last row's `until` wraps to the first row."""
    rows = (rcfg or {}).get("season") or DEFAULTS["season"]
    md = f"{day.month:02d}-{day.day:02d}"
    for r in rows:
        if md <= str(r["until"]):
            return int(r["summer"]), int(r["long"])
    return int(rows[0]["summer"]), int(rows[0]["long"])        # past the last row: the year wraps to the first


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


TRACK_LABELS = {"ai_for_good": "AI for good", "cv_robotics_research": "Vision / robotics research",
                "investigative": "Investigative / OSINT", "other": "General match"}


def track_label(track: str | None) -> str:
    """A scoring track id as words for the page (unknown or empty ids read as a general match)."""
    return TRACK_LABELS.get(track or "", "General match")


def _why_fit(r: "scout.Ranked") -> str:
    """The one readable line stored with the row: LLM reason, else the first note, else the track label."""
    return r.llm_why or (r.notes[0] if r.notes else "") or track_label(r.track)


_RESEARCH = re.compile(r"\b(research\w*|fellow(ship)?)\b", re.I)


def dive_reason(conn: sqlite3.Connection, opp_id: int, profile: dict) -> str | None:
    """Why this job deserves her own words and people work ("Dive deeper"), or None for a job the app can make ready
    without waiting (owner decision 2026-12-31). dive_orgs in the scout profile: organizations she named herself."""
    r = conn.execute("SELECT o.title, o.track, o.org_id, g.name AS org FROM opportunities o "
                     "LEFT JOIN organizations g ON g.id = o.org_id WHERE o.id = ?", (opp_id,)).fetchone()
    org = f" {scout._norm(r['org'] or '')} "
    if any(f" {scout._norm(str(x))} " in org for x in (profile or {}).get("dive_orgs") or []):
        return f"{r['org']} is on your list"
    if r["track"] in ("ai_for_good", "investigative"):
        return "AI for good" if r["track"] == "ai_for_good" else "Investigative work"
    if _RESEARCH.search(r["title"] or ""):
        return "Research role"
    if r["org_id"] and conn.execute("SELECT 1 FROM events WHERE org_id = ? AND type = 'sent'", (r["org_id"],)).fetchone():
        return f"You have written to someone at {r['org']}"
    return None


def _posting(url: str | None) -> str:
    """The same string for every saved link to one posting (some lists link to its /application page)."""
    return re.sub(r"/(application|apply)$", "", scout_fetch.normalize_url(url)) if (url or "").strip() else ""


def _kind(k: str | None) -> str:
    return "target" if k == "target" else "generic"          # None counts as generic


def _fill(places: int, want_t: int, want_g: int, targets: list, generics: list) -> list:
    """Take targets up to want_t, then generics up to want_g; leftover places go to whichever kind remains."""
    places = max(places, 0)
    t = targets[:min(max(want_t, 0), places)]
    g = generics[:min(max(want_g, 0), places - len(t))]
    rest = [x for x in targets[len(t):] + generics[len(g):]]
    return t + g + rest[:places - len(t) - len(g)]


def pick(conn: sqlite3.Connection, day: date, profile: dict, cfg: dict, *, rank_fn=scout.rank,
         fetch=None, extra: int = 0) -> list[Item]:
    """Make sure `day` has its rundown rows and return them. Calling it again the same day adds nothing
    that was already counted (rows first shown today count even if decided since).
    fetch(conn, opportunity row) -> posting text: reads a chosen job's missing text before it is shown
    (None = use stored text only).
    extra: see more()."""
    rcfg = settings_from(profile)
    d = day.isoformat()
    quota = dict(zip(LISTS, season_counts(day, rcfg)))
    ever = {r["opportunity_id"] for r in conn.execute("SELECT opportunity_id FROM rundown_items")}

    # Rows that already use up places: carried-over undecided ones (unless the job has since been applied to,
    # closed or passed its deadline) and everything first shown today.
    used: dict[str, list] = {L: [] for L in LISTS}
    for r in conn.execute(_SELECT + "WHERE i.first_shown = ? OR (i.status = 'shown' AND i.first_shown < ?)",
                          (d, d)):
        if not _stale(r, day) and not r["added"]:
            used[r["list"]].append(r)

    if extra:                  # on top of what is there, in the season's proportion
        summer = round(extra * quota["summer"] / (sum(quota.values()) or 1))
        quota = {"summer": len(used["summer"]) + summer, "long": len(used["long"]) + extra - summer}

    # Eligible new jobs per list, best order first. Lists overlap (a job can be in both), so nothing is removed
    # here; a job summer actually takes is removed from long below.
    # The same posting can be saved twice, from two sources: once applied to or shown, its copies stay away.
    posting = {o["id"]: (_posting(o["url"]), o["status"]) for o in conn.execute("SELECT id, url, status FROM opportunities")}
    gone = {k for i, (k, st) in posting.items() if k and (i in ever or tracker.RANK.get(st, 0) >= tracker.RANK["applied"])}

    ranked, scores = {}, {}
    fillable = {o["id"] for o in conn.execute("SELECT id, url FROM opportunities WHERE status = 'new'")
                if formfill.site(o["url"]) and not dive_reason(conn, o["id"], profile)}
    for L in LISTS:
        raw = rank_fn(conn, L, profile, cfg, write=False)
        scores.update({(L, r.id): r.final for r in raw})
        rows = [r for r in raw if r.screen != "skip" and r.final >= rcfg["min_fit"] and r.id not in ever]
        info = {m["id"]: m for m in conn.execute(
            f"SELECT id, status FROM opportunities WHERE id IN ({','.join('?' * len(rows))})",
            [r.id for r in rows])} if rows else {}
        rows = [r for r in rows if r.id in info and tracker.RANK.get(info[r.id]["status"], 0) < tracker.RANK["applied"]]
        keep, seen = [], {}
        for r in sorted(rows, key=lambda r: (-r.final, r.id)):
            key = posting[r.id][0]
            if key and (key in gone or seen.setdefault(key, r.id) != r.id):
                continue
            due = _due_days(r.deadline, day)
            if due is not None and due < 0:
                continue                                     # deadline passed
            if extra and r.id not in fillable:
                continue
            keep.append(r)
        # Selection is by score, plus FORM_BONUS for near ties; a near deadline only reorders the rows already
        # chosen (_sorted).
        ranked[L] = sorted(keep, key=lambda r: (-r.final - (FORM_BONUS if r.id in fillable else 0), r.id))

    def choose(L, total, pool):
        """The rows list L takes to reach `total` places (carried rows already count)."""
        want_t, want_g = target_split(total, rcfg["target_share"].get(L, 0.5))
        want_t -= sum(1 for r in used[L] if _kind(r["kind"]) == "target")
        want_g -= sum(1 for r in used[L] if _kind(r["kind"]) == "generic")
        return _fill(total - len(used[L]), want_t, want_g,
                     [r for r in pool if _kind(r.kind) == "target"], [r for r in pool if _kind(r.kind) == "generic"])

    def select(pools):
        """{list: the rows it takes} from these pools."""
        # A short list gives its places to the other list. Summer fills first; what it takes is no longer
        # available to long, so long's count is taken after that. Repeat until the split settles.
        total = dict(quota)
        for _ in range(3):
            have_s = len(used["summer"]) + len(pools["summer"])
            taken = {r.id for r in choose("summer", min(have_s, total["summer"]), pools["summer"])}
            have_l = len(used["long"]) + len([r for r in pools["long"] if r.id not in taken])
            new = {"summer": min(have_s, quota["summer"] + max(0, quota["long"] - have_l)),
                   "long": min(have_l, quota["long"] + max(0, quota["summer"] - have_s))}
            if new == total:
                break
            total = new
        summer_rows = choose("summer", total["summer"], pools["summer"])
        taken = {r.id for r in summer_rows}
        return {"summer": summer_rows,
                "long": choose("long", total["long"], [r for r in pools["long"] if r.id not in taken])}

    # Read each chosen posting; one she can't apply to gives its place to the next job, until all are fine.
    check = _checker(conn, profile, cfg, fetch)
    later: dict[str, list] = {L: [] for L in LISTS}
    while True:
        chosen = select(ranked)
        bad = {L: {r.id: v for r in chosen[L] if (v := check(r.id, L)) != "ok"} for L in LISTS}
        if not any(bad.values()):
            break
        for L in LISTS:
            later[L] += [r for r in ranked[L] if bad[L].get(r.id) == "later"]
            ranked[L] = [r for r in ranked[L] if r.id not in bad[L]]
    # Places still empty: the ones with a warning, best first.
    left = 0 if extra else sum(quota.values()) - sum(len(used[L]) + len(chosen[L]) for L in LISTS)
    for L in LISTS:
        for r in sorted(later[L], key=lambda r: (-r.final, r.id)):
            if left > 0 and all(r.id != x.id for rows in chosen.values() for x in rows):
                chosen[L].append(r)
                left -= 1

    for L, picked in chosen.items():
        for r in picked:
            # OR IGNORE: a second Start today running at the same time may have inserted this job already;
            # its row is read back below like any other.
            conn.execute("INSERT OR IGNORE INTO rundown_items (opportunity_id, list, kind, first_shown, why_fit, added) "
                         "VALUES (?, ?, ?, ?, ?, ?)", (r.id, L, _kind(r.kind), d, _why_fit(r), int(bool(extra))))
    conn.commit()
    return _load(conn, day, rcfg["deadline_days"], scores)


def more(conn: sqlite3.Connection, day: date, profile: dict, cfg: dict, n: int, **kw) -> list[int]:
    """n more jobs on top of the day's picks, only ones the app can prepare to the end: a form it can fill in, no
    "check first", not a Dive deeper job. Returns the new row ids (fewer when there are not enough)."""
    last = conn.execute("SELECT coalesce(max(id), 0) FROM rundown_items").fetchone()[0]
    pick(conn, day, profile, cfg, extra=n, **kw)
    return [r["id"] for r in conn.execute("SELECT id FROM rundown_items WHERE id > ? AND added = 1 ORDER BY id", (last,))]


def _checker(conn: sqlite3.Connection, profile: dict, cfg: dict, fetch):
    """check(job id, list) -> 'ok' | 'later' (she may not be able to apply) | 'never' (the full text says skip, or not summer)."""
    reads = [0]
    tried: set = set()

    def check(oid: int, lst: str) -> str:
        sql = ("SELECT o.*, g.name AS org, g.type AS org_type, g.hires_international FROM opportunities o "
               "LEFT JOIN organizations g ON g.id = o.org_id WHERE o.id = ?")
        r = conn.execute(sql, (oid,)).fetchone()
        p = scout._row_post(r, cfg)
        if fetch and not p["text"].strip() and oid not in tried and reads[0] < READ_LIMIT:
            tried.add(oid)
            reads[0] += 1
            try:
                p["text"] = fetch(conn, r)
            except (scout_fetch.FetchError, OSError):
                pass                                 # unknown stays in: the page links to the posting
        if scout.screen(p, lst, profile, cfg)[0] == "skip":
            return "never"
        cant = eligible.warnings(p, lst, profile, cfg)
        if any(w.startswith(eligible.NOT_SUMMER) for w in cant):
            return "never"
        return "later" if cant else "ok"
    return check


def warnings_for(conn: sqlite3.Connection, it: Item, profile: dict, cfg: dict) -> list[str]:
    """Why she may not be able to apply to this row's job (read from the stored posting)."""
    r = conn.execute("SELECT title, posting_text, location FROM opportunities WHERE id = ?",
                     (it.opportunity_id,)).fetchone()
    if why := scout.never_apply({"org": it.org, "title": r["title"], "text": r["posting_text"]}, profile):
        return [why]
    if not (r["posting_text"] or "").strip():
        return ["The app has not read this posting, so check who can apply"]
    return eligible.warnings({"title": r["title"], "text": r["posting_text"], "location": r["location"]},
                             it.list, profile, cfg)


_SELECT = ("SELECT i.*, o.status AS opp_status, o.org_id, o.title, o.location, o.url, o.deadline, o.track, g.name AS org, g.letter_name, "
           "EXISTS (SELECT 1 FROM boards b WHERE b.org_id = o.org_id AND b.first = 1) AS first "
           "FROM rundown_items i JOIN opportunities o ON o.id = i.opportunity_id "
           "LEFT JOIN organizations g ON g.id = o.org_id ")


def _item(r: sqlite3.Row, day: date) -> Item:
    return Item(id=r["id"], opportunity_id=r["opportunity_id"], list=r["list"], kind=r["kind"], status=r["status"],
                org=r["org"] or "", title=r["title"] or "", location=r["location"] or "", url=r["url"] or "",
                deadline=r["deadline"], due_days=_due_days(r["deadline"], day),
                why_fit=r["why_fit"] or track_label(r["track"]),      # rows from before 013 have no stored line
                packet_name=r["packet_name"], error=r["error"], first_shown=r["first_shown"],
                why=r["why"], why_source=r["why_source"], first=bool(r["first"]),
                letter_org=r["letter_name"] or r["org"] or "")


def _stale(r: sqlite3.Row, day: date) -> bool:
    """A carried-over undecided row whose job has since been applied to, closed or passed its deadline."""
    if r["status"] != "shown" or r["first_shown"] >= day.isoformat():
        return False
    due = _due_days(r["deadline"], day)
    return tracker.RANK.get(r["opp_status"], 0) >= tracker.RANK["applied"] or (due is not None and due < 0)


def _sorted(its: list[Item], day: date, window: int, scores: dict | None = None) -> list[Item]:
    """Per list: companies she put first, then due soon (by deadline) first, then carried-over rows (by deadline, none last, then current
    score; unscored last), then the rest in the order added."""
    scores = scores or {}

    def key(it: Item):
        soon = it.due_days is not None and 0 <= it.due_days <= window
        carried = it.first_shown != day.isoformat()
        sc = scores.get((it.list, it.opportunity_id))
        rest = ((it.due_days is None, it.due_days or 0, sc is None, -(sc or 0)) if carried else (False, 0, False, 0))
        return (LISTS.index(it.list), not it.first, not soon, it.due_days if soon else 0, not carried, *rest, it.id)
    return sorted(its, key=key)


def _load(conn, day: date, window: int = DEFAULTS["deadline_days"],
          scores: dict | None = None) -> list[Item]:
    """The rows pick() returns: first shown today, plus earlier ones still undecided and still open."""
    d = day.isoformat()
    rows = conn.execute(_SELECT + "WHERE i.first_shown = ? OR (i.status = 'shown' AND i.first_shown < ?)",
                        (d, d)).fetchall()
    return _sorted([_item(r, day) for r in rows if not _stale(r, day)], day, window, scores)


def items(conn: sqlite3.Connection, day: date) -> dict[str, list[Item]]:
    """Rows grouped by page step: decide (shown), making (making/failed), submit (ready/needs_you),
    done (applied/skipped, decided on `day`). Undecided rows from earlier days stay in their step."""
    d = day.isoformat()
    rows = conn.execute(_SELECT + "WHERE i.status NOT IN ('applied', 'skipped') "
                        "OR substr(i.decided_at, 1, 10) = ?", (d,)).fetchall()
    step = {"shown": "decide", "making": "making", "failed": "making", "ready": "submit",
            "needs_you": "submit", "applied": "done", "skipped": "done"}
    out: dict[str, list[Item]] = {"decide": [], "making": [], "submit": [], "done": []}
    kept = []
    for r in rows:
        if _stale(r, day):
            continue
        # A ready / needs-you row whose job was applied to elsewhere (Jobs page) or closed (rejected / offer)
        # has nothing left to submit.
        if step[r["status"]] == "submit" and tracker.RANK.get(r["opp_status"], 0) >= tracker.RANK["applied"]:
            continue
        kept.append(_item(r, day))
    for it in _sorted(kept, day, DEFAULTS["deadline_days"]):
        out[step[it.status]].append(it)
    return out


# ---- actions on one row (task 5) ----

def add(conn: sqlite3.Connection, opp_id: int, day: date) -> int:
    """She puts a job on Today herself (also one she skipped before). Returns the row id; a job that is already
    there stays as it is. It comes on top of the day's picks."""
    o = conn.execute("SELECT lists, kind FROM opportunities WHERE id = ?", (opp_id,)).fetchone()
    lst = "summer" if "summer" in (o["lists"] or "summer").split(",") else "long"
    conn.execute("INSERT INTO rundown_items (opportunity_id, list, kind, first_shown, added) VALUES (?, ?, ?, ?, 1) "
                 "ON CONFLICT (opportunity_id) DO UPDATE SET status = 'shown', first_shown = excluded.first_shown, "
                 "added = 1, decided_at = NULL, packet_name = NULL, error = NULL WHERE status = 'skipped'",
                 (opp_id, lst, _kind(o["kind"]), day.isoformat()))
    conn.commit()
    return conn.execute("SELECT id FROM rundown_items WHERE opportunity_id = ?", (opp_id,)).fetchone()["id"]


def approve(conn: sqlite3.Connection, item_id: int, why: str, why_source: str | None, now: datetime,
            only_new: bool = False, remake: bool = False) -> bool:
    """shown/failed/needs_you -> making (needs_you = "Remake" with a new why), and ready when the why changed or the last
    change failed. Else False, so a double click or a reload re-post does nothing (the caller starts the background
    packet only when this returns True). One UPDATE, so it is atomic. only_new: the app's own start, for a 'shown' row only.
    remake: also a ready row whose why is the same (the company's name in the letter changed).
    A ready row keeps its packet_name while 'making': only its letter is made again, and it can go back (finish).
    A why typed while the row is 'making' is stored; finish() then says the packet was made with an old one."""
    allowed = "status = 'shown'" if only_new else ("(status IN ('shown', 'failed', 'needs_you') OR (status = 'ready' AND "
                                                   "(COALESCE(why, '') != :why OR error IS NOT NULL OR :remake)))")
    cur = conn.execute("UPDATE rundown_items SET packet_name = CASE status WHEN 'ready' THEN packet_name END, status = 'making', "
                       f"why = :why, why_source = :src, started_at = :now, error = NULL WHERE id = :id AND {allowed}",
                       {"why": why, "src": why_source, "now": now.isoformat(timespec="seconds"), "id": item_id, "remake": remake})
    if not cur.rowcount and not only_new:
        conn.execute("UPDATE rundown_items SET why = ?, why_source = ? WHERE id = ? AND status = 'making' AND COALESCE(why, '') != ?",
                     (why, why_source, item_id, why))
    conn.commit()
    return cur.rowcount == 1


def finish(conn: sqlite3.Connection, item_id: int, res: "packet.Result", **made_with) -> bool:
    """Store a packet result: pass -> ready, needs_you -> needs_you, anything else -> failed, or back to ready with its
    old letter if it was ready before. Only a row still 'making' changes (one skipped or applied meanwhile is not revived).
    made_with: why=the text the packet was made with; False when the owner changed it since, so it must be made again."""
    status = res.verdict if res.verdict in ("pass", "needs_you") else "failed"
    problems = " ".join(res.problems) or None
    same = " AND why IS :why" if "why" in made_with else ""
    cur = conn.execute("UPDATE rundown_items SET "
                       "error = CASE WHEN :st = 'failed' AND packet_name IS NOT NULL THEN 'Your change is not in the letter yet: ' || "
                       "COALESCE(:err, 'it did not work.') || ' The CV and letter here are the ones from before.' ELSE :err END, "
                       "status = CASE WHEN :st = 'pass' OR (:st = 'failed' AND packet_name IS NOT NULL) THEN 'ready' ELSE :st END, "
                       "packet_name = CASE WHEN :st = 'failed' AND packet_name IS NOT NULL THEN packet_name ELSE :name END "
                       f"WHERE id = :id AND status = 'making'{same}",
                       {"st": status, "err": problems, "name": res.name or None, "id": item_id, "why": made_with.get("why")})
    changed = "why" in made_with and not cur.rowcount and conn.execute(
        "SELECT 1 FROM rundown_items WHERE id = ? AND status = 'making'", (item_id,)).fetchone()
    conn.commit()
    return not changed


def skip(conn: sqlite3.Connection, item_id: int, day: date) -> None:
    """Not this job: the row leaves the page (a skipped job is never shown again)."""
    conn.execute("UPDATE rundown_items SET status = 'skipped', decided_at = ? "
                 "WHERE id = ? AND status NOT IN ('applied', 'skipped')", (day.isoformat(), item_id))
    conn.commit()


def applied(conn: sqlite3.Connection, item_id: int, day: date, *, dive: bool) -> int:
    """She applied on the company's site. Logs the 'applied' event (once) and returns the opportunity id.
    `dive` is only her checkbox: the web route runs people.dive afterwards (it needs the app's draft settings)."""
    row = conn.execute("SELECT opportunity_id, status FROM rundown_items WHERE id = ?", (item_id,)).fetchone()
    if row["status"] != "applied":
        people.mark_applied(conn, row["opportunity_id"], day)
        conn.execute("UPDATE rundown_items SET status = 'applied', decided_at = ? WHERE id = ?",
                     (day.isoformat(), item_id))
        conn.commit()
    return row["opportunity_id"]


def reset_stale(conn: sqlite3.Connection, now: datetime, minutes: int = 30) -> int:
    """Rows stuck in 'making' (the server stopped mid-packet) older than `minutes` become 'failed'."""
    n = 0
    for r in conn.execute("SELECT id, started_at FROM rundown_items WHERE status = 'making'").fetchall():
        try:
            old = (now - datetime.fromisoformat(r["started_at"])).total_seconds() > minutes * 60
        except (ValueError, TypeError):
            old = True                                       # no usable start time: never leave it stuck
        if old:
            conn.execute("UPDATE rundown_items SET status = 'failed', error = 'interrupted, try again' "
                         "WHERE id = ?", (r["id"],))
            n += 1
    conn.commit()
    return n
