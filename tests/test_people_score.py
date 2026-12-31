"""People finder scoring (stage 5b): role tiers, warm-link evidence, org fit, pick score. Configs built here."""
import unittest

from jobsearch import db, tracker
from jobsearch.agents import people

CFG = {
    "weights": {"role": 1.0, "fit": 1.0},
    "warm_cap": 2.5,
    "warm": {
        "alma_mater": {"weight": 1.5, "keywords": ["Example High School"], "countries": [], "manual_only": False},
        "home_country": {"weight": 1.2, "keywords": ["Example University of XX"], "countries": ["XX"],
                         "manual_only": False},
        "heritage": {"weight": 1.5, "keywords": ["heritage"], "countries": [], "manual_only": True},
        "university": {"weight": 0.6, "keywords": ["Example University"], "countries": [], "manual_only": False},
        "contact": {"weight": 0.5, "keywords": [], "countries": [], "manual_only": False},
    },
    "topic_words": ["human rights"],
}
SCOUT_PROFILE = {"track_order": ["ai_for_good", "cv_robotics_research", "investigative", "other"],
                 "location_tiers": {"summer": [["germany"], ["uk"], ["united_states"]], "long": []}}
SCOUT_CFG = {"tracks": {"cv_robotics_research": ["robotics", "computer vision", "perception"]},
             "geo": {"germany": ["germany", "berlin"], "uk": ["london"], "united_states": ["usa"]}}


class RoleTiers(unittest.TestCase):
    def test_role_tiers(self):
        self.assertEqual(people.role_tier("Professor of Computer Science"), (1.0, "lead"))
        self.assertEqual(people.role_tier("PhD student, Vision Lab"), (0.4, "student"))
        self.assertEqual(people.role_tier("Research Scientist"), (0.6, "staff"))
        self.assertEqual(people.role_tier("Communications"), (0.2, "other"))


class Evidence(unittest.TestCase):
    def test_evidence_from_keywords(self):
        ev = people.find_evidence("She attended Example High School. Now at Lab X.", "https://x.org/p", [], CFG)
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["signal"], "alma_mater")
        self.assertEqual(ev[0]["quote"], "She attended Example High School.")
        self.assertEqual(ev[0]["url"], "https://x.org/p")

    def test_evidence_from_country(self):
        ev = people.find_evidence("", "https://openalex.org/A1", ["US", "XX"], CFG)
        self.assertEqual([(e["signal"], e["source"]) for e in ev], [("home_country", "openalex")])

    def test_manual_only_never_auto(self):
        ev = people.find_evidence("Works on cultural heritage archives.", None, [], CFG)
        self.assertNotIn("heritage", [e["signal"] for e in ev])

    def test_never_from_name(self):
        self.assertEqual(people.find_evidence("Example Highschoolson", None, [], CFG), [])

    def test_warm_signals_from_evidence(self):
        ev = [{"signal": "alma_mater", "quote": "q", "url": None, "source": "candidate"},
              {"signal": "alma_mater", "quote": "q2", "url": None, "source": "page"},
              {"signal": "gone", "quote": "", "url": None, "source": "page"}]          # unknown signal: ignored
        self.assertEqual(people.warm_signals(ev, CFG), {"alma_mater": 1.5})


class Scores(unittest.TestCase):
    def test_warm_weighs_at_least_role(self):
        warm_only, _ = people.pick_score(0.2, 0.0, {"alma_mater": 1.5}, CFG)
        role_only, _ = people.pick_score(1.0, 0.0, {}, CFG)
        self.assertGreaterEqual(warm_only, role_only)

    def test_warm_cap(self):
        s, parts = people.pick_score(0.0, 0.0, {"alma_mater": 1.5, "home_country": 1.2, "heritage": 1.5,
                                                "university": 0.1}, CFG)
        self.assertAlmostEqual(s, 2.5)
        self.assertAlmostEqual(parts["warm"], 2.5)
        self.assertEqual(parts["warm_signals"]["heritage"], 1.5)


class OrgFit(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)

    def test_org_fit_uses_postings_first(self):
        org = tracker.get_or_create_org(self.conn, "Posting Lab")
        tracker.add_opportunity(self.conn, org, "Intern", rule_score=8.0)
        fit, parts = people.org_fit(self.conn, org, "nothing relevant", SCOUT_PROFILE, SCOUT_CFG, CFG)
        self.assertAlmostEqual(fit, 0.8)
        self.assertEqual(parts["from"], "postings")

    def test_org_fit_from_topic_and_location(self):
        org = tracker.get_or_create_org(self.conn, "Topic Lab", country="Germany")
        fit, parts = people.org_fit(self.conn, org, "robotics and computer vision for perception",
                                    SCOUT_PROFILE, SCOUT_CFG, CFG)
        self.assertAlmostEqual(fit, 1.0)
        self.assertEqual(parts["location_tier"], 1)

    def test_org_fit_no_org(self):
        fit, _ = people.org_fit(self.conn, None, "human rights", SCOUT_PROFILE, SCOUT_CFG, CFG)
        self.assertAlmostEqual(fit, 0.7 / 3)


class Config(unittest.TestCase):
    def test_example_config_loads_and_normalizes(self):
        from jobsearch.config import ROOT
        cfg = people.load_config(ROOT / "config" / "people.example.yaml")
        self.assertIn("weights", cfg)
        for sig in cfg["warm"].values():
            self.assertEqual(set(sig), {"weight", "keywords", "countries", "manual_only", "abroad_only", "studied_only"})
        self.assertTrue(cfg["warm"]["heritage"]["manual_only"])


if __name__ == "__main__":
    unittest.main()


class WarmRules(unittest.TestCase):
    """2026-12-24: warm links only for relevant people; an abroad_only signal only for people outside its countries."""
    CFG2 = {**CFG, "warm_min_fit": 0.3,
            "warm": {**CFG["warm"], "home_country": {**CFG["warm"]["home_country"], "abroad_only": True}}}

    def test_warm_needs_min_fit(self):
        low, parts = people.pick_score(1.0, 0.1, {"alma_mater": 1.5}, self.CFG2)
        self.assertAlmostEqual(parts["warm"], 0.0)
        ok, parts = people.pick_score(1.0, 0.3, {"alma_mater": 1.5}, self.CFG2)
        self.assertAlmostEqual(parts["warm"], 1.5)

    def test_abroad_only_skips_people_working_there(self):
        home = [{"signal": "home_country", "quote": "affiliation in XX", "url": None, "source": "openalex"}]
        there = home + [{"signal": "current_country", "quote": "XX", "url": None, "source": "openalex"}]
        abroad = home + [{"signal": "current_country", "quote": "US", "url": None, "source": "openalex"}]
        self.assertEqual(people.warm_signals(there, self.CFG2), {})
        self.assertEqual(people.warm_signals(abroad, self.CFG2), {"home_country": 1.2})
        self.assertEqual(people.warm_signals(home, self.CFG2), {"home_country": 1.2})       # location unknown: counts

    def test_latest_current_country_wins(self):
        ev = [{"signal": "home_country", "quote": "affiliation in XX", "url": None, "source": "openalex"},
              {"signal": "current_country", "quote": "US", "url": None, "source": "openalex"},
              {"signal": "current_country", "quote": "XX", "url": None, "source": "openalex"}]
        self.assertEqual(people.warm_signals(ev, self.CFG2), {})

    def test_config_reads_new_keys(self):
        import tempfile, yaml
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "p.yaml"
            p.write_text(yaml.safe_dump({"warm_min_fit": 0.4, "warm": {"x": {"weight": 1, "abroad_only": True}}}))
            cfg = people.load_config(p)
        self.assertEqual(cfg["warm_min_fit"], 0.4)
        self.assertTrue(cfg["warm"]["x"]["abroad_only"])
