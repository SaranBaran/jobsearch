"""Regression tests for the final-review findings (each failed before its fix)."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from jobsearch import cli, db
from jobsearch.config import ROOT, settings
from jobsearch.agents import scout, scout_fetch as sf, scout_sources as ss
from jobsearch.agents.scout_fetch import Posting

CFG = settings["scout"]
GEO = CFG["geo"]
PROFILE = {                       # made-up example values
    "us_status": "f1", "work_authorized": [],
    "location_tiers": {"summer": [["western_europe"], ["madrid"], ["north_america"]],
                       "long": [["north_america"], ["europe", "western_europe"], ["madrid"]]},
    "weights": {"summer": {"research": 1.0, "ngo": 1.0, "track": 1.0, "location": 1.0, "converts": 1.0, "h1b": 1.0},
                "long": {"research": 1.0, "ngo": 1.0, "track": 1.0, "location": 1.0, "converts": 1.0, "h1b": 1.0}},
    "track_order": ["ai_for_good", "cv_robotics_research", "investigative", "other"],
    "priorities": {"summer": "", "long": ""},
}
REAL_FETCHER = sf.Fetcher


def post(**kw):
    p = {"title": "", "text": "", "location": "", "org": "X", "org_type": None, "hires_international": "unknown",
         "paid": "unknown", "sponsorship_hint": None, "converts": False}
    p.update(kw)
    return p


class Base(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()


def fetcher(handler):
    return REAL_FETCHER(client=httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True),
                        sleep=lambda s: None)


class WorkdayIdTests(Base):
    """#1: Workday jobReqIds are only unique per company."""

    def test_same_req_id_two_tenants(self):
        wd = json.loads((ROOT / "tests/fixtures/scout/workday.json").read_text())

        def handler(req):
            if req.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(200, json=wd)
        f = fetcher(handler)
        a = sf.fetch_posting("https://acme.wd5.myworkdayjobs.com/en-US/External/job/X/Intern_R12345", f)
        b = sf.fetch_posting("https://globex.wd1.myworkdayjobs.com/Careers/job/Y/Intern_R12345", f)
        self.assertNotEqual(a.external_id, b.external_id)
        b.org = "Globex"
        b.url = "https://globex.wd1.myworkdayjobs.com/Careers/job/Y/Intern_R12345"   # mock gave both the same link
        ra = scout.save_posting(self.conn, a, postings_dir=self.dir, cfg=CFG)
        rb = scout.save_posting(self.conn, b, postings_dir=self.dir, cfg=CFG)
        self.assertNotEqual(ra.id, rb.id)


class TextOnlyDupTests(Base):
    """#2: re-adding the same pasted text without a URL."""

    def test_same_text_no_url_is_duplicate(self):
        p = Posting(org="Lab X", title="Research Intern", location="Berlin", text="Summer 2027 research.")
        r1 = scout.save_posting(self.conn, p, postings_dir=self.dir, cfg=CFG)
        r2 = scout.save_posting(self.conn, p, postings_dir=self.dir, cfg=CFG)
        self.assertEqual((r2.status, r2.id), ("duplicate", r1.id))


class CliTextTests(Base):
    """#3: HTML pasted with --text, and a wrong path."""

    def run_cli(self, *args):
        out = io.StringIO()
        with mock.patch.dict(settings["scout"], {"postings_dir": str(self.dir / "p"),
                                                 "profile": str(ROOT / "config/scout.example.yaml")}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["--db", str(self.dir / "t.db"), *args])
        return code, out.getvalue()

    def test_html_text_is_converted(self):
        f = self.dir / "job.html"
        f.write_text("<p>Hello <b>intern</b></p><p>Summer 2027 research.</p>")
        code, out = self.run_cli("scout", "add", "--text", str(f), "--org", "Lab", "--title", "Intern")
        self.assertEqual(code, 0)
        self.conn = c = db.connect(self.dir / "t.db")
        text = c.execute("SELECT posting_text FROM opportunities").fetchone()[0]
        self.assertNotIn("<", text)
        self.assertIn("Hello intern", text)

    def test_missing_file(self):
        code, out = self.run_cli("scout", "add", "--text", "/nonexistent/job.txt", "--org", "Lab", "--title", "I")
        self.assertEqual(code, 1)
        self.assertIn("Could not read", out)


class NegationTests(unittest.TestCase):
    """#4 and #9: negated H-1B and clearance sentences."""

    def test_negated_h1b_is_not_sponsor(self):
        for t in ("H-1B sponsorship is not available for this role.",
                  "This role is not eligible for H-1B sponsorship."):
            self.assertEqual(scout.h1b_signal(t, CFG, None)[0], 0.0, t)
            self.assertEqual(scout.screen(post(text=t, location="Boston, MA"), "long", PROFILE, CFG)[0], "check", t)

    def test_no_clearance_needed_is_not_skip(self):
        self.assertNotEqual(scout.screen(post(text="No security clearance is required."), "summer", PROFILE, CFG)[0],
                            "skip")
        self.assertNotEqual(scout.screen(post(text="Ability to obtain a security clearance is a plus."), "summer",
                                         PROFILE, CFG)[0], "skip")
        self.assertEqual(scout.screen(post(text="An active security clearance is required."), "summer",
                                      PROFILE, CFG)[0], "skip")


class PlaceTests(unittest.TestCase):
    """#5: 'on' and state codes."""

    def test_on_site_is_not_canada(self):
        self.assertEqual(scout.location_tier("Hybrid - on site in Paris", PROFILE["location_tiers"]["long"], GEO), 2)

    def test_state_codes_need_comma_and_caps(self):
        self.assertFalse(scout.is_us("Milano, MI, Italy", GEO) and not scout.is_us("Ann Arbor, MI", GEO))
        self.assertFalse(scout.is_us("Toronto, ON, CA", GEO))
        self.assertTrue(scout.is_us("Ann Arbor, MI", GEO))
        self.assertTrue(scout.is_us("San Jose, CA", GEO))
        self.assertEqual(scout.location_tier("Toronto, ON", [["north_america"]], GEO), 1)
        self.assertEqual(scout.location_tier("Waterloo, ON, Canada", [["north_america"]], GEO), 1)


class BoilerplateTests(unittest.TestCase):
    """#6: EEO / degree boilerplate must not pick the track."""

    def test_swe_boilerplate_is_other(self):
        text = ("Education: BS in Computer Science. Experience with version control. Our vision is to build great "
                "software. We are committed to accessibility. Strong foundation in algorithms. We care about climate.")
        self.assertEqual(scout.best_track(text, PROFILE, CFG)[0], "other")
        self.assertEqual(scout.hits(text, CFG["signals"]["ngo"]), [])


class ListUnclearTests(Base):
    """#7: 'list unclear' must reach the screen."""

    def test_unclear_list_is_check(self):
        scout.save_posting(self.conn, Posting(org="Co", title="Research Scientist", text="We build models.",
                                              url="https://ex.org/u"), postings_dir=self.dir, cfg=CFG)
        r = scout.rank(self.conn, "summer", PROFILE, CFG, h1b_lookup=lambda n: None)[0]
        self.assertEqual(r.screen, "check")
        self.assertIn("list unclear", r.screen_why)


class FetchStarvationTests(Base):
    """#8: blocked rows don't use the fetch budget; recent failures aren't retried first."""

    class F:
        def __init__(self, files):
            self.files, self.seen = files, []

        def get_text(self, url):
            self.seen.append(url)
            if url in self.files:
                return self.files[url]
            if "blocked" in url:
                raise sf.Blocked("robots")
            return "<p>Posting text. Summer 2027 research lab.</p>"

        def get_json(self, url, method="GET", body=None):
            return json.loads(self.get_text(url))

    def test_blocked_does_not_use_budget_and_failures_skipped(self):
        md = ("| Company | Position | Location | Posting |\n|---|---|---|---|\n"
              "| A | Research Intern | Berlin | [x](https://blocked.example/1) |\n"
              "| B | Research Intern 2 | Berlin | [x](https://ok.example/2) |\n")
        src = {"name": "t", "url": "https://raw.example/t.md", "format": "markdown_table", "lists": "summer"}
        f = self.F({src["url"]: md})
        ss.import_lists(self.conn, f, [src], CFG, days=None, dry_run=False, postings_dir=self.dir, fetch_limit=1)
        n = self.conn.execute("SELECT count(*) FROM opportunities WHERE posting_text IS NOT NULL").fetchone()[0]
        self.assertEqual(n, 1)
        f.seen.clear()
        ss.import_lists(self.conn, f, [src], CFG, days=None, dry_run=False, postings_dir=self.dir, fetch_limit=5)
        self.assertNotIn("https://blocked.example/1", f.seen)


class RedirectAndBadJsonTests(unittest.TestCase):
    """Minor promoted: redirects into LinkedIn are refused; odd ATS JSON is a FetchError."""

    def test_redirect_to_linkedin_blocked(self):
        def handler(req):
            if req.url.path == "/robots.txt":
                return httpx.Response(404)
            if req.url.host == "short.example":
                return httpx.Response(302, headers={"Location": "https://www.linkedin.com/jobs/view/1"})
            return httpx.Response(200, text="linkedin page")
        with self.assertRaises(sf.Blocked):
            fetcher(handler).get_text("https://short.example/x")

    def test_bad_ats_json_is_fetcherror(self):
        def handler(req):
            if req.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(200, json=["unexpected", "list"])
        with self.assertRaises(sf.FetchError):
            sf.fetch_posting("https://boards.greenhouse.io/acme/jobs/1", fetcher(handler))


if __name__ == "__main__":
    unittest.main()
