"""People finder daily list (stage 5b): 5 people + 1 recruiter, skips with replacement, sent, expiry, /today."""
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import yaml

from jobsearch import db, tracker
from jobsearch.agents import people
from jobsearch.config import settings
from tests.test_outreach import FACTS, PROFILE
from tests.test_people_score import CFG

DAY1 = date(2027, 1, 4)


class TodayBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.facts = d / "facts.yaml"
        self.facts.write_text(yaml.safe_dump(FACTS, allow_unicode=True))
        self.profile = d / "outreach.yaml"
        self.profile.write_text(yaml.safe_dump(PROFILE, allow_unicode=True))
        self.out = d / "drafts"
        self.db_path = str(d / "t.db")
        self.conn = db.connect(self.db_path)
        db.migrate(self.conn)
        self.kw = {"facts_path": self.facts, "profile_path": self.profile, "out_dir": self.out}
        self.ids = {}
        # 8 ready people across 6 orgs (orgs A and B have two each), scores falling with the letter.
        spec = [("Ada A1", "Org A", 9.0), ("Ben A2", "Org A", 8.5), ("Cy B1", "Org B", 8.0), ("Di B2", "Org B", 7.5),
                ("Ed C", "Org C", 7.0), ("Flo D", "Org D", 6.5), ("Gus E", "Org E", 6.0), ("Hal F", "Org F", 5.5)]
        for name, org, score in spec:
            self.ids[name] = self.person(name, org, score, email=f"{name.split()[0].lower()}@example.org")
        self.ids["Rita"] = self.person("Rita Recruiter", "Org R", 4.0, recruiter=True, email="rita@example.org")
        self.ids["Rob"] = self.person("Rob Recruiter", "Org S", 3.0, recruiter=True,
                                      profile_url="https://www.linkedin.com/in/rob")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def person(self, name, org, score, recruiter=False, email=None, profile_url=None, evidence=None):
        org_id = tracker.get_or_create_org(self.conn, org, in_tracker=0, hires_international="yes")
        pid = tracker.upsert_person(self.conn, name, org_id, pool="ready", in_tracker=0, role="Professor",
                                    email=email, profile_url=profile_url, is_recruiter=1 if recruiter else 0,
                                    pick_score=score, evidence_json=json.dumps(evidence or []),
                                    pick_parts=json.dumps({"role": 1.0, "fit": 0.5, "role_tier": "lead",
                                                           "warm_signals": {}}))
        self.conn.commit()
        return pid

    def today(self, day=DAY1):
        return people.make_today(self.conn, CFG, today=day, draft_kw=self.kw)

    def org_of(self, row):
        return row["org_id"]


class Picking(TodayBase):
    def test_today_picks_five_distinct_orgs_plus_recruiter(self):
        rows = self.today()
        self.assertEqual([r["slot"] for r in rows], [1, 2, 3, 4, 5, 6])
        self.assertEqual(len({r["org_id"] for r in rows[:5]}), 5)
        self.assertTrue(all(r["kind"] == "person" for r in rows[:5]))
        self.assertEqual(rows[5]["kind"], "recruiter")
        self.assertEqual(rows[5]["person_id"], self.ids["Rita"])
        for r in rows:
            self.assertTrue(Path(r["draft_path"]).exists())
        picked = {r["person_id"] for r in rows[:5]}
        self.assertEqual(picked, {self.ids[n] for n in ("Ada A1", "Cy B1", "Ed C", "Flo D", "Gus E")})

    def test_today_is_idempotent(self):
        first = [r["id"] for r in self.today()]
        n_events = self.conn.execute("SELECT count(*) FROM events WHERE type='drafted'").fetchone()[0]
        second = [r["id"] for r in self.today()]
        self.assertEqual(first, second)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE type='drafted'").fetchone()[0], n_events)

    def test_open_pick_holds_org(self):
        day1 = self.today()
        org_a = [r for r in day1 if r["person_id"] == self.ids["Ada A1"]][0]["org_id"]
        day2 = self.today(DAY1 + timedelta(days=1))
        self.assertNotIn(org_a, [r["org_id"] for r in day2 if r["person_id"]])

    def test_open_pick_expires(self):
        self.today()
        day8 = DAY1 + timedelta(days=7)
        self.today(day8)
        st = self.conn.execute("SELECT status FROM daily_picks WHERE date=? AND person_id=?",
                               (DAY1.isoformat(), self.ids["Ada A1"])).fetchone()[0]
        self.assertEqual(st, "expired")
        day20 = [r["person_id"] for r in self.today(DAY1 + timedelta(days=19))]
        self.assertNotIn(self.ids["Ada A1"], day20)

    def test_pacing_respected(self):
        org_c = self.conn.execute("SELECT org_id FROM people WHERE id=?", (self.ids["Ed C"],)).fetchone()[0]
        other = tracker.upsert_person(self.conn, "Old Contact", org_c)
        tracker.record_event(self.conn, "sent", person_id=other, at=DAY1 - timedelta(days=5))
        rows = self.today()
        self.assertNotIn(org_c, [r["org_id"] for r in rows])

    def test_linkedin_when_no_email(self):
        tracker._set(self.conn, "people", self.ids["Ada A1"], tracker.PERSON_FIELDS, {"email": ""})
        self.conn.execute("UPDATE people SET email = NULL WHERE id = ?", (self.ids["Ada A1"],))
        self.conn.commit()
        row = [r for r in self.today() if r["person_id"] == self.ids["Ada A1"]][0]
        rec = json.loads(Path(row["draft_path"]).with_suffix(".facts.json").read_text())
        self.assertEqual(rec["channel"], "linkedin")
        links = json.loads(row["links_json"])
        self.assertTrue(links and "site%3Alinkedin.com%2Fin" in links[0] and "Ada+A1" in links[0])

    def test_tags_not_in_draft(self):
        ev = [{"signal": "alma_mater", "quote": "She attended Example High School.", "url": "u", "source": "page"},
              {"signal": "heritage", "quote": "", "url": None, "source": "candidate"}]
        self.conn.execute("UPDATE people SET evidence_json=?, pick_score=20 WHERE id=?", (json.dumps(ev), self.ids["Hal F"]))
        self.conn.commit()
        row = [r for r in self.today() if r["person_id"] == self.ids["Hal F"]][0]
        self.assertIn("alma_mater", row["reason"])
        self.assertIn("heritage", row["reason"])
        text = Path(row["draft_path"]).read_text()
        self.assertNotIn("alma_mater", text)
        self.assertNotIn("heritage", text)

    def test_evidence_why_line_used(self):
        ev = [{"signal": "paper", "quote": "Mesh Segmentation for Archives", "url": "https://doi.org/x", "source": "openalex"}]
        self.conn.execute("UPDATE people SET evidence_json=? WHERE id=?", (json.dumps(ev), self.ids["Ada A1"]))
        self.conn.commit()
        row = [r for r in self.today() if r["person_id"] == self.ids["Ada A1"]][0]
        self.assertIn('I came across your recent paper, "Mesh Segmentation for Archives".', Path(row["draft_path"]).read_text())

    def test_picked_person_enters_tracker(self):
        self.today()
        names = [r["name"] for r in tracker.list_people(self.conn)]
        self.assertIn("Ada A1", names)
        self.assertNotIn("Hal F", names)          # not picked: still hidden


class Skips(TodayBase):
    def test_not_now_replaces(self):
        rows = self.today()
        new = people.skip(self.conn, rows[0]["id"], CFG, today=DAY1, draft_kw=self.kw)
        old = self.conn.execute("SELECT status FROM daily_picks WHERE id=?", (rows[0]["id"],)).fetchone()[0]
        self.assertEqual(old, "not_now")
        self.assertEqual(new["slot"], 1)
        self.assertNotEqual(new["person_id"], rows[0]["person_id"])
        self.assertNotIn(new["org_id"], [r["org_id"] for r in rows[1:5]])
        self.assertTrue(Path(new["draft_path"]).exists())
        current = people.make_today(self.conn, CFG, today=DAY1, draft_kw=self.kw)
        self.assertEqual(current[0]["id"], new["id"])

    def test_never_dismisses(self):
        rows = self.today()
        people.skip(self.conn, rows[0]["id"], CFG, never=True, today=DAY1, draft_kw=self.kw)
        self.assertEqual(self.conn.execute("SELECT pool FROM people WHERE id=?", (rows[0]["person_id"],)).fetchone()[0],
                         "dismissed")
        later = self.today(DAY1 + timedelta(days=40))
        self.assertNotIn(rows[0]["person_id"], [r["person_id"] for r in later])

    def test_pool_empty_slot(self):
        for n in ("Ben A2", "Di B2", "Hal F"):
            people.dismiss(self.conn, self.ids[n])
        rows = self.today()
        new = people.skip(self.conn, rows[0]["id"], CFG, today=DAY1, draft_kw=self.kw)
        self.assertEqual(new["kind"], "empty")
        self.assertIn("pool empty", new["reason"])

    def test_find_recruiter_task(self):
        people.dismiss(self.conn, self.ids["Rita"])
        people.dismiss(self.conn, self.ids["Rob"])
        rows = self.today()
        r6 = rows[5]
        self.assertEqual(r6["kind"], "find_recruiter")
        self.assertIsNone(r6["draft_path"])
        links = json.loads(r6["links_json"])
        org = self.conn.execute("SELECT name FROM organizations WHERE id=?", (r6["org_id"],)).fetchone()[0]
        self.assertEqual(len(links), 2)
        self.assertTrue(all("site%3Alinkedin.com%2Fin" in u and org.replace(" ", "+") in u for u in links))
        self.assertNotIn(r6["org_id"], [r["org_id"] for r in rows[:5]])

    def test_mark_sent(self):
        rows = self.today()
        people.mark_sent(self.conn, rows[0]["id"], today=DAY1)
        p = self.conn.execute("SELECT status FROM people WHERE id=?", (rows[0]["person_id"],)).fetchone()[0]
        self.assertEqual(p, "sent")
        self.assertEqual(self.conn.execute("SELECT status FROM daily_picks WHERE id=?", (rows[0]["id"],)).fetchone()[0], "sent")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM follow_ups WHERE person_id=?",
                                           (rows[0]["person_id"],)).fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()


class TodayCli(TodayBase):
    def test_cli_today_skip_sent(self):
        import contextlib, io
        from jobsearch import cli
        from jobsearch.agents import outreach
        self.conn.close()
        out = io.StringIO()
        with mock.patch.dict(settings["outreach"], {"profile": str(self.profile), "out_dir": str(self.out)}), \
                mock.patch.object(outreach.factbank, "approved_facts",
                                  side_effect=lambda use, path=None, _f=outreach.factbank.approved_facts: _f(use, self.facts)), \
                mock.patch.object(outreach.factbank, "load",
                                  side_effect=lambda path=None, _f=outreach.factbank.load: _f(self.facts)), \
                contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["--db", self.db_path, "people", "today"]), 0)
            text = out.getvalue()
            self.assertIn("slot 1", text)
            self.assertIn("Nothing was sent", text)
            first = int(text.split("[", 1)[1].split("]", 1)[0])
            self.assertEqual(cli.main(["--db", self.db_path, "people", "skip", str(first)]), 0)
            self.assertEqual(cli.main(["--db", self.db_path, "people", "sent", str(first + 1)]), 0)
        self.conn = db.connect(self.db_path)


class TodayPage(TodayBase):
    def client(self):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        return TestClient(create_app(self.db_path, draft_kw=self.kw, people_cfg=CFG, today=lambda: DAY1,
                                     allowed_hosts=("testserver",), accept_check=lambda conn, d: [],
                                     rundown_pick=lambda conn, d: [], reply_scan=lambda wanted: set()))

    def test_today_get_does_not_draft(self):
        r = self.client().get("/today")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Start today", r.text)
        self.assertIn("Nothing is sent by itself", r.text)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks").fetchone()[0], 0)

    def test_today_make_and_buttons(self):
        c = self.client()
        r = c.post("/today/make", follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Ada A1", r.text)
        self.assertIn("Rita Recruiter", r.text)
        self.assertIn("<textarea", r.text)
        first = self.conn.execute("SELECT id FROM daily_picks WHERE slot=1").fetchone()[0]
        r = c.post(f"/today/{first}/not-now", follow_redirects=True)
        self.assertIn("Hal F", r.text)       # replacement: next best at an org not used today (A-E are taken)
        second = self.conn.execute("SELECT id FROM daily_picks WHERE slot=2 ORDER BY id DESC").fetchone()[0]
        people.mark_sent(self.conn, second, today=DAY1)     # no web button any more (C2); CLI path
        r = c.get("/today")
        self.assertEqual(self.conn.execute("SELECT status FROM daily_picks WHERE id=?", (second,)).fetchone()[0], "sent")
        self.assertIn("sent", r.text)
        third = self.conn.execute("SELECT id, person_id FROM daily_picks WHERE slot=3 ORDER BY id DESC").fetchone()
        c.post(f"/today/{third[0]}/never", follow_redirects=True)
        self.assertEqual(self.conn.execute("SELECT pool FROM people WHERE id=?", (third[1],)).fetchone()[0], "dismissed")


class RecruiterFromContacts(unittest.TestCase):
    def test_find_recruiter_uses_contact_orgs(self):
        conn = db.connect(":memory:")
        db.migrate(conn)
        org = tracker.get_or_create_org(conn, "Contact Org")
        tracker.upsert_person(conn, "Casey Contact", org, pick_score=2.0)     # ordinary contact, pool NULL
        conn.commit()
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "f.yaml").write_text(yaml.safe_dump(FACTS))
            (p / "o.yaml").write_text(yaml.safe_dump(PROFILE))
            people._fill_slot(conn, CFG, DAY1, people.RECRUITER_SLOT, set(),
                              {"facts_path": p / "f.yaml", "profile_path": p / "o.yaml", "out_dir": p / "dr"})
        row = conn.execute("SELECT * FROM daily_picks WHERE slot = 6").fetchone()
        self.assertEqual(row["kind"], "find_recruiter")
        self.assertEqual(row["org_id"], org)
