"""Dive Deeper when the app finds nobody: search links for the team lead, the team and Brown alumni (you open
them; the app never visits LinkedIn), and "Add someone you found" (you paste a name, role and profile link)."""
from urllib.parse import parse_qs, urlparse

from jobsearch import tracker
from jobsearch.agents import people
from tests.test_dive import DAY, DCFG, DiveBase
from tests.test_web_c import WebBase


def query(url):
    return parse_qs(urlparse(url).query)["q"][0]


class SearchLinks(DiveBase):
    def test_team_words_come_from_the_title(self):
        self.assertEqual(people.team_words("Camera Software Intern Summer 2027"), "Camera Software")
        self.assertEqual(people.team_words("Research Intern, Perception (PhD) - 2027"), "Research, Perception")
        self.assertEqual(people.team_words("Intern"), "")

    def test_links_cover_lead_team_alumni_recruiters(self):
        links = people.dive_search_urls("Lumen Optics", "Camera Software Intern Summer 2027")
        qs = [query(u) for u in links]
        self.assertTrue(all(u.startswith(people.GOOGLE) for u in links))       # Google, never linkedin.com itself
        self.assertIn('"Lumen Optics"', qs[0])
        self.assertIn('"Camera Software"', qs[0])
        self.assertIn("manager", qs[0])
        self.assertIn('"Camera Software"', qs[1])
        self.assertNotIn("manager", qs[1])
        self.assertIn('"Brown University"', qs[2])
        self.assertEqual(links[3:], people.recruiter_search_urls("Lumen Optics"))
        self.assertFalse(any("Intern" in q or "2027" in q for q in qs[:3]))

    def test_no_team_words_drops_the_team_links(self):
        links = people.dive_search_urls("Lab X", "Intern")
        self.assertEqual(len(links), 4)                         # lead (org only), alumni, 2 recruiter
        self.assertNotIn('""', query(links[0]))

    def test_labels(self):
        links = people.dive_search_urls("Lumen Optics", "Camera Software Intern")
        self.assertEqual([people.search_label(u) for u in links],
                         ["Team lead / manager", "People on the team", "Brown alumni", "Recruiters", "Recruiters"])

    def test_dive_nobody_gives_the_new_links(self):
        res = self.dive()
        self.assertIsNone(res.pick_id)
        self.assertEqual(res.links, people.dive_search_urls("Lab X", "Vision Research Intern"))


class AddFound(DiveBase):
    URL = "https://www.linkedin.com/in/alex-example-123"

    def test_adds_ready_person_with_profile_link(self):
        pid = people.add_found_person(self.conn, self.opp, "Alex Example", "Camera Software Lead", self.URL, DCFG)
        p = self.conn.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone()
        self.assertEqual((p["org_id"], p["pool"], p["role"], p["profile_url"]),
                         (self.org, "ready", "Camera Software Lead", self.URL))

    def test_non_linkedin_link_is_kept_as_found_url_only(self):
        pid = people.add_found_person(self.conn, self.opp, "Alex Example", "", "https://example.org/team", DCFG)
        p = self.conn.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone()
        self.assertEqual(p["found_url"], "https://example.org/team")
        self.assertFalse(p["profile_url"])

    def test_bad_input_refused(self):
        for name, url in (("", self.URL), ("   ", self.URL), ("Alex", "javascript:alert(1)")):
            with self.assertRaises(ValueError):
                people.add_found_person(self.conn, self.opp, name, "", url, DCFG)

    def test_dive_prefers_the_person_you_added(self):
        self.person("Prof Lead", tier="lead", score=9.0, role="Professor")
        pid = people.add_found_person(self.conn, self.opp, "Alex Example", "Engineer", self.URL, DCFG)
        res = people.dive(self.conn, self.opp, DCFG, today=DAY, draft_kw={}, discover_fn=lambda c, o: None,
                          prefer_id=pid)
        self.assertEqual(self.picked(res)["person_id"], pid)


class AddFoundWeb(WebBase):
    URL = "https://www.linkedin.com/in/alex-example-123"

    def test_route_adds_and_dives(self):
        c = self.client()
        c.post(f"/scout/{self.opp}/applied")
        r = c.post(f"/scout/{self.opp}/add-person",
                   data={"name": "Alex Example", "role": "Camera Software Lead", "url": self.URL})
        self.assertEqual(r.status_code, 303)
        p = self.conn.execute("SELECT * FROM people WHERE name='Alex Example'").fetchone()
        self.assertEqual(p["org_id"], self.org_a)
        row = self.conn.execute("SELECT * FROM daily_picks WHERE purpose='dive'").fetchone()
        self.assertEqual(row["person_id"], p["id"])

    def test_route_refuses_unapplied_job(self):
        r = self.client().post(f"/scout/{self.opp}/add-person", data={"name": "Alex Example", "url": self.URL})
        self.assertEqual(r.status_code, 303)
        self.assertIsNone(self.conn.execute("SELECT id FROM people WHERE name='Alex Example'").fetchone())

    def test_form_on_applied_rows_and_labelled_links(self):
        c = self.client()
        self.assertNotIn(f"/scout/{self.opp}/add-person", c.get(f"/jobs/{self.opp}").text)
        c.post(f"/scout/{self.opp}/applied")
        self.assertIn(f"/scout/{self.opp}/add-person", c.get(f"/jobs/{self.opp}").text)
        links = people.dive_search_urls("Org A", "Camera Software Intern")
        page = c.get(f"/jobs/{self.opp}", params={"link": links}).text
        self.assertIn("Brown alumni", page)
        self.assertIn("Team lead / manager", page)

    def test_only_google_links_are_shown(self):
        page = self.client().get(f"/jobs/{self.opp}", params={"link": ["javascript:alert(1)", "https://evil.example/x"]}).text
        self.assertNotIn("javascript:alert", page)
        self.assertNotIn("evil.example", page)
