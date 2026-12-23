"""H-1B sponsor history from USCIS Employer Data Hub files. No network."""
import unittest
from pathlib import Path

from jobsearch import db
from jobsearch.agents import h1b
from jobsearch.agents.scout_fetch import Blocked

FIX = Path(__file__).parent / "fixtures" / "scout"


class FakeFetcher:
    def __init__(self, error=None, text=""):
        self.error, self.text = error, text

    def get_text(self, url):
        if self.error:
            raise self.error
        return self.text


class H1BTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)

    def test_norm_employer(self):
        self.assertEqual(h1b.norm_employer("Acme Robotics, Inc."), "acme robotics")
        self.assertEqual(h1b.norm_employer("ACME ROBOTICS INC"), "acme robotics")
        self.assertEqual(h1b.norm_employer("The Example Co."), "example")

    def test_load_and_lookup(self):
        n = h1b.load_csv(self.conn, (FIX / "h1b_sample.csv").read_text(), "2025", "USCIS")
        self.assertEqual(n, 2)                                # two distinct employers
        self.assertEqual(h1b.approvals_for(self.conn, "Acme Robotics LLC"), (30 + 1005 + 7 + 5, "FY2025 (USCIS)"))
        self.assertEqual(h1b.approvals_for(self.conn, "Small Lab"), (2, "FY2025 (USCIS)"))
        self.assertIsNone(h1b.approvals_for(self.conn, "Unknown Org"))

    def test_old_format_and_latest_year(self):
        h1b.load_csv(self.conn, (FIX / "h1b_old_format.csv").read_text(), "2022", "USCIS")
        self.assertEqual(h1b.approvals_for(self.conn, "Acme Robotics"), (10, "FY2022 (USCIS)"))
        h1b.load_csv(self.conn, (FIX / "h1b_sample.csv").read_text(), "2025", "USCIS")
        self.assertEqual(h1b.approvals_for(self.conn, "Acme Robotics")[1], "FY2025 (USCIS)")

    def test_utf16_file(self):
        data = (FIX / "h1b_sample.csv").read_text().encode("utf-16")
        self.assertEqual(h1b.load_csv(self.conn, h1b.decode(data), "2025", "USCIS"), 2)

    def test_update_blocked_uses_file(self):
        r = h1b.update(self.conn, FakeFetcher(error=Blocked("403")), ["https://www.uscis.gov/x.csv"], None)
        self.assertEqual(len(r["failed"]), 1)
        r = h1b.update(self.conn, FakeFetcher(), None, [FIX / "h1b_sample.csv"])
        self.assertEqual(r["loaded"], {"2025": 2})

    def test_reload_replaces_year(self):
        text = (FIX / "h1b_sample.csv").read_text()
        h1b.load_csv(self.conn, text, "2025", "USCIS")
        h1b.load_csv(self.conn, text, "2025", "USCIS")
        self.assertEqual(h1b.approvals_for(self.conn, "Acme Robotics")[0], 1047)


if __name__ == "__main__":
    unittest.main()
