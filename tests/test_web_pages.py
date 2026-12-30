"""UI part 2: the job page, the person page and the two searchable lists."""
import re
from datetime import timedelta

from jobsearch import tracker
from jobsearch.agents import status
from tests.test_people_today import DAY1
from tests.test_web_c import WebBase


class JobPage(WebBase):
    def test_shows_the_job_and_its_actions(self):
        self.conn.execute("UPDATE opportunities SET posting_text = 'Eligibility: PhD student', url = 'https://example.org/j', "
                          "fit_score = 0.72 WHERE id = ?", (self.opp,))
        self.conn.commit()
        c = self.client()
        page = c.get(f"/jobs/{self.opp}").text
        for x in ("Research Intern", "Org A", "https://example.org/j", "Check first: Asks for a master",
                  f"/scout/{self.opp}/applied", f"/scout/{self.opp}/laidlaw", f"/orgs/{self.org_a}/chain/start"):
            self.assertIn(x, page)
        self.assertNotIn(f"/scout/{self.opp}/dive", page)                       # only after applying
        self.assertNotIn(f"/scout/{self.opp_long}/laidlaw", c.get(f"/jobs/{self.opp_long}").text)
        r = c.post(f"/scout/{self.opp}/applied")
        self.assertEqual(r.headers["location"], f"/jobs/{self.opp}")
        self.assertIn(f"/scout/{self.opp}/dive", c.get(f"/jobs/{self.opp}").text)
        self.assertEqual(c.get("/jobs/9999").status_code, 404)

    def row(self):
        return self.conn.execute("SELECT * FROM rundown_items WHERE opportunity_id = ?", (self.opp,)).fetchone()

    def test_put_on_today(self):
        c = self.client()
        self.assertIn("Put on Today", c.get(f"/jobs/{self.opp}").text)
        r = c.post(f"/jobs/{self.opp}/today")
        self.assertEqual(r.headers["location"], f"/today#job-{self.row()['id']}")
        page = c.get("/today").text
        self.assertIn(f'id="job-{self.row()["id"]}"', page)
        self.assertIn("Start today", page)                                      # the day's own list can still be made
        self.assertNotIn("Put on Today", c.get(f"/jobs/{self.opp}").text)
        c.post(f"/jobs/{self.opp}/today")                                       # a second click adds nothing
        self.assertEqual(self.conn.execute("SELECT count(*) FROM rundown_items").fetchone()[0], 1)

    def test_put_a_skipped_job_back(self):
        c = self.client()
        c.post(f"/jobs/{self.opp}/today")
        c.post(f"/today/job/{self.row()['id']}/skip")
        self.assertIn("Put on Today", c.get(f"/jobs/{self.opp}").text)
        c.post(f"/jobs/{self.opp}/today")
        self.assertEqual((self.row()["status"], self.row()["decided_at"]), ("shown", None))

    def test_put_on_today_refused(self):
        c = self.client()
        c.post(f"/scout/{self.opp}/applied")
        self.assertNotIn("Put on Today", c.get(f"/jobs/{self.opp}").text)
        self.assertEqual(c.post(f"/jobs/{self.opp}/today").headers["location"], f"/jobs/{self.opp}")
        self.assertIsNone(self.row())
        self.assertEqual(c.post("/jobs/9999/today").status_code, 404)

    def test_packet_links_and_people_messaged(self):
        item = self.conn.execute("INSERT INTO rundown_items (opportunity_id, list, first_shown, status, packet_name) "
                                 "VALUES (?, 'summer', 'x', 'ready', 'zebra-1')", (self.opp,)).lastrowid
        pid = tracker.upsert_person(self.conn, "Sam Sent", self.org_a)
        tracker.record_event(self.conn, "sent", person_id=pid, at=DAY1)
        page = self.client().get(f"/jobs/{self.opp}").text
        self.assertIn(f"/today/job/{item}/cv", page)
        self.assertIn(f'href="/people/{pid}"', page)

    def test_interview_shows_first_in_coming_up(self):
        pid = tracker.upsert_person(self.conn, "Fay Follow", self.org_a)
        tracker.add_followup(self.conn, DAY1, person_id=pid)
        self.conn.commit()
        c = self.client()
        c.post(f"/scout/{self.opp}/applied")
        day = (DAY1 + timedelta(days=3)).isoformat()
        r = c.post(f"/jobs/{self.opp}/interview", data={"date": day, "time": "14:30", "note": "Zoom"})
        self.assertEqual(r.headers["location"], f"/jobs/{self.opp}")
        self.assertIn("14:30", c.get(f"/jobs/{self.opp}").text)
        rows = status.coming_up(self.conn, DAY1)
        self.assertEqual([(x["kind"], x["days"]) for x in rows], [("Interview", 3), ("Follow-up", 0)])
        self.assertEqual(status.applications(self.conn)[0]["state"], "interview")
        self.assertIn("★ Interview", c.get("/status").text)
        iid = self.conn.execute("SELECT id FROM interviews").fetchone()[0]
        c.post(f"/interviews/{iid}/delete")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM interviews").fetchone()[0], 0)

    def test_interview_needs_a_real_date(self):
        r = self.client().post(f"/jobs/{self.opp}/interview", data={"date": "soon", "time": ""})
        self.assertIn("msg=", r.headers["location"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM interviews").fetchone()[0], 0)

    def test_result_returns_to_the_job_page(self):
        c = self.client()
        c.post(f"/scout/{self.opp}/applied")
        here = f"/jobs/{self.opp}"
        self.assertEqual(c.post(f"{here}/result", data={"etype": "offer", "back": here}).headers["location"], here)
        r = c.post(f"{here}/result", data={"etype": "offer", "back": "//evil.example"})
        self.assertEqual(r.headers["location"], "/status#applications")


class JobList(WebBase):
    def test_search_and_filters(self):
        c = self.client()
        self.conn.execute("UPDATE opportunities SET posting_text = 'Eligibility: PhD student' WHERE id = ?", (self.opp,))
        self.conn.commit()
        fit = re.search(r"<td>(\d+\.\d)</td>\s*<td><a href=\"/jobs/%d\"" % self.opp, c.get("/jobs").text).group(1)
        self.assertIn(f"Fit {fit} ", c.get(f"/jobs/{self.opp}").text)              # the same number on both pages
        self.assertIn("Asks for a master", c.get("/jobs").text)
        self.assertEqual(c.get("/scout?list=long").headers["location"], "/jobs?list=long")
        page = c.get("/jobs").text
        self.assertIn(f'href="/jobs/{self.opp}"', page)
        self.assertNotIn(f'href="/jobs/{self.opp_long}"', page)
        self.assertIn(f'href="/jobs/{self.opp}"', c.get("/jobs?q=intern+org").text)
        self.assertNotIn(f'href="/jobs/{self.opp}"', c.get("/jobs?q=zebra").text)
        self.assertNotIn(f'href="/jobs/{self.opp}"', c.get("/jobs?show=applied").text)
        c.post(f"/scout/{self.opp}/applied")
        self.assertIn(f'href="/jobs/{self.opp}"', c.get("/jobs?show=applied").text)      # not a stale list

    def test_jobs_she_cannot_apply_to_come_last(self):
        other = tracker.add_opportunity(self.conn, self.org_a, "Gallery Intern", lists="summer")
        self.conn.commit()
        page = self.client().get("/jobs").text
        first, last = sorted((self.opp, other), key=lambda i: page.index(f'href="/jobs/{i}"'))
        self.conn.execute("UPDATE opportunities SET posting_text = 'Eligibility: PhD student' WHERE id = ?", (first,))
        self.conn.commit()
        page = self.client().get("/jobs").text
        self.assertLess(page.index(f'href="/jobs/{last}"'), page.index(f'href="/jobs/{first}"'))

    def test_list_is_cut_to_the_best(self):
        for i in range(130):
            tracker.add_opportunity(self.conn, self.org_a, f"Intern {i}", lists="summer")
        self.conn.commit()
        page = self.client().get("/jobs").text
        self.assertEqual(page.count('href="/jobs/'), 100)
        self.assertIn("100 of 131", page)


class PeoplePages(WebBase):
    def test_person_page(self):
        pid = tracker.upsert_person(self.conn, "Ann Example", self.org_a, role="Lab lead")
        tracker.record_event(self.conn, "sent", person_id=pid, at=DAY1)
        c = self.client()
        page = c.get(f"/people/{pid}").text
        for x in ("Ann Example", "Lab lead", "Org A", DAY1.isoformat(), "Next follow-up", f'href="/jobs/{self.opp}"'):
            self.assertIn(x, page)
        here = f"/people/{pid}"
        self.assertEqual(c.post(f"{here}/event", data={"etype": "replied", "back": here}).headers["location"], here)
        self.assertEqual(c.get("/people/9999").status_code, 404)

    def test_people_list_searches_and_adds(self):
        c = self.client()
        r = c.post("/people", data={"name": "Bo Example", "org": "Org B", "role": "Curator"})
        self.assertRegex(r.headers["location"], r"^/people/\d+$")
        self.assertIn("Bo Example", c.get("/people").text)
        self.assertIn("Bo Example", c.get("/people?q=curator").text)
        self.assertNotIn("Bo Example", c.get("/people?q=zebra").text)


del WebBase         # imported base class: don't run its tests here
