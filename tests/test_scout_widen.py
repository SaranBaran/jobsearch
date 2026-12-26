"""Scout widening: equal top tracks, new keywords, big_tech weight."""
import copy
from datetime import datetime, timedelta
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from jobsearch.config import settings
from jobsearch.agents import scout, scout_profile
from jobsearch.agents import scout_sources as ss
from jobsearch.agents.scout_fetch import Posting
from tests.test_scout_sources import ImportBase

CFG = settings["scout"]
BASE = {
    "us_status": "none",
    "work_authorized": [],
    "location_tiers": {"summer": [["berlin"]], "long": [["berlin"]]},
    "weights": {"summer": {"research": 1.0, "ngo": 1.0, "track": 1.0, "location": 1.0, "converts": 0.5,
                           "h1b": 0.3, "big_tech": 0.5},
                "long": {"research": 1.0, "ngo": 1.0, "track": 1.0, "location": 1.0, "converts": 0.5, "h1b": 0.3}},
    "priorities": {"summer": "", "long": ""},
    "big_tech": ["nvidia"],
}


def profile(track_order):
    p = copy.deepcopy(BASE)
    p["track_order"] = track_order
    return p


def post(**kw):
    p = {"title": "", "text": "", "location": "", "org": "Example", "org_type": None,
         "hires_international": "unknown", "paid": "unknown", "sponsorship_hint": None, "converts": False}
    p.update(kw)
    return p


class GroupedTrackTests(unittest.TestCase):
    def test_grouped_track_order_equal_value(self):
        prof = profile([["ai_for_good", "cv_robotics_research"], "investigative", "other"])
        gfx = post(title="Computer Graphics Research Intern", text="rendering, perception")
        ai = post(title="Humanitarian AI for good Intern", text="human rights, social impact")
        for p, name in ((gfx, "cv_robotics_research"), (ai, "ai_for_good")):
            _, parts = scout.rule_score(p, "summer", prof, CFG, None)
            self.assertEqual(parts["track"]["name"], name)
            self.assertEqual(parts["track"]["value"], 1.0)

    def test_plain_track_order_still_loads(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "s.yaml"
            f.write_text("track_order: [ai_for_good, cv_robotics_research]\n")
            p = scout_profile.load_profile(f)
        self.assertEqual(p["track_order"], [["ai_for_good"], ["cv_robotics_research"]])
        self.assertEqual(scout.track_rank(p, "cv_robotics_research"), 1)
        post_ = post(title="Robotics Intern", text="robot perception")
        _, parts = scout.rule_score(post_, "summer", {**BASE, "track_order": p["track_order"]}, CFG, None)
        self.assertEqual(parts["track"]["value"], 0.75)

    def test_flat_profile_dict_still_works(self):
        # Profiles built by hand (older tests) may still have a flat list.
        _, parts = scout.rule_score(post(title="Robotics Intern", text="robot perception"), "summer",
                                    profile(["ai_for_good", "cv_robotics_research", "other"]), CFG, None)
        self.assertEqual(parts["track"]["value"], 0.75)


class KeywordTests(unittest.TestCase):
    def test_new_keywords_hit(self):
        words = CFG["tracks"]["cv_robotics_research"]
        found = scout.hits("Physical AI and neural rendering", words)
        self.assertIn("physical AI", found)
        self.assertIn("neural rendering", found)
        for w, text in (("computer graphics", "computer graphics"), ("graphics", "graphics"),
                        ("rendering", "rendering"), ("embodied AI", "embodied AI"), ("3D vision", "3D vision")):
            self.assertIn(w, scout.hits(text, words))

    def test_cpp_not_a_track_word(self):
        for words in CFG["tracks"].values():
            self.assertNotIn("C++", words)


class BigTechTests(unittest.TestCase):
    def test_big_tech_weight_summer_only(self):
        prof = profile([["ai_for_good", "cv_robotics_research"], "other"])
        kw = dict(title="Robotics Intern", text="robot perception", location="Berlin")
        big, parts = scout.rule_score(post(org="NVIDIA", **kw), "summer", prof, CFG, None)
        small, sparts = scout.rule_score(post(org="Tiny Co", **kw), "summer", prof, CFG, None)
        self.assertGreater(big, small)
        self.assertEqual(parts["big_tech"]["value"], 1.0)
        self.assertEqual(sparts["big_tech"]["value"], 0.0)
        lbig, _ = scout.rule_score(post(org="NVIDIA", **kw), "long", prof, CFG, None)
        lsmall, _ = scout.rule_score(post(org="Tiny Co", **kw), "long", prof, CFG, None)
        self.assertEqual(lbig, lsmall)

    def test_big_tech_prefix_and_suffix(self):
        prof = profile(["ai_for_good", "other"])
        prof["big_tech"] = ["google"]
        for org, v in (("Google LLC", 1.0), ("Google DeepMind", 1.0), ("Googler Labs", 0.0), ("", 0.0)):
            _, parts = scout.rule_score(post(org=org), "summer", prof, CFG, None)
            self.assertEqual(parts["big_tech"]["value"], v, org)

    def test_profile_loads_big_tech(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "s.yaml"
            f.write_text("big_tech: [Google, NVIDIA]\nweights: {summer: {big_tech: 0.5}}\n")
            p = scout_profile.load_profile(f)
            self.assertEqual(p["big_tech"], ["google", "nvidia"])
            self.assertEqual(p["weights"]["summer"]["big_tech"], 0.5)
            self.assertEqual(p["weights"]["long"]["big_tech"], 0.0)
            f.write_text("{}\n")
            self.assertEqual(scout_profile.load_profile(f)["big_tech"], [])


class JobKindTests(unittest.TestCase):
    def test_job_kind(self):
        for title, text, want in (
                ("Computer Vision Research Intern", "", "target"),
                ("Software Engineer Intern", "build APIs", "generic"),
                ("C++ Developer Intern", "", "generic"),
                ("Marketing Intern", "", None),
                ("Software Engineer Intern", "robotics perception SLAM", "target")):
            self.assertEqual(scout.job_kind(title, text, CFG), want, title)


def row(title, org, **kw):
    return Posting(org=org, title=title, location="Berlin", url=f"https://x.example/{org}/{title}".replace(" ", "-"),
                   text="", source="list", lists_hint="summer", **kw)


class KeepRowTests(unittest.TestCase):
    def test_keep_row_generic_gate(self):
        swe = "Software Engineer Intern"
        plain, allow = {"name": "a"}, {"name": "b", "allow_generic": True}
        self.assertTrue(ss.keep_row(row(swe, "Google"), plain, CFG, ["google"]))
        self.assertFalse(ss.keep_row(row(swe, "Tiny Co"), plain, CFG, ["google"]))
        self.assertTrue(ss.keep_row(row(swe, "Tiny Co"), allow, CFG, ["google"]))
        self.assertFalse(ss.keep_row(row("Marketing Intern", "Google"), allow, CFG, ["google"]))
        self.assertTrue(ss.keep_row(row("Robotics Research Intern", "Tiny Co"), plain, CFG, []))
        long_row = row("Marketing Manager", "Tiny Co")
        long_row.lists_hint = "long"
        self.assertTrue(ss.keep_row(long_row, plain, CFG, []))


class KindSavedTests(ImportBase):
    def test_kind_saved(self):
        from tests.test_scout_sources import SRC_SUMMER, SRC_LONG
        self.run_import([SRC_SUMMER, SRC_LONG])
        rows = self.conn.execute("SELECT title, posting_text, kind FROM opportunities").fetchall()
        self.assertTrue(rows)
        for r in rows:
            self.assertEqual(r["kind"], scout.job_kind(r["title"], r["posting_text"] or "", CFG), r["title"])
        self.assertTrue(any(r["kind"] == "target" for r in rows))

    def test_rank_fills_null_kind(self):
        from tests.test_scout_sources import SRC_LONG
        self.run_import([SRC_LONG])
        self.conn.execute("UPDATE opportunities SET kind = NULL")
        out = scout.rank(self.conn, "long", scout_profile.load_profile(Path(__file__).parent.parent / "config" / "scout.example.yaml"), CFG,
                         include_skipped=True)
        self.assertTrue(out)
        for r in self.conn.execute("SELECT title, posting_text, kind FROM opportunities"):
            self.assertEqual(r["kind"], scout.job_kind(r["title"], r["posting_text"] or "", CFG))
        self.assertTrue(any(o.kind for o in out))


class LongCleanupTests(unittest.TestCase):
    def test_long_skips_senior_titles(self):
        p = profile([["ai_for_good"]])
        for t in ["Senior Software Engineer", "Engineering Manager", "Director of Programs", "Head of Data",
                  "Principal Scientist", "Lead Engineer", "Staff Engineer", "Sr Engineer"]:
            r, why, _ = scout.screen(post(title=t), "long", p, CFG)
            self.assertEqual((r, why), ("skip", t))
        r, _, _ = scout.screen(post(title="Research Engineer"), "long", p, CFG)
        self.assertNotEqual(r, "skip")
        r, _, _ = scout.screen(post(title="Senior Thesis Research Intern"), "summer", p, CFG)
        self.assertNotEqual(r, "skip")

    def test_long_skips_years(self):
        p = profile([["ai_for_good"]])
        for body in ["3+ years of experience", "5 years of relevant experience", "minimum of 4 years experience",
                     "at least 3 years of professional experience"]:
            r, _, _ = scout.screen(post(title="Research Engineer", text=body), "long", p, CFG)
            self.assertEqual(r, "skip", body)
        for body in ["1-2 years of experience", "2+ years", "a 3 year project", "1-3 years of experience",
                     "0-5 years experience", "1\u20133 years of experience", "1 to 3 years of experience",
                     "We have 10 years of experience helping clients"]:
            r, _, _ = scout.screen(post(title="Research Engineer", text=body), "long", p, CFG)
            self.assertNotEqual(r, "skip", body)

    def test_long_demotes_no_tech(self):
        p = profile([["ai_for_good"]])
        p["long_no_tech_factor"] = 0.6
        base = dict(location="Berlin", text="Support our team with events and grants.")
        s1, parts = scout.rule_score(post(title="Programme Officer", **base), "long", p, CFG, None)
        self.assertEqual(parts["no_tech"], {"factor": 0.6})
        p["long_no_tech_factor"] = 1.0
        full, _ = scout.rule_score(post(title="Programme Officer", **base), "long", p, CFG, None)
        self.assertGreater(full, 0)
        self.assertAlmostEqual(s1, 0.6 * full, delta=0.06)
        s2, parts2 = scout.rule_score(post(title="Data Scientist", **base), "long", p, CFG, None)
        self.assertIsNone(parts2["no_tech"])


TIERS = {"summer": [["berlin", "london"], ["western_europe"], ["north_america"]],
         "long": [["north_america"], ["berlin", "london"]]}


class FetchTextTests(ImportBase):
    def add(self, title, location, lists, url, **kw):
        oid = self.conn.execute("INSERT INTO opportunities (title) VALUES (?)", (title,)).lastrowid
        from jobsearch import tracker
        tracker._set(self.conn, "opportunities", oid, tracker.OPP_FIELDS,
                     dict(org_id=tracker.get_or_create_org(self.conn, "Example Lab"), location=location, lists=lists, url=url, source_url=url,
                          kind=scout.job_kind(title, "", CFG), **kw))
        self.conn.commit()
        return oid

    def run_ft(self, **kw):
        prof = {"location_tiers": TIERS}
        return ss.fetch_text_priority(self.conn, self.f, prof, CFG, postings_dir=self.dir, **kw)

    def test_fetch_text_order(self):
        boston = self.add("Robotics Research Intern", "Boston, MA", "summer", "https://x.example/boston")
        berlin = self.add("Software Engineer Intern", "Berlin", "summer", "https://x.example/berlin")
        toronto = self.add("Robotics Research Intern", "Toronto, ON", "long", "https://x.example/toronto")
        london = self.add("Computer Vision Research Intern", "London", "summer", "https://x.example/london")
        self.assertEqual(self.conn.execute("SELECT kind FROM opportunities WHERE id=?", (berlin,)).fetchone()[0],
                         "generic")
        r = self.run_ft()
        self.assertEqual(r["fetched"], 4)
        self.assertEqual(self.f.seen, ["https://x.example/london", "https://x.example/berlin",
                                       "https://x.example/boston", "https://x.example/toronto"])

    def test_fetch_text_respects_limit_and_failures(self):
        li = self.add("Robotics Research Intern", "Berlin", "summer", "https://www.linkedin.com/jobs/view/1")
        a = self.add("Robotics Research Intern", "Berlin", "summer", "https://x.example/a")
        b = self.add("Robotics Research Intern", "Berlin", "summer", "https://x.example/b")
        c = self.add("Robotics Research Intern", "Berlin", "summer", "https://x.example/c")
        d = self.add("Robotics Research Intern", "Berlin", "summer", "https://x.example/d")
        recent = (datetime.now() - timedelta(days=2)).isoformat(timespec="seconds")
        self.conn.execute("UPDATE opportunities SET fetch_failed_at = ? WHERE id = ?", (recent, a))
        self.conn.commit()
        r = self.run_ft(limit=2)
        self.assertEqual(r["fetched"], 2)
        self.assertEqual((r["skipped_linkedin"], r["blocked"]), (1, 0))
        self.assertEqual(self.f.seen, ["https://x.example/b", "https://x.example/c"])
        self.assertFalse(any("linkedin.com" in u for u in self.f.seen))
        self.assertTrue(scout.hits(self.conn.execute(
            "SELECT posting_text FROM opportunities WHERE id=?", (b,)).fetchone()[0], ["research"]))
        self.assertTrue((self.dir / f"{b}.txt").exists())
        self.assertIn("Example Lab", (self.dir / f"{b}.txt").read_text())

    def test_robots_refusal_counts_as_blocked_not_linkedin(self):
        a = self.add("Robotics Research Intern", "Berlin", "summer", "https://x.example/a")
        def refuse(url, fetcher):
            raise ss.Blocked("robots.txt")
        with mock.patch.object(ss, "fetch_posting", side_effect=refuse):
            r = self.run_ft()
        self.assertEqual((r["blocked"], r["skipped_linkedin"], r["fetched"]), (1, 0, 0))

    def test_fetch_failure_marked_and_old_failure_retried(self):
        a = self.add("Robotics Research Intern", "Berlin", "summer", "https://x.example/a")
        b = self.add("Robotics Research Intern", "Berlin", "summer", "https://x.example/b")
        old = (datetime.now() - timedelta(days=9)).isoformat(timespec="seconds")
        self.conn.execute("UPDATE opportunities SET fetch_failed_at = ? WHERE id = ?", (old, b))
        self.conn.commit()
        self.f.fail.add("https://x.example/a")
        r = self.run_ft()
        self.assertEqual((r["fetched"], r["failed"]), (1, 1))
        self.assertTrue(self.conn.execute("SELECT fetch_failed_at FROM opportunities WHERE id=?", (a,)).fetchone()[0])

    def test_fetch_text_recomputes_kind(self):
        a = self.add("Software Engineer Intern", "Berlin", "summer", "https://x.example/a")
        self.assertEqual(self.conn.execute("SELECT kind FROM opportunities WHERE id=?", (a,)).fetchone()[0], "generic")
        self.f.files["https://x.example/a"] = ("<html><body><p>Computer vision and robotics research "
                                               "for a summer.</p></body></html>")
        self.run_ft()
        self.assertEqual(self.conn.execute("SELECT kind FROM opportunities WHERE id=?", (a,)).fetchone()[0], "target")


class KindFreshTests(ImportBase):
    def test_fill_path_recomputes_kind(self):
        p = Posting(org="Example Lab", title="Software Engineer Intern", location="Berlin",
                    url="https://x.example/k1", text="")
        r = scout.save_posting(self.conn, p, postings_dir=self.dir, cfg=CFG)
        kind = lambda: self.conn.execute("SELECT kind FROM opportunities WHERE id=?", (r.id,)).fetchone()[0]
        self.assertEqual(kind(), "generic")
        p.text = "Computer vision and robotics perception research."
        r2 = scout.save_posting(self.conn, p, postings_dir=self.dir, cfg=CFG)
        self.assertEqual(r2.status, "filled_text")
        self.assertEqual(kind(), "target")

    def test_rank_recomputes_stale_generic_kind(self):
        p = Posting(org="Example Lab", title="Software Engineer Intern", location="Berlin",
                    url="https://x.example/k2", text="Computer vision and robotics perception research.")
        r = scout.save_posting(self.conn, p, postings_dir=self.dir, cfg=CFG)
        self.conn.execute("UPDATE opportunities SET kind = 'generic' WHERE id = ?", (r.id,))
        self.conn.commit()
        prof = scout_profile.load_profile(Path(__file__).parent.parent / "config" / "scout.example.yaml")
        scout.rank(self.conn, "summer", prof, CFG, include_skipped=True)
        self.assertEqual(self.conn.execute("SELECT kind FROM opportunities WHERE id=?", (r.id,)).fetchone()[0], "target")


class ReclassifyTests(ImportBase):
    def add(self, source_url, manual=0):
        from jobsearch import tracker
        oid = self.conn.execute("INSERT INTO opportunities (title) VALUES ('Summer Research Fellowship')").lastrowid
        tracker._set(self.conn, "opportunities", oid, tracker.OPP_FIELDS,
                     {"lists": "long", "lists_manual": manual, "source_url": source_url})
        self.conn.commit()
        return oid

    def lists(self, i):
        return self.conn.execute("SELECT lists FROM opportunities WHERE id=?", (i,)).fetchone()[0]

    def test_reclassify_feed_rows(self):
        rw = self.add("https://reliefweb.int/job/1")
        k80 = self.add("https://jobs.80000hours.org/job/2")
        manual = self.add("https://reliefweb.int/job/3", manual=1)
        other = self.add("https://other.example/job/4")
        dry = scout.reclassify(self.conn, CFG, dry_run=True)
        self.assertEqual({d[0] for d in dry}, {rw, k80})
        self.assertEqual(self.lists(rw), "long")
        out = scout.reclassify(self.conn, CFG, dry_run=False)
        self.assertEqual(sorted(o[0] for o in out), sorted([rw, k80]))
        self.assertEqual((self.lists(rw), self.lists(k80)), ("summer", "summer"))
        self.assertEqual((self.lists(manual), self.lists(other)), ("long", "long"))

YC_PAGE = (Path(__file__).parent / "fixtures" / "scout" / "yc_jobs.html").read_text()
SRC_YC = {"name": "yc-test", "url": "https://yc.example/jobs", "format": "yc_jobs", "lists": "auto",
          "allow_generic": True}


class YCJobsTests(ImportBase):
    def test_parse_yc_jobs(self):
        ps = ss.parse_yc_jobs(YC_PAGE)
        self.assertEqual(len(ps), 4)
        senior, intern, sci, robo = ps
        self.assertEqual(senior.url, "https://www.ycombinator.com/companies/pine-park/jobs/aaa111-senior-software-engineer")
        self.assertEqual((senior.org, senior.source), ("Pine Park", "list"))
        self.assertEqual([p.lists_hint for p in ps], ["long", "summer", "long", "summer"])   # "Internship", "Intern"
        for part in ("Primary care in senior living.", "Node.js", "Postgres", "Minimum experience: 6+ years experience", "$190K - $215K"):
            self.assertIn(part, senior.text)
        # Sponsorship: raw visa text; "US citizen/visa only" also says no sponsorship so the screen sees it.
        self.assertEqual(senior.sponsorship_hint, "Visa: US citizen/visa only; no visa sponsorship")
        self.assertEqual(intern.sponsorship_hint, "Visa: US citizenship/visa not required")
        self.assertEqual(sci.sponsorship_hint, "Visa: Will sponsor")

    def test_yc_sponsorship_screen(self):
        senior, intern, sci, _ = ss.parse_yc_jobs(YC_PAGE)
        f1 = profile([["ai_for_good"]])
        f1["us_status"] = "f1"
        us = post(title="Software Engineer", location="San Francisco, CA, US", sponsorship_hint=senior.sponsorship_hint)
        r, _, notes = scout.screen(us, "summer", f1, CFG)
        self.assertEqual(r, "ok")
        self.assertIn("US: CPT needed", notes)
        r, _, _ = scout.screen(us, "long", f1, CFG)
        self.assertEqual(r, "check")
        _, parts = scout.rule_score(us, "long", f1, CFG, None)
        self.assertIsNotNone(parts["penalty"])                      # long list: no-sponsor penalty
        # "Will sponsor" is a positive H-1B signal, "not required" is not a refusal.
        self.assertGreater(scout.h1b_signal(sci.sponsorship_hint, CFG, None)[0], 0)
        r, _, _ = scout.screen(post(title="Research Scientist", location="New York, NY, US",
                                    sponsorship_hint=intern.sponsorship_hint), "long", f1, CFG)
        self.assertNotEqual(r, "skip")

    def test_yc_years_screen(self):
        senior = ss.parse_yc_jobs(YC_PAGE)[0]
        p = profile([["ai_for_good"]])
        r, why, _ = scout.screen(post(title="Research Engineer", text=senior.text), "long", p, CFG)
        self.assertEqual(r, "skip")
        self.assertIn("6+ years", why)

    def test_yc_import_generic_allowed(self):
        self.f.files[SRC_YC["url"]] = YC_PAGE
        self.run_import([SRC_YC])
        titles = {r[0] for r in self.conn.execute("SELECT title FROM opportunities")}
        self.assertIn("Software Engineer Intern", titles)          # generic title kept: allow_generic
        strict = dict(SRC_YC, name="yc-strict", allow_generic=False)
        r = self.run_import([strict], dry_run=True)
        self.assertEqual(r["per_source"]["yc-strict"]["kept"], 3)  # the generic intern is dropped

    def test_parse_yc_bad_page(self):
        with self.assertRaises(ValueError):
            ss.parse_yc_jobs("<html><body>nothing here</body></html>")
        bad = {"name": "yc-bad", "url": "https://yc.example/bad", "format": "yc_jobs", "lists": "auto"}
        self.f.files[bad["url"]] = "<html></html>"
        self.f.files[SRC_YC["url"]] = YC_PAGE
        r = self.run_import([bad, SRC_YC])
        self.assertEqual(r["failed"], ["yc-bad"])
        self.assertGreater(r["per_source"]["yc-test"]["added"], 0)


if __name__ == "__main__":
    unittest.main()
