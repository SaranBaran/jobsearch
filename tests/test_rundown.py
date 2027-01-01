"""Today rundown storage (UI part 1, task 2): migration 012 creates rundown_items and reply_hits."""
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from jobsearch import db
from jobsearch.agents import packet, rundown
from jobsearch.agents.scout import Ranked


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(str(Path(self.tmp.name) / "t.db"))
        db.migrate(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _opportunity(self):
        # Minimal opportunity row; only the NOT NULL columns of the opportunities table are needed here.
        cols = {r["name"]: r for r in self.conn.execute("PRAGMA table_info(opportunities)")}
        values = {"title": "Research Intern", "org": "Org A", "url": "https://example.org/job",
                  "list": "summer", "first_seen": "2027-01-04", "created_at": "2027-01-04"}
        names = [c for c in values if c in cols]
        self.conn.execute(
            f"INSERT INTO opportunities ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
            [values[c] for c in names])
        return self.conn.execute("SELECT id FROM opportunities ORDER BY id DESC LIMIT 1").fetchone()["id"]

    def _person(self):
        cols = {r["name"]: r for r in self.conn.execute("PRAGMA table_info(people)")}
        values = {"name": "Ada A1", "org": "Org A", "created_at": "2027-01-04"}
        names = [c for c in values if c in cols]
        self.conn.execute(
            f"INSERT INTO people ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
            [values[c] for c in names])
        return self.conn.execute("SELECT id FROM people ORDER BY id DESC LIMIT 1").fetchone()["id"]

    def test_migration_creates_tables(self):
        names = {r["name"] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("rundown_items", names)
        self.assertIn("reply_hits", names)

        # One rundown row per opportunity: a second row for the same opportunity must be rejected.
        opp = self._opportunity()
        self.conn.execute("INSERT INTO rundown_items (opportunity_id, list, first_shown) VALUES (?, 'summer', 'x')",
                          (opp,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO rundown_items (opportunity_id, list, first_shown) VALUES (?, 'long', 'y')", (opp,))

    def test_reply_hits_source_is_checked(self):
        person = self._person()
        self.conn.execute(
            "INSERT INTO reply_hits (person_id, found_at, source) VALUES (?, 'x', 'gmail')", (person,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO reply_hits (person_id, found_at, source) VALUES (?, 'x', 'linkedin')", (person,))


class PickTest(unittest.TestCase):
    """pick() with a fake rank_fn that returns hand-made Ranked rows (nothing is scored for real)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(str(Path(self.tmp.name) / "t.db"))
        db.migrate(self.conn)
        self.rows = {"summer": [], "long": []}
        self.n = 0

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def add(self, lst, kind, final=0.8, deadline=None, screen="ok", status="new", notes=None, llm_why=None):
        """Insert an opportunity and a matching Ranked row; returns the opportunity id."""
        self.n += 1
        self.conn.execute(
            "INSERT INTO opportunities (title, url, track, status, deadline) VALUES (?, ?, 'ai_for_good', ?, ?)",
            (f"Job {self.n}", f"https://example.org/{self.n}", status, deadline))
        oid = self.conn.execute("SELECT max(id) FROM opportunities").fetchone()[0]
        self.rows[lst].append(Ranked(
            id=oid, org=f"Org {self.n}", title=f"Job {self.n}", location="Berlin", deadline=deadline, lst=lst,
            screen=screen, screen_why="", notes=notes or [], track="ai_for_good", rule_score=final, llm_score=None,
            llm_track=None, llm_why=llm_why, final=final, converts=False, dupe_of=None, no_text=False,
            h1b_note=None, kind=kind))
        return oid

    def fake_rank(self, conn, lst, profile, cfg, write=True, **kw):
        assert write is False
        return sorted(self.rows[lst], key=lambda r: -r.final)

    def pick(self, day):
        return rundown.pick(self.conn, day, {}, {}, rank_fn=self.fake_rank)

    def fill(self, per_list=10):
        for lst in ("summer", "long"):
            for i in range(per_list):
                self.add(lst, "target", final=0.9 - i * 0.01)
                self.add(lst, "generic", final=0.8 - i * 0.01)

    def test_five_more_on_top_only_forms_the_app_can_fill(self):
        self.fill()
        self.pick(date(2027, 1, 4))
        self.conn.execute("UPDATE opportunities SET track = 'other'")
        before = self.conn.execute("SELECT count(*) FROM rundown_items").fetchone()[0]
        more = lambda: rundown.more(self.conn, date(2027, 1, 4), {}, {}, 5, rank_fn=self.fake_rank)
        self.assertEqual(more(), [])                       # example.org is no form the app knows
        free = [r["id"] for r in self.conn.execute("SELECT id FROM opportunities WHERE id NOT IN (SELECT opportunity_id FROM rundown_items) ORDER BY id")]
        for i in free[:7]:
            self.conn.execute("UPDATE opportunities SET url = ? WHERE id = ?", (f"https://job-boards.greenhouse.io/x/jobs/{i}", i))
        got = [self.conn.execute("SELECT opportunity_id, added FROM rundown_items WHERE id = ?", (i,)).fetchone() for i in more()]
        self.assertEqual(len(got), 5)
        self.assertTrue(all(r["added"] == 1 and r["opportunity_id"] in free[:7] for r in got))
        self.assertEqual(len(more()), 2)                   # the second click takes what is left, never the same job
        self.pick(date(2027, 1, 4))                        # and the day's own picks don't change
        self.assertEqual(self.conn.execute("SELECT count(*) FROM rundown_items").fetchone()[0], before + 7)

    def test_season_counts(self):
        rc = rundown.settings_from({})
        self.assertEqual(rundown.season_counts(date(2027, 1, 10), rc), (7, 3))
        self.assertEqual(rundown.season_counts(date(2027, 2, 28), rc), (7, 3))
        self.assertEqual(rundown.season_counts(date(2027, 3, 1), rc), (4, 6))
        self.assertEqual(rundown.season_counts(date(2027, 5, 2), rc), (0, 10))
        self.assertEqual(rundown.season_counts(date(2027, 8, 31), rc), (0, 10))
        self.assertEqual(rundown.season_counts(date(2027, 9, 1), rc), (7, 3))
        self.assertEqual(rundown.season_counts(date(2026, 12, 28), rc), (7, 3))

    def test_settings_merge_over_defaults(self):
        rc = rundown.settings_from({"rundown": {"min_fit": 0.5, "target_share": {"long": 0.2}}})
        self.assertEqual(rc["min_fit"], 0.5)
        self.assertEqual(rc["target_share"], {"summer": 0.5, "long": 0.2})
        self.assertEqual(rc["deadline_days"], 14)

    def test_target_split(self):
        for n, share, want in [(7, 0.5, (4, 3)), (3, 0.4, (1, 2)), (6, 0.4, (2, 4)), (10, 0.4, (4, 6)),
                               (0, 0.5, (0, 0))]:
            self.assertEqual(rundown.target_split(n, share), want, (n, share))

    def test_a_job_she_added_takes_no_place(self):
        mine = self.add("summer", "target", final=0.1)
        ids = [self.add("summer", "target", final=0.9 - i * 0.01) for i in range(12)]
        rundown.add(self.conn, mine, date(2027, 1, 10))
        got = [i.opportunity_id for i in self.pick(date(2027, 1, 10))]
        self.assertEqual(sorted(got), sorted([mine] + ids[:10]))

    def test_the_same_posting_saved_twice_is_one_job(self):
        url = "https://jobs.ashbyhq.com/org/abc-1"
        done, again, one, two = (self.add("summer", "target", final=9.0) for _ in range(4))
        for i, u in ((done, url), (again, url + "/application?embed=true"),
                     (one, "https://job-boards.greenhouse.io/org/jobs/7"), (two, "https://job-boards.greenhouse.io/org/jobs/7?gh_src=x")):
            self.conn.execute("UPDATE opportunities SET url = ? WHERE id = ?", (u, i))
        self.conn.execute("UPDATE opportunities SET status = 'applied' WHERE id = ?", (done,))
        self.conn.commit()
        self.assertEqual([it.opportunity_id for it in self.pick(date(2027, 1, 10))], [one])

    def test_a_form_the_app_can_fill_wins_near_ties_only(self):
        """Industry jobs with a Greenhouse / Ashby form get a small head start; "Dive deeper" jobs do not."""
        form = "https://jobs.ashbyhq.com/org/1"
        best = [self.add("summer", "target", final=8.0) for _ in range(6)]
        plain = [self.add("summer", "target", final=6.0) for _ in range(20)]
        near, far, dive = (self.add("summer", "target", final=f) for f in (5.8, 5.2, 5.8))
        for i in (near, far, dive):
            self.conn.execute("UPDATE opportunities SET url = ?, title = 'Vision Intern', track = ? WHERE id = ?",
                              (form, "ai_for_good" if i == dive else "other", i))
        self.conn.commit()
        got = {it.opportunity_id for it in self.pick(date(2027, 1, 10))}
        self.assertTrue(set(best) <= got)
        self.assertIn(near, got)
        self.assertFalse({far, dive} & got)
        self.assertTrue(got & set(plain))

    def test_jobs_she_cannot_apply_to_come_last(self):
        ids = [self.add("summer", "target", final=0.9 - i * 0.01) for i in range(12)]
        self.conn.execute("UPDATE opportunities SET posting_text = 'Eligibility: PhD student' WHERE id <= ?", (ids[2],))
        self.assertEqual([i.opportunity_id for i in self.pick(date(2027, 1, 10))], ids[3:12] + ids[:1])

    def test_a_job_outside_summer_is_never_picked(self):
        """Not even when its place stays empty. A job she might still get (degree wording) can fill it."""
        ids = [self.add("summer", "target", final=0.9 - i * 0.01) for i in range(3)]
        self.conn.execute("UPDATE opportunities SET posting_text = 'Start: January 2027, or as soon as you can' WHERE id = ?", (ids[0],))
        self.conn.execute("UPDATE opportunities SET posting_text = 'Eligibility: PhD student' WHERE id = ?", (ids[1],))
        self.assertEqual({i.opportunity_id for i in self.pick(date(2027, 1, 10))}, set(ids[1:]))

    def test_missing_text_is_read_before_choosing(self):
        ids = [self.add("summer", "target", final=0.9 - i * 0.01) for i in range(12)]
        texts = {ids[0]: "Eligibility: PhD student", ids[1]: "You must be a U.S. citizen."}
        asked = []

        def fetch(conn, opp):
            asked.append(opp["id"])
            if opp["id"] == ids[2]:
                raise packet.scout_fetch.FetchError("down")          # unknown: the job stays
            return texts.get(opp["id"], "We study meshes.")
        got = rundown.pick(self.conn, date(2027, 1, 10), {}, {"screen": {"skip": ["must be a U.S. citizen"]}},
                           rank_fn=self.fake_rank, fetch=fetch)
        self.assertEqual([i.opportunity_id for i in got], ids[2:12])
        self.assertEqual(sorted(asked), ids)                         # each posting once

    def test_reading_stops_at_the_limit(self):
        for i in range(60):
            self.add("summer", "target", final=0.9 - i * 0.001)
        asked = []

        def fetch(conn, opp):
            asked.append(opp["id"])
            return "Eligibility: PhD student"
        rundown.pick(self.conn, date(2027, 1, 10), {}, {}, rank_fn=self.fake_rank, fetch=fetch)
        self.assertEqual(len(asked), rundown.READ_LIMIT)

    def test_pick_counts_and_kinds(self):
        self.fill()
        got = self.pick(date(2027, 1, 10))
        counts = {}
        for it in got:
            counts[(it.list, it.kind)] = counts.get((it.list, it.kind), 0) + 1
        self.assertEqual(counts, {("summer", "target"): 4, ("summer", "generic"): 3,
                                  ("long", "target"): 1, ("long", "generic"): 2})

    def test_none_kind_counts_as_generic(self):
        self.add("long", None)
        got = self.pick(date(2027, 5, 2))
        self.assertEqual([(i.list, i.kind) for i in got], [("long", "generic")])

    def test_short_kind_gives_places_to_other_kind(self):
        for i in range(10):
            self.add("summer", "generic", final=0.9 - i * 0.01)
        got = self.pick(date(2027, 1, 10))
        # No targets exist and the long list is empty, so all 10 places go to summer generics.
        self.assertEqual(len(got), 10)

    def test_short_list_gives_places(self):
        for lst, n in (("summer", 2), ("long", 20)):
            for i in range(n):
                self.add(lst, "target" if i % 2 else "generic", final=0.9 - i * 0.01)
        got = self.pick(date(2027, 1, 10))
        self.assertEqual(sorted(i.list for i in got), ["long"] * 8 + ["summer"] * 2)

    def test_idempotent_and_never_twice(self):
        self.fill()
        day = date(2027, 1, 10)
        first = [i.id for i in self.pick(day)]
        self.assertEqual(len(first), 10)
        self.assertEqual([i.id for i in self.pick(day)], first)
        # Skipping one today does not refill the day, and the row still shows in the day's pick.
        self.conn.execute("UPDATE rundown_items SET status='skipped', decided_at=? WHERE id=?",
                          (day.isoformat(), first[0]))
        self.assertEqual(sorted(i.id for i in self.pick(day)), sorted(first))
        # Next day the skipped job never returns; the rest carry over.
        skipped_opp = self.conn.execute("SELECT opportunity_id FROM rundown_items WHERE id=?", (first[0],)).fetchone()[0]
        nxt = self.pick(day + timedelta(days=1))
        self.assertNotIn(skipped_opp, [i.opportunity_id for i in nxt])
        self.assertEqual(self.conn.execute(
            "SELECT count(*) FROM rundown_items WHERE opportunity_id=?", (skipped_opp,)).fetchone()[0], 1)

    def test_carry_over(self):
        self.fill()
        day1 = date(2027, 1, 10)
        day1_items = self.pick(day1)
        keep = [i.id for i in day1_items][:3]
        self.conn.execute(f"UPDATE rundown_items SET status='skipped', decided_at=? WHERE id NOT IN ({','.join('?' * 3)})",
                          (day1.isoformat(), *keep))
        day2 = self.pick(day1 + timedelta(days=1))
        self.assertEqual(len(day2), 10)
        self.assertEqual({i.id for i in day2 if i.first_shown == day1.isoformat()}, set(keep))
        # Carried-over rows come first inside their own list.
        for lst in ("summer", "long"):
            flags = [i.first_shown == day1.isoformat() for i in day2 if i.list == lst]
            self.assertEqual(flags, sorted(flags, reverse=True))

    def test_deadline_first(self):
        day = date(2027, 1, 10)
        self.add("long", "target", final=0.9)
        due = self.add("long", "target", final=0.4, deadline=(day + timedelta(days=5)).isoformat())
        self.add("long", "target", final=0.8, deadline="rolling")
        got = [i for i in self.pick(day) if i.list == "long"]
        self.assertEqual(got[0].opportunity_id, due)
        self.assertEqual(got[0].due_days, 5)
        self.assertIsNone(got[-1].due_days)

    def both(self, kind="target", final=0.8):
        """One opportunity ranked in both lists (lists = 'summer,long'); returns its id."""
        oid = self.add("summer", kind, final=final)
        r = self.rows["summer"][-1]
        self.rows["long"].append(Ranked(**{**r.__dict__, "lst": "long"}))
        return oid

    def test_overlap_job_lands_in_long_when_summer_has_no_places(self):
        oid = self.both(final=0.99)
        for i in range(10):
            self.add("long", "target", final=0.8 - i * 0.01)
        got = self.pick(date(2027, 5, 2))
        self.assertEqual(len(got), 10)
        self.assertEqual({i.list for i in got}, {"long"})
        self.assertIn(oid, [i.opportunity_id for i in got])

    def test_overlap_job_taken_by_summer_is_not_shown_twice(self):
        oid = self.both()
        got = self.pick(date(2027, 1, 10))
        self.assertEqual([(i.opportunity_id, i.list) for i in got], [(oid, "summer")])

    def test_overlap_surplus_goes_to_long(self):
        ids = [self.both(final=0.9 - i * 0.01) for i in range(10)]
        got = self.pick(date(2027, 1, 10))
        self.assertEqual(sorted(i.opportunity_id for i in got), sorted(ids))
        self.assertEqual(sum(1 for i in got if i.list == "summer"), 7)
        self.assertEqual(sum(1 for i in got if i.list == "long"), 3)

    def test_carried_order_is_deadline_then_score(self):
        day1 = date(2027, 5, 2)
        a = self.add("long", "target", final=0.5)
        b = self.add("long", "target", final=0.9)
        c = self.add("long", "target", final=0.7, deadline=(day1 + timedelta(days=60)).isoformat())
        e = self.add("long", "target", final=0.8, deadline=(day1 + timedelta(days=40)).isoformat())
        self.pick(day1)
        got = self.pick(day1 + timedelta(days=1))
        # Deadline first (earliest), then no deadline by score high to low.
        self.assertEqual([i.opportunity_id for i in got], [e, c, b, a])

    def test_stale_carried_rows_are_dropped(self):
        day1 = date(2027, 5, 2)
        applied = self.add("long", "target")
        passed = self.add("long", "target", deadline=(day1 + timedelta(days=1)).isoformat())
        closed = self.add("long", "target")
        ok = self.add("long", "target")
        self.assertEqual(len(self.pick(day1)), 4)
        self.conn.execute("UPDATE opportunities SET status='applied' WHERE id=?", (applied,))
        self.conn.execute("UPDATE opportunities SET status='rejected' WHERE id=?", (closed,))
        day2 = day1 + timedelta(days=3)                      # past `passed`'s deadline
        self.assertEqual([i.opportunity_id for i in self.pick(day2)], [ok])
        self.assertEqual([i.opportunity_id for i in rundown.items(self.conn, day2)["decide"]], [ok])
        # The rows themselves are untouched.
        self.assertEqual(self.conn.execute("SELECT count(*) FROM rundown_items WHERE status='shown'").fetchone()[0], 4)

    def test_selection_by_score_not_deadline(self):
        day = date(2027, 1, 10)
        for i in range(10):
            self.add("summer", "target", final=0.9 - i * 0.01)
        low = self.add("summer", "target", final=0.31, deadline=(day + timedelta(days=3)).isoformat())
        got = self.pick(day)
        self.assertNotIn(low, [i.opportunity_id for i in got])

    def test_due_soon_picked_row_sorts_first(self):
        day = date(2027, 1, 10)
        for i in range(5):
            self.add("summer", "target", final=0.9 - i * 0.01)
        due = self.add("summer", "target", final=0.6, deadline=(day + timedelta(days=3)).isoformat())
        got = self.pick(day)
        self.assertEqual(got[0].opportunity_id, due)

    def test_due_days_counts_from_day(self):
        day = date(2027, 1, 10)
        self.add("summer", "target", deadline=(day + timedelta(days=5)).isoformat() + "T23:59")
        got = self.pick(day)
        self.assertEqual(got[0].due_days, 5)

    def test_filters(self):
        day = date(2027, 1, 10)
        self.add("summer", "target", screen="skip")
        self.add("summer", "target", final=0.29)
        self.add("summer", "target", status="applied")
        self.add("summer", "target", deadline=(day - timedelta(days=1)).isoformat())
        ok = self.add("summer", "target", final=0.3)
        self.assertEqual([i.opportunity_id for i in self.pick(day)], [ok])

    def test_why_fit_and_item_fields(self):
        a = self.add("summer", "target", llm_why="Vision research lab")
        b = self.add("summer", "generic", notes=["Berlin"], final=0.7)
        c = self.add("summer", "generic", final=0.6)
        got = {i.opportunity_id: i for i in self.pick(date(2027, 1, 10))}
        self.assertEqual(got[a].why_fit, "Vision research lab")
        self.assertEqual(got[b].why_fit, "Berlin")
        self.assertEqual(got[c].why_fit, "AI for good")         # readable track label, not the raw id
        self.assertEqual(got[a].url, "https://example.org/1")
        self.assertEqual(got[a].status, "shown")
        # items() reads back the same stored line (one code path for the page).
        back = {i.opportunity_id: i.why_fit for i in rundown.items(self.conn, date(2027, 1, 10))["decide"]}
        self.assertEqual(back, {a: "Vision research lab", b: "Berlin", c: "AI for good"})
        stored = {r[0]: r[1] for r in self.conn.execute("SELECT opportunity_id, why_fit FROM rundown_items")}
        self.assertEqual(stored[c], "AI for good")

    def test_why_fit_old_rows_fall_back_to_track_label(self):
        a = self.add("summer", "target")
        self.pick(date(2027, 1, 10))
        self.conn.execute("UPDATE rundown_items SET why_fit = NULL")
        self.conn.execute("UPDATE opportunities SET track = 'cv_robotics_research' WHERE id = ?", (a,))
        got = rundown.items(self.conn, date(2027, 1, 10))["decide"]
        self.assertEqual(got[0].why_fit, "Vision / robotics research")
        self.assertEqual(rundown.track_label("investigative"), "Investigative / OSINT")
        self.assertEqual(rundown.track_label("other"), "General match")

    def test_pick_tolerates_row_inserted_meanwhile(self):
        """A second Start today (another request) inserted the same job after this pick read the table:
        no IntegrityError, and the row is still returned once."""
        oid = self.add("summer", "target")

        def racing_rank(conn, lst, profile, cfg, write=True, **kw):
            if lst == "summer" and not conn.execute("SELECT 1 FROM rundown_items").fetchone():
                conn.execute("INSERT INTO rundown_items (opportunity_id, list, kind, first_shown) "
                             "VALUES (?, 'summer', 'target', '2027-01-10')", (oid,))
            return self.fake_rank(conn, lst, profile, cfg, write=write)
        got = rundown.pick(self.conn, date(2027, 1, 10), {}, {}, rank_fn=racing_rank)
        self.assertEqual([i.opportunity_id for i in got], [oid])

    def test_items_groups_by_step(self):
        day = date(2027, 1, 10)
        for _ in range(5):
            self.add("summer", "target")
        ids = [i.id for i in self.pick(day)]
        for rid, st in zip(ids, ("making", "failed", "ready", "applied", "shown")):
            self.conn.execute("UPDATE rundown_items SET status=?, decided_at=? WHERE id=?", (st, day.isoformat(), rid))
        got = rundown.items(self.conn, day)
        self.assertEqual({k: len(v) for k, v in got.items()}, {"decide": 1, "making": 2, "submit": 1, "done": 1})
        # Yesterday's applied row is not on today's done list.
        later = rundown.items(self.conn, day + timedelta(days=1))
        self.assertEqual(len(later["done"]), 0)
        self.assertEqual(len(later["making"]), 2)

    def test_items_hides_ready_rows_already_applied_or_closed(self):
        day = date(2027, 1, 10)
        for _ in range(3):
            self.add("summer", "target")
        ids = [i.id for i in self.pick(day)]
        self.conn.execute("UPDATE rundown_items SET status = 'ready' WHERE id = ?", (ids[0],))
        self.conn.execute("UPDATE rundown_items SET status = 'needs_you' WHERE id = ?", (ids[1],))
        self.conn.execute("UPDATE rundown_items SET status = 'ready' WHERE id = ?", (ids[2],))
        opp = {r[0]: r[1] for r in self.conn.execute("SELECT id, opportunity_id FROM rundown_items")}
        self.conn.execute("UPDATE opportunities SET status = 'applied' WHERE id = ?", (opp[ids[0]],))
        self.conn.execute("UPDATE opportunities SET status = 'rejected' WHERE id = ?", (opp[ids[1]],))
        self.assertEqual([i.id for i in rundown.items(self.conn, day)["submit"]], [ids[2]])


class ActionsTest(unittest.TestCase):
    """approve / finish / skip / applied / reset_stale on one rundown row (borrows PickTest's helpers)."""
    NOW = datetime(2027, 1, 10, 12, 0)
    setUp, tearDown, add, fake_rank, pick = (PickTest.setUp, PickTest.tearDown, PickTest.add,
                                             PickTest.fake_rank, PickTest.pick)

    def one(self):
        self.add("summer", "target")
        return self.pick(date(2027, 1, 10))[0]

    def status(self, item_id):
        return self.conn.execute("SELECT * FROM rundown_items WHERE id = ?", (item_id,)).fetchone()

    def test_approve_twice_is_noop(self):
        it = self.one()
        self.assertTrue(rundown.approve(self.conn, it.id, "because", "typed", self.NOW))
        self.assertFalse(rundown.approve(self.conn, it.id, "because", "typed", self.NOW))
        row = self.status(it.id)
        self.assertEqual((row["status"], row["why"], row["why_source"]), ("making", "because", "typed"))
        self.assertIsNotNone(row["started_at"])

    def test_approve_after_failure_is_allowed(self):
        it = self.one()
        rundown.approve(self.conn, it.id, "w", None, self.NOW)
        rundown.finish(self.conn, it.id, packet.Result("n", None, None, "failed", ["no text."]))
        self.assertEqual(self.status(it.id)["error"], "no text.")
        self.assertTrue(rundown.approve(self.conn, it.id, "w", None, self.NOW))
        self.assertIsNone(self.status(it.id)["error"])

    def test_a_why_typed_while_the_letter_is_being_made_is_kept(self):
        it = self.one()
        rundown.approve(self.conn, it.id, "app text", "llm", self.NOW)
        self.assertFalse(rundown.approve(self.conn, it.id, "her text", "typed", self.NOW))     # already being made
        self.assertFalse(rundown.approve(self.conn, it.id, "app text 2", "llm", self.NOW, only_new=True))
        row = self.status(it.id)
        self.assertEqual((row["status"], row["why"]), ("making", "her text"))
        done = packet.Result("pk", None, None, "pass", [])
        self.assertFalse(rundown.finish(self.conn, it.id, done, why="app text"))               # made with the old text
        self.assertEqual(self.status(it.id)["status"], "making")
        self.assertTrue(rundown.finish(self.conn, it.id, done, why="her text"))
        self.assertEqual(self.status(it.id)["status"], "ready")

    def test_a_failed_change_leaves_the_job_ready_with_its_old_files(self):
        it = self.one()
        rundown.approve(self.conn, it.id, "w", "typed", self.NOW)
        rundown.finish(self.conn, it.id, packet.Result("pk", None, None, "pass", []))
        rundown.approve(self.conn, it.id, "new", "typed", self.NOW)
        rundown.finish(self.conn, it.id, packet.Result("pk", None, None, "failed", ["A fact is gone."]))
        row = self.status(it.id)
        self.assertEqual((row["status"], row["packet_name"]), ("ready", "pk"))
        self.assertIn("A fact is gone.", row["error"])
        self.assertTrue(rundown.approve(self.conn, it.id, "new", "typed", self.NOW))           # the same text can be tried again

    def test_approve_needs_you_remakes(self):
        it = self.one()
        rundown.approve(self.conn, it.id, "w", "typed", self.NOW)
        rundown.finish(self.conn, it.id, packet.Result("pk", None, None, "needs_you", ["Check the dates."]))
        self.assertTrue(rundown.approve(self.conn, it.id, "better why", "typed", self.NOW))
        row = self.status(it.id)
        self.assertEqual((row["status"], row["why"], row["error"]), ("making", "better why", None))
        rundown.finish(self.conn, it.id, packet.Result("pk", None, None, "pass", []))
        self.assertFalse(rundown.approve(self.conn, it.id, "better why", "typed", self.NOW))   # ready: same why, no remake
        self.assertTrue(rundown.approve(self.conn, it.id, "x", "typed", self.NOW))             # a changed why: made again

    def test_skip_ready_and_needs_you(self):
        for verdict in ("pass", "needs_you"):
            it = self.one() if verdict == "pass" else self.fresh()
            rundown.approve(self.conn, it.id, "w", "typed", self.NOW)
            rundown.finish(self.conn, it.id, packet.Result("pk", None, None, verdict, ["x."]))
            rundown.skip(self.conn, it.id, date(2027, 1, 10))
            self.assertEqual(self.status(it.id)["status"], "skipped")

    def test_finish_verdicts(self):
        for verdict, want in (("pass", "ready"), ("needs_you", "needs_you"), ("failed", "failed")):
            it = self.one() if verdict == "pass" else self.fresh()
            rundown.approve(self.conn, it.id, "", None, self.NOW)
            rundown.finish(self.conn, it.id, packet.Result("pk", None, None, verdict, ["a.", "b."]))
            row = self.status(it.id)
            self.assertEqual((row["status"], row["packet_name"], row["error"]), (want, "pk", "a. b."))

    def fresh(self):
        self.add("summer", "target")
        return [i for i in self.pick(date(2027, 1, 10)) if self.status(i.id)["status"] == "shown"][0]

    def test_finish_does_not_revive_skipped(self):
        it = self.one()
        rundown.approve(self.conn, it.id, "", None, self.NOW)
        rundown.skip(self.conn, it.id, date(2027, 1, 10))
        rundown.finish(self.conn, it.id, packet.Result("pk", None, None, "pass", []))
        self.assertEqual(self.status(it.id)["status"], "skipped")

    def test_skip_marks_decided(self):
        it = self.one()
        rundown.skip(self.conn, it.id, date(2027, 1, 10))
        row = self.status(it.id)
        self.assertEqual((row["status"], row["decided_at"]), ("skipped", "2027-01-10"))

    def test_applied_records_event(self):
        it = self.one()
        opp = rundown.applied(self.conn, it.id, date(2027, 1, 10), dive=False)
        self.assertEqual(opp, it.opportunity_id)
        self.assertEqual(self.status(it.id)["status"], "applied")
        self.assertEqual(self.conn.execute("SELECT status FROM opportunities WHERE id = ?", (opp,)).fetchone()[0],
                         "applied")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE type='applied' AND opportunity_id=?",
                                           (opp,)).fetchone()[0], 1)
        rundown.applied(self.conn, it.id, date(2027, 1, 10), dive=False)       # twice: still one event
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE type='applied'").fetchone()[0], 1)

    def test_reset_stale(self):
        old = self.one()
        rundown.approve(self.conn, old.id, "", None, self.NOW - timedelta(minutes=31))
        new = self.fresh()
        rundown.approve(self.conn, new.id, "", None, self.NOW - timedelta(minutes=5))
        self.assertEqual(rundown.reset_stale(self.conn, self.NOW), 1)
        row = self.status(old.id)
        self.assertEqual((row["status"], row["error"]), ("failed", "interrupted, try again"))
        self.assertEqual(self.status(new.id)["status"], "making")


if __name__ == "__main__":
    unittest.main()
