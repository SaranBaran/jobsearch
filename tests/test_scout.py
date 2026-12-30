"""Scout pure functions: keyword matching, list sorting, screen, location tiers, rule score.

Uses the generic keyword/geo lists from config/settings.toml and a made-up profile below.
"""
import copy
import unittest

from jobsearch.config import settings
from jobsearch.agents import scout

CFG = settings["scout"]
PROFILE = {                       # made-up example values (not anyone's real goals)
    "us_status": "f1",
    "work_authorized": [],
    "location_tiers": {"summer": [["north_america"], ["paris", "madrid"], ["western_europe"]],
                       "long": [["paris", "madrid"], ["europe", "western_europe"], ["north_america"]]},
    "weights": {"summer": {"research": 2.0, "ngo": 2.0, "track": 2.0, "location": 1.0, "converts": 0.5, "h1b": 0.5},
                "long": {"h1b": 2.0, "converts": 2.0, "location": 1.5, "track": 1.0, "research": 0.5, "ngo": 0.5}},
    "track_order": ["ai_for_good", "cv_robotics_research", "investigative", "other"],
    "priorities": {"summer": "", "long": ""},
}


def post(**kw):
    p = {"title": "", "text": "", "location": "", "org": "Example", "org_type": None,
         "hires_international": "unknown", "paid": "unknown", "sponsorship_hint": None, "converts": False}
    p.update(kw)
    return p


class HitsTests(unittest.TestCase):
    def test_hits_whole_word(self):
        words = ["ROS", "NGO", "PI"]
        self.assertEqual(scout.hits("work across teams with Mongo API", words), [])
        self.assertEqual(scout.hits("ROS and an NGO; PI: Dr X", words), ["ROS", "NGO", "PI"])
        self.assertEqual(scout.hits("Research lab", ["research"]), ["research"])
        self.assertEqual(scout.hits("must be a U.S. citizen.", ["must be a U.S. citizen"]),
                         ["must be a U.S. citizen"])


class ListTests(unittest.TestCase):
    def test_classify_lists(self):
        self.assertEqual(scout.classify_lists("Summer 2027 Research Intern", "", None, CFG), ("summer", False, None))
        self.assertEqual(scout.classify_lists("Software Engineer, New Grad 2028", "", None, CFG)[0], "long")
        self.assertEqual(scout.classify_lists("Summer Intern", "Strong interns get a return offer for full-time.",
                                              None, CFG)[:2], ("summer,long", True))
        lists, conv, note = scout.classify_lists("Analyst", "", None, CFG)
        self.assertEqual((lists, conv), ("summer", False))
        self.assertIn("list unclear", note)
        self.assertEqual(scout.classify_lists("Research Intern", "", "long", CFG)[0], "long")

    def test_intern_with_full_time_hours_stays_summer(self):
        # Workday puts "Full time" (hours) on internships; that alone must not make it long-term.
        self.assertEqual(scout.classify_lists("Robotics Intern", "Full time\nSummer 2027", None, CFG)[0], "summer")

    def test_detect_paid(self):
        self.assertEqual(scout.detect_paid("This is an unpaid volunteer role with no compensation.", CFG), "no")
        self.assertEqual(scout.detect_paid("Monthly stipend of EUR 2,000.", CFG), "yes")
        self.assertEqual(scout.detect_paid("Join us.", CFG), "unknown")


class ScreenTests(unittest.TestCase):
    def test_screen_us_f1(self):
        p = post(text="Great team. We will not sponsor visas for this role.", location="Boston, MA")
        r, why, notes = scout.screen(p, "summer", PROFILE, CFG)
        self.assertEqual(r, "ok")
        self.assertIn("will not sponsor", why)
        self.assertIn("US: CPT needed", notes)
        r, why, notes = scout.screen(p, "long", PROFILE, CFG)
        self.assertEqual(r, "check")
        self.assertIn("US: OPT only, no H-1B later", notes)

    def test_screen_citizen_only(self):
        p = post(text="Applicants must be a U.S. citizen.", location="Austin, TX")
        self.assertEqual(scout.screen(p, "summer", PROFILE, CFG)[0], "skip")
        self.assertEqual(scout.screen(p, "long", PROFILE, CFG)[0], "skip")
        citizen = dict(PROFILE, us_status="citizen")
        self.assertEqual(scout.screen(p, "summer", citizen, CFG)[0], "ok")

    def test_screen_list_hint_citizenship(self):
        p = post(location="Austin, TX", sponsorship_hint="U.S. Citizenship is Required")
        self.assertEqual(scout.screen(p, "summer", PROFILE, CFG)[0], "skip")

    def test_screen_abroad(self):
        p = post(text="Right to work in the UK required.", location="London, UK")
        self.assertEqual(scout.screen(p, "summer", PROFILE, CFG)[0], "check")
        uk = dict(PROFILE, work_authorized=["uk"])
        self.assertEqual(scout.screen(p, "summer", uk, CFG)[0], "ok")

    def test_screen_grad_and_term(self):
        self.assertEqual(scout.screen(post(text="PhD students only."), "summer", PROFILE, CFG)[0], "check")
        self.assertEqual(scout.screen(post(title="Fall 2027 internship"), "summer", PROFILE, CFG)[0], "check")
        self.assertEqual(scout.screen(post(text="3-6 months, flexible start."), "summer", PROFILE, CFG)[0], "ok")
        self.assertEqual(scout.screen(post(text="Join our lab."), "summer", PROFILE, CFG)[0], "ok")

    def test_screen_unpaid_long(self):
        self.assertEqual(scout.screen(post(paid="no"), "long", PROFILE, CFG)[0], "check")
        self.assertEqual(scout.screen(post(paid="no"), "summer", PROFILE, CFG)[0], "ok")

    def test_screen_hires_international_no(self):
        r, why, _ = scout.screen(post(hires_international="no"), "summer", PROFILE, CFG)
        self.assertEqual(r, "skip")
        self.assertEqual(why, "org does not hire internationally (tracker)")


class LocationTests(unittest.TestCase):
    def test_location_tier(self):
        geo = CFG["geo"]
        s, l = PROFILE["location_tiers"]["summer"], PROFILE["location_tiers"]["long"]
        self.assertEqual(scout.location_tier("Toronto, ON", s, geo), 1)
        self.assertEqual(scout.location_tier("Paris, France", s, geo), 2)
        self.assertEqual(scout.location_tier("Zurich", s, geo), 3)
        self.assertIsNone(scout.location_tier("Remote", s, geo))
        self.assertEqual(scout.location_tier("Madrid, Spain; Boston, MA", s, geo), 1)   # best place wins
        self.assertEqual(scout.location_tier("Madrid, Spain; Boston, MA", l, geo), 1)
        self.assertEqual(scout.location_tier("Warsaw, Poland", l, geo), 2)
        self.assertEqual(scout.location_tier("New York, NY", l, geo), 3)
        self.assertIsNone(scout.location_tier("Barcelona, Spain", [["north_america"]], geo))


class ScoreTests(unittest.TestCase):
    def score(self, p, lst, h1b=None):
        return scout.rule_score(p, lst, PROFILE, CFG, h1b)

    def test_rule_score_orders(self):
        lab = post(title="Computer Vision Research Intern",
                   text="Join our robotics lab. Publish papers on perception research.", location="Berlin, Germany")
        eng = post(title="Computer Vision Engineer Intern", text="Ship image features for ads.",
                   location="New York, NY")
        self.assertGreater(self.score(lab, "summer")[0], self.score(eng, "summer")[0])
        ngo = post(title="Research Intern", text="A human rights NGO. Research on humanitarian data.",
                   location="London, UK")
        swe = post(title="Software Engineering Intern", text="Build backend services.", location="Paris, France")
        self.assertGreater(self.score(ngo, "summer")[0], self.score(swe, "summer")[0])
        base = post(title="Software Engineer", text="Build things.", location="Boston, MA")
        spons = post(title="Software Engineer", text="Build things. H-1B visa sponsorship available.",
                     location="Boston, MA")
        self.assertGreater(self.score(spons, "long")[0], self.score(base, "long")[0])
        for p in (lab, eng, ngo, swe, base, spons):
            for lst in ("summer", "long"):
                s, parts = self.score(p, lst)
                self.assertTrue(0 <= s <= 10)
                self.assertIn("tier", parts["location"])

    def test_no_sponsor_sentence_is_not_h1b(self):
        p = post(title="Engineer", text="We do not sponsor H-1B visas.", location="Boston, MA")
        self.assertEqual(self.score(p, "long")[1]["h1b"]["value"], 0)

    def test_h1b_history_counts(self):
        p = post(title="Engineer", text="Build.", location="Boston, MA")
        self.assertEqual(self.score(p, "long", 42)[1]["h1b"]["value"], 1)
        self.assertEqual(self.score(p, "long", 3)[1]["h1b"]["value"], 0.6)

    def test_rule_score_no_text(self):
        s, parts = self.score(post(title="Robotics Research Intern"), "summer")
        self.assertGreater(s, 0)
        self.assertTrue(parts["no_text"])

    def test_title_from_another_field_counts_half(self):
        """Robotics words in the text don't make a data-labelling or lab-bench job a match."""
        text = "Join our robotics lab. Computer vision and perception research."
        for lst in ("summer", "long"):
            fits, _ = self.score(post(title="Robotics Engineer", text=text), lst)
            for t in ("Robotics Data Annotator", "Robot Operator", "Robotics Engineer, Microbiology", "Robotics Technician"):
                s, parts = self.score(post(title=t, text=text), lst)
                self.assertAlmostEqual(s, fits / 2, delta=0.11, msg=t)
                self.assertTrue(parts["off_field"]["words"], t)
        self.assertIsNone(self.score(post(title="Robotics Engineer", text="Work with operators and technicians."), "long")[1]["off_field"])

    def test_zero_weights(self):
        prof = copy.deepcopy(PROFILE)
        prof["weights"]["summer"] = {k: 0.0 for k in prof["weights"]["summer"]}
        self.assertEqual(scout.rule_score(post(title="x"), "summer", prof, CFG, None)[0], 0.0)


if __name__ == "__main__":
    unittest.main()


# ---------- Task 4: storage and duplicates ----------
import tempfile
from pathlib import Path

from jobsearch import db
from jobsearch.agents.scout_fetch import Posting


class StoreBase(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def save(self, p, **kw):
        return scout.save_posting(self.conn, p, postings_dir=self.dir, **kw)

    def count(self):
        return self.conn.execute("SELECT count(*) FROM opportunities").fetchone()[0]


def gp(**kw):
    d = dict(org="Example Lab", title="Summer Research Intern", location="Berlin, Germany",
             text="Research on robots. Summer 2027.", url="https://ex.org/jobs/1", source="paste")
    d.update(kw)
    return Posting(**d)


class StoreTests(StoreBase):
    def test_dedupe_key(self):
        self.assertEqual(scout.dedupe_key("Acme, Inc.", " Research  Intern ", "Berlin"),
                         scout.dedupe_key("ACME", "research intern", "berlin"))

    def test_save_new(self):
        r = self.save(gp())
        self.assertEqual(r.status, "new")
        row = self.conn.execute("SELECT * FROM opportunities WHERE id=?", (r.id,)).fetchone()
        self.assertEqual(row["source"], "paste")
        self.assertEqual(row["lists"], "summer")
        self.assertEqual(row["status"], "new")
        self.assertTrue(row["dedupe_key"])
        self.assertTrue((self.dir / f"{r.id}.txt").exists())
        self.assertIn("Research on robots", (self.dir / f"{r.id}.txt").read_text())
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events").fetchone()[0], 0)

    def test_same_url_is_duplicate(self):
        first = self.save(gp())
        r = self.save(gp(url="https://www.ex.org/jobs/1?utm_source=x", title="Other title"))
        self.assertEqual((r.status, r.existing_id), ("duplicate", first.id))
        self.assertEqual(self.count(), 1)

    def test_same_ats_id_is_duplicate(self):
        first = self.save(gp(ats="greenhouse", external_id="55"))
        r = self.save(gp(url="https://other.example/55", ats="greenhouse", external_id="55", title="X"))
        self.assertEqual((r.status, r.existing_id), ("duplicate", first.id))

    def test_fills_missing_text(self):
        first = self.save(gp(text=""))
        self.assertFalse((self.dir / f"{first.id}.txt").exists())
        r = self.save(gp(text="Now with text."))
        self.assertEqual((r.status, r.id), ("filled_text", first.id))
        row = self.conn.execute("SELECT posting_text FROM opportunities WHERE id=?", (first.id,)).fetchone()
        self.assertEqual(row[0], "Now with text.")
        self.assertTrue((self.dir / f"{first.id}.txt").exists())

    def test_possible_duplicate(self):
        first = self.save(gp())
        r = self.save(gp(url="https://ex.org/jobs/2"))
        self.assertEqual(r.status, "possible_duplicate")
        self.assertEqual(r.existing_id, first.id)
        row = self.conn.execute("SELECT dupe_of FROM opportunities WHERE id=?", (r.id,)).fetchone()
        self.assertEqual(row[0], first.id)

    def test_manual_lists_kept(self):
        first = self.save(gp())
        scout.set_lists(self.conn, first.id, "long")
        self.save(gp(text=""))
        row = self.conn.execute("SELECT lists, lists_manual FROM opportunities WHERE id=?", (first.id,)).fetchone()
        self.assertEqual((row[0], row[1]), ("long", 1))

    def test_lists_override_and_hint(self):
        r = self.save(gp(url="https://ex.org/a"), lists="summer,long")
        self.assertEqual(self.conn.execute("SELECT lists FROM opportunities WHERE id=?", (r.id,)).fetchone()[0],
                         "summer,long")
        r = self.save(gp(url="https://ex.org/b", title="Engineer", lists_hint="long", location="Boston"))
        self.assertEqual(self.conn.execute("SELECT lists FROM opportunities WHERE id=?", (r.id,)).fetchone()[0],
                         "long")

    def test_idempotent_twice(self):
        ps = [gp(url=f"https://ex.org/jobs/{i}", title=f"Intern {i}") for i in range(3)]
        for _ in range(2):
            for p in ps:
                self.save(p)
        self.assertEqual(self.count(), 3)


# ---------- Task 5: ranking ----------
from jobsearch import tracker


class RankTests(StoreBase):
    def rank(self, lst, cfg=CFG, **kw):
        return scout.rank(self.conn, lst, PROFILE, cfg, h1b_lookup=lambda n: None, **kw)

    def test_rank_orders_and_skips_last(self):
        self.save(gp(url="https://ex.org/good", title="Computer Vision Research Intern",
                     text="Robotics lab research, publish papers. Summer 2027."))
        self.save(gp(url="https://ex.org/mid", title="Software Intern", text="Build tools. Summer 2027.",
                     location="Paris"))
        self.save(gp(url="https://ex.org/cit", title="Research Intern", location="Austin, TX",
                     text="Robotics research lab. Must be a U.S. citizen. Summer 2027."))
        titles = [r.title for r in self.rank("summer")]
        self.assertEqual(titles, ["Computer Vision Research Intern", "Software Intern"])
        allr = self.rank("summer", include_skipped=True)
        self.assertEqual(allr[-1].title, "Research Intern")
        self.assertEqual(allr[-1].screen, "skip")

    def test_rank_per_list(self):
        self.save(gp(title="Summer Robotics Intern", text="Summer 2027. Return offer for full-time.",
                     location="Boston, MA"))
        s, l = self.rank("summer"), self.rank("long")
        self.assertEqual(len(s), 1)
        self.assertEqual(len(l), 1)
        self.assertTrue(s[0].converts)
        self.assertNotEqual(s[0].final, l[0].final)

    def test_rank_recomputes(self):
        self.save(gp(title="Widget Intern", text="We make widgets. Summer 2027."))
        before = self.rank("summer")[0].rule_score
        cfg = copy.deepcopy(CFG)
        cfg["tracks"]["ai_for_good"] = list(cfg["tracks"]["ai_for_good"]) + ["widgets"]
        self.assertGreater(self.rank("summer", cfg=cfg)[0].rule_score, before)

    def test_llm_score_used_when_fresh(self):
        r = self.save(gp())
        text = self.conn.execute("SELECT posting_text FROM opportunities WHERE id=?", (r.id,)).fetchone()[0]
        self.conn.execute("INSERT INTO llm_scores (opportunity_id, list, score, track, why, model, text_hash, at, "
                          "prompt_hash) VALUES (?, 'summer', 9.9, 'ai_for_good', 'fits', 'm', ?, 'now', ?)",
                          (r.id, scout.text_hash(text), scout.prompt_key("summer", PROFILE)))
        self.assertEqual(self.rank("summer")[0].final, 9.9)
        self.conn.execute("UPDATE opportunities SET posting_text = 'changed' WHERE id=?", (r.id,))
        top = self.rank("summer")[0]
        self.assertEqual(top.final, top.rule_score)

    def test_imported_row_no_text(self):
        org = tracker.get_or_create_org(self.conn, "Old Org")
        tracker.add_opportunity(self.conn, org, "Robotics Research Intern")
        top = self.rank("summer")
        self.assertEqual(len(top), 1)
        self.assertTrue(top[0].no_text)

    def test_rank_excludes_closed_statuses(self):
        r = self.save(gp())
        self.conn.execute("UPDATE opportunities SET status='rejected' WHERE id=?", (r.id,))
        self.assertEqual(self.rank("summer"), [])

    def test_rank_writes_back(self):
        r = self.save(gp())
        self.rank("summer")
        row = self.conn.execute("SELECT screen, rule_score, fit_score, score_parts FROM opportunities WHERE id=?",
                                (r.id,)).fetchone()
        self.assertEqual(row["screen"], "ok")
        self.assertIsNotNone(row["rule_score"])
        self.assertIn("summer", row["score_parts"])


class RankH1BTests(StoreBase):
    def test_rank_uses_uscis_by_default(self):
        self.save(gp(org="Acme Robotics Inc.", title="Software Engineer", text="Build robots. Full-time.",
                     location="Boston, MA", url="https://ex.org/acme"))
        self.conn.execute("INSERT INTO h1b_sponsors VALUES ('acme robotics', '2025', 42, 'USCIS')")
        top = scout.rank(self.conn, "long", PROFILE, CFG)[0]
        self.assertEqual(top.h1b_note, "H-1B: 42 approvals FY2025 (USCIS)")


class SmokeFindingTests(unittest.TestCase):
    """Bugs found by the Task 10 smoke test on real list data."""

    def test_sponsorship_available_is_not_check(self):
        p = post(text="H-1B sponsorship available; OPT/CPT candidates welcome.", location="Palo Alto, CA")
        self.assertEqual(scout.screen(p, "summer", PROFILE, CFG)[0], "ok")
        self.assertEqual(scout.screen(p, "long", PROFILE, CFG)[0], "ok")

    def test_notes_not_repeated(self):
        p = post(text="We will not sponsor. Must be authorized to work in the US.", location="SF")
        notes = scout.screen(p, "summer", PROFILE, CFG)[2]
        self.assertEqual(notes.count("US: CPT needed"), 1)

    def test_conversion_in_title_is_not_ft(self):
        self.assertFalse(scout.classify_lists("Data Conversion Analyst", "", None, CFG)[1])
        self.assertTrue(scout.classify_lists("Summer Intern", "Possible conversion to full-time.", None, CFG)[1])
