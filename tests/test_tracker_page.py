"""The Tracker page (one entry per company) and the "5 more jobs" button on Today. Fakes only."""
from datetime import timedelta
from pathlib import Path

from jobsearch import tracker
from jobsearch.agents import linkedin_flow as lf, people, status
from tests.test_people_score import CFG
from tests.test_people_today import DAY1
from tests.test_web_c2 import C2Base


class Tracker(C2Base):
    def setUp(self):
        super().setUp()
        self.org = tracker.get_or_create_org(self.conn, "Org N", hires_international="yes")
        self.ana = tracker.upsert_person(self.conn, "Ana New", self.org, relationship="LinkedIn", in_tracker=1, role="Engineer")
        lf.mark_accepted(self.conn, self.ana, DAY1 - timedelta(days=1))
        people.write_connection_messages(self.conn, CFG, DAY1, self.kw)
        lf.mark_messaged(self.conn, self.ana, DAY1)
        self.job = tracker.add_opportunity(self.conn, self.org, "Kelp Intern")
        tracker.record_event(self.conn, "applied", opportunity_id=self.job, at=DAY1)
        tracker.upsert_person(self.conn, "Quiet Quin", self.org, in_tracker=1)
        lone = tracker.upsert_person(self.conn, "Lone Lee", None, in_tracker=1)
        tracker.record_event(self.conn, "sent", person_id=lone, at=DAY1 - timedelta(days=60))
        tracker.upsert_person(self.conn, "Other Ola", tracker.get_or_create_org(self.conn, "Untouched Org"), in_tracker=1)
        self.conn.commit()

    def company(self, name="Org N", day=DAY1):
        rows = status.companies(self.conn, day, Path(self.kw["out_dir"]).resolve())
        return next((x for x in rows if x["name"] == name), None)

    def test_a_company_with_its_jobs_people_messages_and_next_follow_up(self):
        x = self.company()
        due = self.conn.execute("SELECT due_at FROM follow_ups WHERE person_id = ? AND done = 0", (self.ana,)).fetchone()[0]
        self.assertEqual([j["title"] for j in x["jobs"]], ["Kelp Intern"])
        self.assertEqual([p["name"] for p in x["people"]], ["Ana New", "Quiet Quin"])
        ana = x["people"][0]
        self.assertEqual([(e["at"], e["what"]) for e in ana["log"]],
                         [((DAY1 - timedelta(days=1)).isoformat(), "Accepted on LinkedIn"), (DAY1.isoformat(), "LinkedIn message sent")])
        self.assertTrue(ana["message"].startswith("Hello Ana,"))
        self.assertEqual((x["next_at"], x["next"]), (due, "Follow up with Ana New"))
        self.assertEqual(x["tags"], {"planned", "applied", "messaged"})
        self.assertIn("due", self.company(day=DAY1 + timedelta(days=90))["tags"])
        self.assertIsNone(self.company("Untouched Org"))
        self.assertEqual([p["name"] for p in self.company("Company unknown")["people"]], ["Lone Lee"])

    def test_people_from_the_old_sheet_have_a_status_and_a_date_only(self):
        old = tracker.upsert_person(self.conn, "Old Olga", tracker.get_or_create_org(self.conn, "Org O"), in_tracker=1, status="replied")
        self.conn.execute("UPDATE people SET last_contacted = '2026-07-01' WHERE id = ?", (old,))
        x = self.company("Org O")
        self.assertEqual((x["last"], x["tags"]), ("2026-07-01", {"messaged", "replied"}))
        self.conn.execute("UPDATE people SET status = 'sent' WHERE id = ?", (old,))
        self.assertEqual(self.company("Org O")["tags"], {"messaged", "none"})

    def test_page_filters_search_and_a_new_follow_up_date(self):
        c = self.client()
        page = c.get("/tracker").text
        for text in ("Org N", "Kelp Intern", "Ana New", "LinkedIn message sent", "The message you sent", "Quiet Quin", "Not contacted yet"):
            self.assertIn(text, page)
        self.assertNotIn("Org N", c.get("/tracker?show=replied").text)
        self.assertNotIn("Lone Lee", c.get("/tracker?q=kelp").text)
        c.post(f"/people/{self.ana}/followup", data={"date": "2030-05-06", "back": "/tracker"})
        self.assertEqual(self.company()["next_at"], "2030-05-06")
        c.post(f"/people/{self.ana}/followup", data={"date": "nonsense"})
        self.assertEqual(self.company()["next_at"], "2030-05-06")
        c.post(f"/people/{self.ana}/followup", data={"date": ""})
        self.assertIsNone(self.company()["next_at"])
        c.post(f"/people/{self.ana}/replied", data={"back": "/tracker"})
        self.assertIn("Org N", c.get("/tracker?show=replied").text)
        self.assertEqual(self.company()["next"], "Answer Ana New")

    def test_applications_show_how_to_reach_the_company(self):
        page = self.client().get("/status").text
        self.assertIn("none found", page)
        tracker.get_or_create_org(self.conn, "Org N", phone="+1 555 010 0000", phone_note="from a directory", contact_email="hello@org-n.example")
        self.conn.commit()
        page = self.client().get("/status").text
        for text in ('href="tel:+15550100000"', "from a directory", "mailto:hello@org-n.example"):
            self.assertIn(text, page)

    def test_follow_ups_page_lists_all_also_companies_without_a_person(self):
        c = self.client()
        open_rows = lambda: {(r["org"], r["person"]): (r["id"], r["due_at"]) for r in tracker.followups_due(self.conn, DAY1, 3650)}
        soon, late = (DAY1 + timedelta(days=3)).isoformat(), (DAY1 + timedelta(days=200)).isoformat()
        for org in ("Org Q", "Org R"):                                   # two companies on one day: both are kept
            c.post("/followups", data={"org": org, "date": soon, "note": f"ask {org}"})
        c.post("/followups", data={"org": "Org S", "date": "nonsense"})
        rows = open_rows()
        self.assertEqual(set(rows), {(None, "Lone Lee"), ("Org N", "Ana New"), ("Org Q", None), ("Org R", None)})
        page = c.get("/followups").text
        for text in ("Follow-ups (4)", "Overdue (1)", "Ana New", "ask Org Q", "ask Org R", "no person saved", "in 3 days", "Next 7 days (2)"):
            self.assertIn(text, page)
        c.post(f"/followups/{rows[('Org Q', None)][0]}", data={"date": late})
        c.post(f"/followups/{rows[('Org R', None)][0]}", data={"date": soon, "done": "1"})
        rows = open_rows()
        self.assertEqual((rows[("Org Q", None)][1], ("Org R", None) in rows), (late, False))

    def test_five_more_adds_jobs_opens_no_form_that_is_not_ready_and_says_so(self):
        said = []
        def more(conn, day, n):
            self.assertEqual(n, 5)
            i = conn.execute("INSERT INTO rundown_items (opportunity_id, list, first_shown, added, status) VALUES (?, 'summer', ?, 1, 'needs_you')",
                             (tracker.add_opportunity(conn, self.org, "Extra Job"), day.isoformat())).lastrowid
            conn.commit()
            return [i]
        c = self.client(more_jobs=more, notify=said.append, form_opener=lambda *a: self.fail("nothing is ready"))
        self.assertIn("5 more jobs, filled in for me", c.get("/today").text)
        r = c.post("/today/more")
        self.assertIn("Added+1+more+job.", r.headers["location"])
        for t in c.app.state.packet_threads:
            t.join(20)
        self.assertEqual(said, ["1 more job is on Today, under Apply to jobs."])
        self.assertIn("Extra Job", c.get("/today").text)
        none = self.client(more_jobs=lambda *a: [])
        self.assertIn("Found+no+more+jobs", none.post("/today/more").headers["location"])
        self.assertIn("Found+no+more+jobs", none.post("/today/more").headers["location"])      # not stuck on "already on it"


del C2Base
