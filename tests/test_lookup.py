"""Look up: one bar for a company or lab -> its jobs and people worth knowing there. No network."""
import json
import unittest

from jobsearch.agents import people, people_search as ps
from jobsearch.agents.scout_fetch import FetchError
from tests.test_people_score import CFG
from tests.test_people_search import KEY, FakeHTTP, hit
from tests.test_people_today import DAY1, TodayBase
from tests.test_web_c import WebBase

IN = "https://www.linkedin.com/in/"
AREAS = ["computer vision", "graphics", "robotics"]


class Search(unittest.TestCase):
    def test_area_alumni_and_recruiter_searches(self):
        http = FakeHTTP([[hit("Vi Example - Computer Vision Engineer - Tiny Robots | LinkedIn", IN + "vi"),
                          hit("Al Other - Engineer - Acme | LinkedIn", IN + "al")],
                         [hit("Bo Example - Designer - Tiny Robots | LinkedIn", IN + "bo", "Brown University"),
                          hit("Vi Example - Computer Vision Engineer - Tiny Robots | LinkedIn", IN + "vi")],
                         [hit("Re Example - Technical Recruiter - Tiny Robots | LinkedIn", IN + "re")]])
        hits = ps.look_up("Tiny Robots", AREAS, key_fn=lambda: KEY, http=http)
        self.assertEqual([(h.kind, h.name) for h in hits], [("area", "Vi Example"), ("alum", "Bo Example"), ("recruiter", "Re Example")])
        queries = [c["body"]["query"] for c in http.calls]
        self.assertIn('"computer vision" OR "graphics"', queries[0])
        self.assertTrue(all('"Tiny Robots"' in q for q in queries))
        self.assertTrue(all(c["body"]["include_domains"] == ["linkedin.com"] for c in http.calls))

    def test_people_near_her_work_first_bosses_last(self):
        H = lambda name, head, text="": ps.Hit("area", name, head, IN + name, text)
        got = ps.worth_knowing([H("chief", "CEO and Founder"), H("prof", "Professor of Computer Vision"), H("sales", "Account Executive"),
                                H("rec", "University Recruiter"), H("vis", "Computer Vision Engineer"),
                                H("alum", "Robotics Engineer", "studied at Brown University")], "Tiny Robots", AREAS)
        self.assertEqual([p["name"] for p in got], ["alum", "vis", "rec", "prof", "sales", "chief"])
        self.assertIn("Brown University is on their profile", got[0]["why"])
        self.assertIn("computer vision", got[1]["why"])


class Daily(TodayBase):
    def test_one_paper_author_a_day_at_most(self):
        """Professors found through their papers don't fill the list; people from elsewhere do."""
        self.conn.execute("UPDATE people SET found_via = 'openalex' WHERE is_recruiter = 0 AND name != 'Hal F'")
        self.conn.commit()
        rows = [r for r in self.today() if r["kind"] == "person"]
        self.assertEqual({r["person_id"] for r in rows}, {self.ids["Ada A1"], self.ids["Hal F"]})
        self.assertFalse([r for r in self.today() if r["kind"] == "empty"])
        people.skip(self.conn, rows[0]["id"], CFG, today=DAY1, draft_kw=self.kw)          # another author may take that place
        self.assertEqual(len([r for r in self.today() if r["kind"] == "person" and r["status"] == "open"]), 2)

    def test_no_recruiter_hunt_at_a_paper_authors_university(self):
        self.conn.execute("UPDATE people SET found_via = 'openalex'")
        self.conn.execute("DELETE FROM people WHERE is_recruiter = 1")
        self.conn.commit()
        self.assertFalse([r for r in self.today() if r["kind"] == "find_recruiter" and r["org_id"]])


class NoSite:
    def get_text(self, url):
        raise FetchError("answered HTTP 404")

    def get_json(self, url, method="GET", body=None):
        raise FetchError("answered HTTP 404")


class Page(WebBase):
    def lookup_client(self, search):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        return TestClient(create_app(self.db_path, draft_kw=self.kw, people_cfg=CFG, today=lambda: DAY1, fetcher=NoSite(),
                                     allowed_hosts=("testserver",), rundown_pick=lambda conn, d: [], reply_scan=lambda wanted: set(),
                                     people_lookup=search, postings_dir=self.tmp.name), follow_redirects=False)

    def found(self, org):
        self.asked.append(org)
        return [ps.Hit("area", "Vi Example", "Computer Vision Engineer", IN + "vi"),
                ps.Hit("recruiter", "Re Example", "Technical Recruiter", IN + "re")]

    def test_jobs_and_people_of_one_place(self):
        self.asked = []
        c = self.lookup_client(self.found)
        self.assertIn('href="/lookup"', c.get("/today").text)
        self.assertEqual(self.asked, [])                                   # only a click searches (rule 2)
        r = c.post("/lookup", data={"place": "Org A"})
        page = c.get(r.headers["location"]).text
        for x in ("Research Intern", "Vi Example", "Computer Vision Engineer", IN + "vi", "Re Example"):
            self.assertIn(x, page)
        c.get(r.headers["location"])
        self.assertEqual(self.asked, ["Org A"])                            # kept: looking again costs nothing
        self.assertIn("Org A", c.get("/lookup").text)
        self.assertIsNone(self.conn.execute("SELECT 1 FROM people WHERE name = 'Vi Example'").fetchone())

    def test_use_this_person_adds_them_with_a_draft(self):
        self.asked = []
        c = self.lookup_client(self.found)
        self.conn.execute("DELETE FROM people WHERE org_id = ?", (self.org_a,))
        self.conn.commit()
        c.post("/lookup", data={"place": "Org A"})
        r = c.post(f"/lookup/{self.org_a}/use", data={"url": IN + "vi"})
        p = self.conn.execute("SELECT * FROM people WHERE name = 'Vi Example'").fetchone()
        self.assertEqual((p["role"], p["profile_url"], p["org_id"]), ("Computer Vision Engineer", IN + "vi", self.org_a))
        pick = self.conn.execute("SELECT * FROM daily_picks WHERE person_id = ?", (p["id"],)).fetchone()
        self.assertEqual((pick["purpose"], pick["status"]), ("lookup", "open"))
        self.assertIn("Vi Example", c.get(r.headers["location"]).text)
        self.assertIn("From Look up", c.get("/today").text)
        r = c.post(f"/lookup/{self.org_a}/use", data={"url": IN + "re"})   # one open message per place at a time
        self.assertEqual(self.conn.execute("SELECT is_recruiter FROM people WHERE name = 'Re Example'").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks WHERE purpose = 'lookup'").fetchone()[0], 1)
        self.assertEqual(c.post(f"/lookup/{self.org_a}/use", data={"url": IN + "stranger"}).status_code, 404)

    def test_earlier_paper_authors_leave_today(self):
        from datetime import timedelta
        old = (DAY1 - timedelta(days=2)).isoformat()
        for name in ("Ada A1", "Cy B1"):
            self.conn.execute("INSERT INTO daily_picks (date, slot, kind, person_id, org_id) SELECT ?, 1, 'person', id, org_id FROM people "
                              "WHERE name = ?", (old, name))
        self.conn.execute("UPDATE people SET found_via = 'openalex' WHERE name = 'Ada A1'")
        self.conn.commit()
        page = self.lookup_client(None).get("/today").text
        self.assertIn("Cy B1", page)
        self.assertNotIn("Ada A1", page)

    def test_a_failed_people_search_still_shows_the_jobs(self):
        def broken(org):
            raise ps.SearchError("search failed: URLError")
        c = self.lookup_client(broken)
        page = c.get(c.post("/lookup", data={"place": "Org A"}).headers["location"]).text
        self.assertIn("search failed", page)
        self.assertIn("Research Intern", page)
        self.assertIn("never opens LinkedIn", c.get(c.post("/lookup", data={"place": "linkedin.com/company/x"}).headers["location"]).text)

    def test_today_offers_the_companies_she_applied_to(self):
        self.asked = []
        c = self.lookup_client(self.found)
        self.assertNotIn("Who works at", c.get("/today").text)
        self.conn.execute("INSERT INTO rundown_items (opportunity_id, list, kind, first_shown, status, decided_at) "
                          "VALUES (?, 'summer', 'target', ?, 'applied', ?)", (self.opp, DAY1.isoformat(), DAY1.isoformat()))
        self.conn.commit()
        self.assertIn("Who works at", c.get("/today").text)
        c.post("/lookup", data={"place": "Org A"})
        self.assertNotIn("Who works at", c.get("/today").text)             # already looked up


if __name__ == "__main__":
    unittest.main()
