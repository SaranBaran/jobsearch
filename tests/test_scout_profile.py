"""Stage 5 Scout: migration 004 and the scout profile loader (generic example file only)."""
import contextlib
import io
import unittest
from pathlib import Path

from jobsearch import db
from jobsearch.config import ROOT
from jobsearch.agents import scout_profile

NEW_COLS = {"lists", "lists_manual", "converts", "paid", "source", "source_url", "ats", "external_id",
            "posting_text", "term", "screen", "screen_why", "rule_score", "score_parts", "dupe_of",
            "dedupe_key"}
EXAMPLE = ROOT / "config" / "scout.example.yaml"


class MigrationTests(unittest.TestCase):
    def test_migration_adds_columns(self):
        conn = db.connect(":memory:")
        db.migrate(conn)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(opportunities)")}
        self.assertTrue(NEW_COLS <= cols, NEW_COLS - cols)
        tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"watch_pages", "llm_scores", "h1b_sponsors"} <= tables)
        pk = [r["name"] for r in conn.execute("PRAGMA table_info(llm_scores)") if r["pk"]]
        self.assertEqual(set(pk), {"opportunity_id", "list"})


class ProfileTests(unittest.TestCase):
    def test_profile_example_loads(self):
        p = scout_profile.load_profile(EXAMPLE)
        for k in ("us_status", "work_authorized", "location_tiers", "weights", "track_order", "priorities"):
            self.assertIn(k, p)
        for lst in ("summer", "long"):
            w = p["weights"][lst]
            self.assertEqual(set(w), {"research", "ngo", "track", "location", "converts", "h1b", "big_tech"})
            self.assertTrue(all(isinstance(v, float) and v >= 0 for v in w.values()))

    def test_profile_missing_falls_back(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            p = scout_profile.load_profile(Path("/nonexistent.yaml"))
        self.assertEqual(p, scout_profile.load_profile(EXAMPLE))
        self.assertIn("example", out.getvalue().lower())


class NeverApply(unittest.TestCase):
    PROFILE = {"never_apply": {"orgs": ["Example Arms"], "phrases": ["defense contractor"]}}

    def test_a_company_or_a_phrase_on_the_list_is_skipped_wherever_she_may_work(self):
        from jobsearch.agents import scout
        why = lambda **p: scout.screen(p, "summer", self.PROFILE, {})[:2]
        self.assertEqual(why(org="Example Arms Inc", title="Intern"), ("skip", "On your never-apply list: Example Arms"))
        self.assertEqual(why(org="Org A", title="Intern", text="Hi. We are a defense contractor. Join."),
                         ("skip", "On your never-apply list: We are a defense contractor."))
        for text in ("Compensation for paid military service", "We are not a defense contractor."):
            self.assertEqual(why(org="Org A", title="Intern", text=text)[0], "ok", text)
        self.assertIsNone(scout.never_apply({"org": "Example Arms"}, {}))


if __name__ == "__main__":
    unittest.main()
