"""Public GitHub job lists: parsing the SimplifyJobs JSON and README tables, filtering, importing. No network."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from jobsearch import db
from jobsearch.config import settings
from jobsearch.agents import scout_sources as ss
from jobsearch.agents.scout_fetch import FetchError, Posting

FIX = Path(__file__).parent / "fixtures" / "scout"
CFG = settings["scout"]
SIMPLIFY = json.loads((FIX / "simplify_listings.json").read_text())
README = (FIX / "readme_table.md").read_text()


class FakeFetcher:
    """Serves list files by URL; posting pages give simple text; `fail` URLs raise FetchError."""

    def __init__(self, files, fail=()):
        self.files, self.fail, self.seen = files, set(fail), []

    def get_text(self, url):
        self.seen.append(url)
        if url in self.fail:
            raise FetchError("down")
        if url in self.files:
            return self.files[url]
        return f"<html><body><p>Posting at {url}. Summer 2027 research.</p></body></html>"

    def get_json(self, url, method="GET", body=None):
        return json.loads(self.get_text(url))


SRC_SUMMER = {"name": "simplify-summer", "url": "https://raw.example/simplify.json", "format": "simplify_json",
              "lists": "summer"}
SRC_LONG = {"name": "simplify-long", "url": "https://raw.example/newgrad.json", "format": "simplify_json",
            "lists": "long"}
SRC_MD = {"name": "speedy", "url": "https://raw.example/readme.md", "format": "markdown_table", "lists": "summer"}


class ParseTests(unittest.TestCase):
    def test_parse_simplify(self):
        ps = ss.parse_simplify_json(SIMPLIFY, "summer")
        titles = [p.title for p in ps]
        self.assertNotIn("Robotics Intern", titles)          # inactive
        self.assertEqual(len([p for p in ps if p.org == "Hidden Co"]), 0)   # not visible
        swe = next(p for p in ps if p.org == "Ads Inc")
        self.assertEqual(swe.location, "New York, NY; Remote")
        d = next(p for p in ps if p.org == "Defense Co")
        self.assertEqual(d.sponsorship_hint, "U.S. Citizenship is Required")
        self.assertEqual(d.lists_hint, "summer")
        self.assertEqual(d.source, "list")
        self.assertEqual(d.posted, "2026-12-23")

    def test_parse_simplify_summer_term_filter(self):
        # A summer list keeps only Summer 2027 rows (or rows with no term).
        ps = ss.parse_simplify_json(SIMPLIFY, "summer")
        self.assertNotIn("Fall Co", [p.org for p in ps])

    def test_parse_markdown(self):
        ps = ss.parse_markdown_table(README, "summer")
        self.assertEqual([(p.org, p.title) for p in ps],
                         [("Example AI", "Robotics Research Intern - 2027"), ("Example AI", "Perception Intern"),
                          ("Other Org", "Data Intern")])
        self.assertEqual(ps[1].url, "https://jobs.example.com/per-2")
        self.assertEqual(ps[2].location, "Toronto, ON")


class ImportBase(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.f = FakeFetcher({SRC_SUMMER["url"]: json.dumps(SIMPLIFY), SRC_LONG["url"]: json.dumps(SIMPLIFY),
                              SRC_MD["url"]: README})

    def tearDown(self):
        self.tmp.cleanup()

    def run_import(self, sources, **kw):
        kw.setdefault("days", None)
        kw.setdefault("dry_run", False)
        return ss.import_lists(self.conn, self.f, sources, CFG, postings_dir=self.dir, **kw)

    def orgs(self):
        return {r[0] for r in self.conn.execute(
            "SELECT g.name FROM opportunities o JOIN organizations g ON g.id = o.org_id")}


class ImportTests(ImportBase):
    def test_import_summer_filter(self):
        r = self.run_import([SRC_SUMMER])
        self.assertIn("Vision Lab Co", self.orgs())
        self.assertNotIn("Ads Inc", self.orgs())               # generic SWE title, summer list
        self.assertEqual(r["per_source"]["simplify-summer"]["added"], 2)   # Vision Lab Co, Defense Co

    def test_import_long_keeps_all(self):
        self.run_import([SRC_LONG])
        self.assertTrue({"Vision Lab Co", "Ads Inc", "Defense Co"} <= self.orgs())
        lists = {r[0] for r in self.conn.execute("SELECT lists FROM opportunities")}
        self.assertTrue(all("long" in x for x in lists))

    def test_import_dry_run_saves_nothing(self):
        r = self.run_import([SRC_SUMMER], dry_run=True)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM opportunities").fetchone()[0], 0)
        self.assertTrue(r["sample"])
        self.assertEqual([u for u in self.f.seen if "jobs.example.com" in u], [])   # no posting fetches

    def test_import_twice_no_dupes(self):
        self.run_import([SRC_SUMMER, SRC_MD])
        r = self.run_import([SRC_SUMMER, SRC_MD])
        self.assertEqual(sum(v["added"] for v in r["per_source"].values()), 0)

    def test_source_failure_reported(self):
        self.f.fail.add(SRC_SUMMER["url"])
        r = self.run_import([SRC_SUMMER, SRC_MD])
        self.assertEqual(r["failed"], ["simplify-summer"])
        self.assertGreater(r["per_source"]["speedy"]["added"], 0)

    def test_posting_fetch_failure_keeps_row(self):
        self.f.fail.add("https://jobs.example.com/cv-1")
        self.run_import([SRC_SUMMER])
        row = self.conn.execute("SELECT posting_text FROM opportunities o JOIN organizations g ON g.id=o.org_id "
                                "WHERE g.name='Vision Lab Co'").fetchone()
        self.assertIsNone(row[0])

    def test_fetch_limit(self):
        self.run_import([SRC_LONG], fetch_limit=1)
        n = self.conn.execute("SELECT count(*) FROM opportunities WHERE posting_text IS NOT NULL").fetchone()[0]
        self.assertEqual(n, 1)

    def test_days_filter(self):
        r = self.run_import([SRC_LONG], days=7, today="2027-02-01")
        self.assertEqual(r["per_source"]["simplify-long"]["kept"], 0)


if __name__ == "__main__":
    unittest.main()
