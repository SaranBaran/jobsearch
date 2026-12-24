"""People pool (stage 5b): migration 005, pool people hidden from the tracker, pool store and discovery."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

import openpyxl

from jobsearch import db, tracker
from jobsearch.io.xlsx_export import export_xlsx


class PoolBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def pool_person(self, name="Pat Pool", org="Hidden Lab"):
        org_id = tracker.get_or_create_org(self.conn, org, in_tracker=0)
        pid = tracker.upsert_person(self.conn, name, org_id, pool="ready", in_tracker=0)
        self.conn.commit()
        return pid, org_id


class Visibility(PoolBase):
    def names(self, rows):
        return [r["name"] for r in rows]

    def test_pool_person_hidden_until_picked(self):
        pid, _ = self.pool_person()
        self.assertNotIn("Pat Pool", self.names(tracker.list_people(self.conn)))
        self.assertNotIn("Pat Pool", self.names(tracker.unmessaged_contacts(self.conn)))
        tracker.show_in_tracker(self.conn, pid)
        self.assertIn("Pat Pool", self.names(tracker.list_people(self.conn)))
        self.assertIn("Pat Pool", self.names(tracker.unmessaged_contacts(self.conn)))
        org = self.conn.execute("SELECT o.in_tracker FROM organizations o JOIN people p ON p.org_id=o.id "
                                "WHERE p.id=?", (pid,)).fetchone()
        self.assertEqual(org["in_tracker"], 1)

    def test_existing_contacts_stay_visible(self):
        tracker.upsert_person(self.conn, "Casey Contact", tracker.get_or_create_org(self.conn, "Seen Org"))
        self.conn.commit()
        self.assertIn("Casey Contact", self.names(tracker.list_people(self.conn)))

    def test_export_skips_pool_people_and_orgs(self):
        tracker.upsert_person(self.conn, "Casey Contact", tracker.get_or_create_org(self.conn, "Seen Org"))
        self.pool_person()
        out = self.d / "out.xlsx"
        export_xlsx(self.conn, out)
        cells = {str(c.value) for ws in openpyxl.load_workbook(out).worksheets for row in ws.iter_rows()
                 for c in row if c.value is not None}
        self.assertIn("Casey Contact", cells)
        self.assertIn("Seen Org", cells)
        self.assertNotIn("Pat Pool", cells)
        self.assertNotIn("Hidden Lab", cells)

    def test_daily_picks_status_check(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO daily_picks (date, slot, kind, status) VALUES ('2026-12-24', 1, 'person', 'skipped')")


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- Task 4: pool store, discovery, CLI

import contextlib
import io
import json
from unittest import mock

from jobsearch import cli
from jobsearch.agents import people
from jobsearch.agents.people_openalex import Candidate
from jobsearch.config import ROOT, settings
from tests.test_people_score import CFG as SCORE_CFG, SCOUT_CFG, SCOUT_PROFILE
from tests.test_people_sources import make_fetcher

TEAM_URL = "https://lab.example.org/people"
DISC_CFG = {**SCORE_CFG, "topics": ["damaged buildings"],
            "orgs": [{"name": "Example Vision Lab", "team_pages": [TEAM_URL], "openalex_name": ""}]}


class Store(PoolBase):
    def add(self, c, **kw):
        return people.add_candidate(self.conn, c, DISC_CFG, scout_profile=SCOUT_PROFILE, scout_cfg=SCOUT_CFG, **kw)

    def test_add_candidate_dedupes_initials(self):
        a, created_a = self.add(Candidate("A. Lopez", "Example Vision Lab", found_via="openalex"))
        b, created_b = self.add(Candidate("Ada Lopez", "Example Vision Lab", role="Professor", found_via="team_page"))
        self.assertEqual(a, b)
        self.assertTrue(created_a)
        self.assertFalse(created_b)

    def test_add_candidate_dedupes_openalex_id(self):
        a, _ = self.add(Candidate("Lee Senior", "Old Place", openalex_id="A2"))
        b, created = self.add(Candidate("Lee Senior", "New Place", openalex_id="A2"))
        self.assertEqual(a, b)
        self.assertFalse(created)

    def test_add_candidate_keeps_contact_fields(self):
        org = tracker.get_or_create_org(self.conn, "Example Vision Lab")
        pid = tracker.upsert_person(self.conn, "Ada Lopez", org, email="a@x.org", notes="met at event")
        self.conn.commit()
        got, created = self.add(Candidate("Ada Lopez", "Example Vision Lab", email="other@x.org",
                                          role="Professor", bio="She attended Example High School.",
                                          found_via="team_page", found_url=TEAM_URL))
        self.assertEqual((got, created), (pid, False))
        row = self.conn.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone()
        self.assertEqual(row["email"], "a@x.org")
        self.assertEqual(row["notes"], "met at event")
        self.assertEqual(row["in_tracker"], 1)
        self.assertIsNone(row["pool"])
        self.assertEqual(row["status"], "new")
        self.assertIn("alma_mater", [e["signal"] for e in json.loads(row["evidence_json"])])

    def test_new_org_hidden_existing_org_visible(self):
        seen = tracker.get_or_create_org(self.conn, "Seen Org")
        self.conn.commit()
        self.add(Candidate("New Person", "Brand New Org"))
        self.add(Candidate("Other Person", "Seen Org"))
        rows = {r["name"]: r["in_tracker"] for r in self.conn.execute("SELECT name, in_tracker FROM organizations")}
        self.assertEqual(rows["Brand New Org"], 0)
        self.assertEqual(rows["Seen Org"], 1)
        self.assertEqual(self.conn.execute("SELECT in_tracker FROM people WHERE name='Other Person'").fetchone()[0], 0)

    def test_score_stored_with_parts(self):
        pid, _ = self.add(Candidate("Ada Lopez", "Example Vision Lab", role="Professor and Lab Director",
                                    bio="She attended Example High School."))
        row = self.conn.execute("SELECT pick_score, pick_parts FROM people WHERE id=?", (pid,)).fetchone()
        parts = json.loads(row["pick_parts"])
        self.assertEqual(parts["role"], 1.0)
        self.assertEqual(parts["warm_signals"], {"alma_mater": 1.5})
        self.assertAlmostEqual(row["pick_score"], 1.0 + parts["fit"] + 1.5)

    def test_tag_unknown_signal(self):
        pid, _ = self.add(Candidate("Ada Lopez", "Example Vision Lab"))
        with self.assertRaises(ValueError) as e:
            people.tag(self.conn, pid, "nope", None, DISC_CFG)
        self.assertIn("alma_mater", str(e.exception))

    def test_tag_counts_in_score(self):
        org = tracker.get_or_create_org(self.conn, "Seen Org")
        pid = tracker.upsert_person(self.conn, "Casey Contact", org, role="Engineer")
        self.conn.commit()
        before = people.rescore(self.conn, pid, DISC_CFG, SCOUT_PROFILE, SCOUT_CFG)
        people.tag(self.conn, pid, "alma_mater", "told me at a reunion", DISC_CFG)
        after = people.rescore(self.conn, pid, DISC_CFG, SCOUT_PROFILE, SCOUT_CFG)
        self.assertAlmostEqual(after - before, 1.5)
        ev = json.loads(self.conn.execute("SELECT evidence_json FROM people WHERE id=?", (pid,)).fetchone()[0])
        self.assertEqual(ev[-1], {"signal": "alma_mater", "quote": "told me at a reunion", "url": None,
                                  "source": "candidate"})

    def test_contacts_get_contact_signal(self):
        org = tracker.get_or_create_org(self.conn, "Seen Org")
        pid = tracker.upsert_person(self.conn, "Casey Contact", org)
        self.conn.commit()
        people.rescore(self.conn, pid, DISC_CFG, SCOUT_PROFILE, SCOUT_CFG)
        parts = json.loads(self.conn.execute("SELECT pick_parts FROM people WHERE id=?", (pid,)).fetchone()[0])
        self.assertEqual(parts["warm_signals"].get("contact"), 0.5)

    def test_add_recruiter_dismiss_confirm(self):
        rid = people.add_recruiter(self.conn, "Rita Recruiter", "Big Co", "https://www.linkedin.com/in/rita", DISC_CFG)
        row = self.conn.execute("SELECT * FROM people WHERE id=?", (rid,)).fetchone()
        self.assertEqual((row["is_recruiter"], row["pool"], row["in_tracker"], row["found_via"]), (1, "ready", 0, "manual"))
        self.assertEqual(row["profile_url"], "https://www.linkedin.com/in/rita")
        people.dismiss(self.conn, rid)
        self.assertEqual(self.conn.execute("SELECT pool FROM people WHERE id=?", (rid,)).fetchone()[0], "dismissed")
        lid, _ = self.add(Candidate("Lou Lead", "Somewhere", found_via="seed"), pool="lead")
        people.confirm(self.conn, lid, "https://somewhere.org/team")
        row = self.conn.execute("SELECT pool, found_url FROM people WHERE id=?", (lid,)).fetchone()
        self.assertEqual(tuple(row), ("ready", "https://somewhere.org/team"))


class Discover(PoolBase):
    def run_discover(self, fetcher, sources):
        return people.discover(self.conn, fetcher, DISC_CFG, sources=sources, scout_profile=SCOUT_PROFILE,
                               scout_cfg=SCOUT_CFG, today=__import__("datetime").date(2026, 12, 24))

    def test_discover_survives_source_failure(self):
        r = self.run_discover(make_fetcher(fail={"/works"}), {"openalex", "teams"})
        self.assertEqual(len(r["failed"]), 1)
        self.assertEqual(r["failed"][0][0], "openalex")
        names = {x["name"] for x in self.conn.execute("SELECT name FROM people")}
        self.assertEqual(names, {"Ada Lopez", "Sam Rivera", "Kim Park"})

    def test_discover_openalex_adds_with_countries(self):
        r = self.run_discover(make_fetcher(), {"openalex"})
        self.assertEqual(r["added"], 4)
        lee = self.conn.execute("SELECT * FROM people WHERE name='Lee Senior'").fetchone()
        self.assertEqual(lee["pool"], "ready")
        signals = [e["signal"] for e in json.loads(lee["evidence_json"])]
        self.assertIn("home_country", signals)
        self.assertIn("paper", signals)

    def test_lead_confirmed_by_team_page(self):
        org = tracker.get_or_create_org(self.conn, "Example Vision Lab", in_tracker=0)
        pid = tracker.upsert_person(self.conn, "Ada Lopez", org, pool="lead", in_tracker=0, found_via="seed")
        self.conn.commit()
        r = self.run_discover(make_fetcher(), {"teams"})
        row = self.conn.execute("SELECT pool, found_url, email FROM people WHERE id=?", (pid,)).fetchone()
        self.assertEqual(tuple(row), ("ready", TEAM_URL, "ada@example.org"))
        self.assertEqual(r["leads_confirmed"], 1)


class PeopleCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "t.db")
        self.p = mock.patch.dict(settings["people"], {"config": str(ROOT / "config" / "people.example.yaml")})
        self.p2 = mock.patch.dict(settings["scout"], {"profile": str(ROOT / "config" / "scout.example.yaml")})
        self.p.start()
        self.p2.start()

    def tearDown(self):
        self.p2.stop()
        self.p.stop()
        self.tmp.cleanup()

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["--db", self.db, *args])
        return code, out.getvalue()

    def test_cli_people_top_and_show(self):
        self.run_cli("init")
        conn = db.connect(self.db)
        org = tracker.get_or_create_org(conn, "Example Vision Lab", in_tracker=0)
        pid = tracker.upsert_person(conn, "Ada Lopez", org, pool="ready", in_tracker=0, role="Professor",
                                    evidence_json=json.dumps([{"signal": "alma_mater", "quote": "She attended Example High School.",
                                                               "url": TEAM_URL, "source": "page"}]))
        conn.commit()
        conn.close()
        code, out = self.run_cli("people", "top")
        self.assertEqual(code, 0)
        self.assertIn("Ada Lopez", out)
        self.assertIn("alma_mater", out)
        code, out = self.run_cli("people", "show", str(pid))
        self.assertEqual(code, 0)
        self.assertIn("She attended Example High School.", out)
        code, out = self.run_cli("people", "tag", str(pid), "nope")
        self.assertEqual(code, 1)
        self.assertIn("alma_mater", out)
