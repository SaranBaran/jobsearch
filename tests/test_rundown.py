"""Today rundown storage (UI part 1, task 2): migration 012 creates rundown_items and reply_hits."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from jobsearch import db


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


if __name__ == "__main__":
    unittest.main()
