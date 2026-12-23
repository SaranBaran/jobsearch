"""Follow-ups after the review: long-term no-sponsor penalty and the deferred minor issues."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from jobsearch import cli, db, llm
from jobsearch.config import ROOT, settings
from jobsearch.agents import h1b, scout
from jobsearch.agents.scout_fetch import Posting

CFG = settings["scout"]
PROFILE = {                       # made-up example values
    "us_status": "f1", "work_authorized": [],
    "location_tiers": {"summer": [["north_america"]], "long": [["north_america"], ["europe", "western_europe"]]},
    "weights": {"summer": {"research": 1.0, "ngo": 1.0, "track": 1.0, "location": 1.0, "converts": 1.0, "h1b": 1.0},
                "long": {"research": 1.0, "ngo": 1.0, "track": 1.0, "location": 2.0, "converts": 1.0, "h1b": 2.0}},
    "track_order": ["ai_for_good", "cv_robotics_research", "investigative", "other"],
    "priorities": {"summer": "summer goals", "long": "long goals"},
}


def post(**kw):
    p = {"title": "Software Engineer", "text": "", "location": "Boston, MA", "org": "X", "org_type": None,
         "hires_international": "unknown", "paid": "unknown", "sponsorship_hint": None, "converts": False}
    p.update(kw)
    return p


class Base(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def save(self, **kw):
        d = dict(org="Lab", title="Summer Research Intern", location="Boston, MA", text="Summer 2027 research.",
                 url="https://ex.org/1")
        d.update(kw)
        return scout.save_posting(self.conn, Posting(**d), postings_dir=self.dir, cfg=CFG)


class PenaltyTests(unittest.TestCase):
    def test_long_us_no_sponsor_penalized(self):
        base = scout.rule_score(post(text="Full-time role."), "long", PROFILE, CFG, None)[0]
        bad, parts = scout.rule_score(post(text="Full-time role. We do not sponsor visas."), "long", PROFILE, CFG, None)
        self.assertLessEqual(bad, base * 0.5 + 1e-9)
        self.assertEqual(parts["penalty"]["factor"], 0.5)

    def test_summer_not_penalized(self):
        a = scout.rule_score(post(text="Summer 2027."), "summer", PROFILE, CFG, None)[0]
        b = scout.rule_score(post(text="Summer 2027. We do not sponsor visas."), "summer", PROFILE, CFG, None)[0]
        self.assertEqual(a, b)

    def test_factor_from_profile(self):
        prof = dict(PROFILE, long_no_sponsor_factor=0.8)
        parts = scout.rule_score(post(text="We do not sponsor visas."), "long", prof, CFG, None)[1]
        self.assertEqual(parts["penalty"]["factor"], 0.8)


class H1BMinorTests(Base):
    def test_unknown_year_does_not_win(self):
        self.conn.execute("INSERT INTO h1b_sponsors VALUES ('acme', '2025', 10, 'a.csv')")
        self.conn.execute("INSERT INTO h1b_sponsors VALUES ('acme', 'unknown', 99, 'b.csv')")
        self.assertEqual(h1b.approvals_for(self.conn, "Acme"), (10, "FY2025 (USCIS)"))

    def test_two_files_same_year_add_up(self):
        head = "Fiscal Year,Employer,Initial Approval,Continuing Approval\n"
        h1b.load_csv(self.conn, head + "2025,ACME INC,3,0\n", "2025", "part1.csv")
        h1b.load_csv(self.conn, head + "2025,Acme,4,1\n", "2025", "part2.csv")
        self.assertEqual(h1b.approvals_for(self.conn, "Acme")[0], 8)
        h1b.load_csv(self.conn, head + "2025,ACME INC,3,0\n", "2025", "part1.csv")     # reload: no doubling
        self.assertEqual(h1b.approvals_for(self.conn, "Acme")[0], 8)


class PluralTests(unittest.TestCase):
    def test_plurals_match(self):
        self.assertEqual(scout.hits("Several Labs and NGOs.", ["lab", "NGO"]), ["lab", "NGO"])
        self.assertEqual(scout.hits("Mongos", ["NGO"]), [])


class CliMinorTests(Base):
    def test_set_missing_id(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["--db", str(self.dir / "t.db"), "scout", "set", "999", "--list", "long"])
        self.assertEqual(code, 1)
        self.assertIn("No posting #999", out.getvalue())


class TermTests(Base):
    def test_term_written(self):
        self.assertEqual(scout.detect_term("Internship, Summer 2027, 10-12 weeks."), "Summer 2027")
        self.assertEqual(scout.detect_term("3-6 months, flexible start."), "3-6 months")
        self.assertEqual(scout.detect_term("Join us."), "")
        r = self.save(text="Fall 2027 research internship.")
        self.assertEqual(self.conn.execute("SELECT term FROM opportunities WHERE id=?", (r.id,)).fetchone()[0],
                         "Fall 2027")


class ReadOnlyRankTests(Base):
    def test_rank_without_write(self):
        r = self.save()
        scout.rank(self.conn, "summer", PROFILE, CFG, h1b_lookup=lambda n: None, write=False)
        row = self.conn.execute("SELECT rule_score, screen FROM opportunities WHERE id=?", (r.id,)).fetchone()
        self.assertEqual((row[0], row[1]), (None, None))


class LLMCacheTests(Base):
    def test_priorities_change_rescores(self):
        self.save()
        calls = []

        def chat(messages, **kw):
            calls.append(1)
            return json.dumps({"track": "other", "score": 5, "why": "x"})
        scout.llm_pass(self.conn, "summer", PROFILE, CFG, top_n=5, chat_fn=chat)
        scout.llm_pass(self.conn, "summer", PROFILE, CFG, top_n=5, chat_fn=chat)
        self.assertEqual(len(calls), 1)
        changed = dict(PROFILE, priorities={"summer": "new goals", "long": "long goals"})
        top = scout.rank(self.conn, "summer", changed, CFG, h1b_lookup=lambda n: None)[0]
        self.assertIsNone(top.llm_score)                   # stale score not used
        scout.llm_pass(self.conn, "summer", changed, CFG, top_n=5, chat_fn=chat)
        self.assertEqual(len(calls), 2)


class ChatCloseTests(unittest.TestCase):
    def test_own_client_closed(self):
        made = []
        real = httpx.Client

        def factory(*a, **kw):
            c = real(transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})))
            made.append(c)
            return c
        with mock.patch.object(llm.httpx, "Client", side_effect=factory):
            self.assertEqual(llm.chat([{"role": "user", "content": "hi"}]), "ok")
        self.assertTrue(made[0].is_closed)


class TrackerHelperTests(unittest.TestCase):
    def test_no_raw_opportunity_updates(self):
        src = (ROOT / "src/jobsearch/agents/scout.py").read_text()
        self.assertNotIn("UPDATE opportunities", src)


if __name__ == "__main__":
    unittest.main()
