"""Watched program pages: snapshots and change detection. No network; never creates opportunities."""
import tempfile
import unittest
from pathlib import Path

from jobsearch import db
from jobsearch.agents import scout_watch as sw
from jobsearch.agents.scout_fetch import FetchError

KW = ["research", "fellowship", "intern", "internship"]
URL = "https://lab.example.org/opportunities"
V1 = "<html><body><h1>Opportunities</h1><p>Nothing open right now.</p><a href='/about'>About us</a></body></html>"
V2 = ("<html><body><h1>Opportunities</h1><p>Nothing open right now.</p><p>Applications for 2027 open in March.</p>"
      "<a href='/about'>About us</a><a href='/f27'>Summer Research Fellowship 2027</a></body></html>")


class FakeFetcher:
    def __init__(self):
        self.page, self.error = V1, None

    def get_text(self, url):
        if self.error:
            raise FetchError(self.error)
        return self.page


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.f = FakeFetcher()
        self.pages = [{"url": URL, "name": "Example lab"}]

    def check(self):
        return sw.check_pages(self.conn, self.f, self.pages, KW)[0]

    def test_first_run_baseline(self):
        r = self.check()
        self.assertTrue(r.first_run)
        self.assertFalse(r.changed)
        row = self.conn.execute("SELECT last_hash, last_text FROM watch_pages WHERE url=?", (URL,)).fetchone()
        self.assertTrue(row[0])
        self.assertIn("Nothing open", row[1])

    def test_change_detected(self):
        self.check()
        self.f.page = V2
        r = self.check()
        self.assertTrue(r.changed)
        self.assertIn("Applications for 2027 open in March.", r.added_lines)
        self.assertIn(("https://lab.example.org/f27", "Summer Research Fellowship 2027"), r.new_links)
        self.assertNotIn(("https://lab.example.org/about", "About us"), r.new_links)

    def test_unchanged(self):
        self.check()
        r = self.check()
        self.assertFalse(r.first_run)
        self.assertFalse(r.changed)

    def test_error_keeps_snapshot(self):
        self.check()
        before = self.conn.execute("SELECT last_hash FROM watch_pages").fetchone()[0]
        self.f.error = "HTTP 503"
        r = self.check()
        self.assertEqual(r.error, "HTTP 503")
        self.assertEqual(self.conn.execute("SELECT last_hash FROM watch_pages").fetchone()[0], before)

    def test_add_watch_refuses_linkedin(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "watch.yaml"
            with self.assertRaises(ValueError):
                sw.add_watch(path, "https://www.linkedin.com/company/x/jobs", None)
            sw.add_watch(path, URL, "Example lab")
            sw.add_watch(path, URL, "Again")
            self.assertEqual(sw.load_watch(path), [{"url": URL, "name": "Example lab"}])
            self.assertEqual(sw.load_watch(Path(d) / "missing.yaml"), [])

    def test_never_creates_opportunities(self):
        self.check()
        self.f.page = V2
        self.check()
        self.assertEqual(self.conn.execute("SELECT count(*) FROM opportunities").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
