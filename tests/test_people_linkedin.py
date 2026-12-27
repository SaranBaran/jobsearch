"""Direct LinkedIn profile links seen on fetched pages (item C, task 5). LinkedIn itself is never fetched."""
import json
import unittest

import httpx

from jobsearch.agents import people, people_pages as pages, scout_fetch
from jobsearch.agents.people_openalex import Candidate
from tests.test_people_score import CFG
from tests.test_people_today import DAY1, TodayBase

ORG = "Example Lab"


def page(*people_html):
    return "<html><body>" + "".join(people_html) + "</body></html>"


class TeamPageLinks(unittest.TestCase):
    def test_team_page_linkedin_href_saved(self):
        html = page('<h3>Ada Lovelace</h3><p>Professor</p>'
                    '<a href="https://uk.linkedin.com/in/ada-lovelace-1/?trk=x#top">LinkedIn</a>',
                    '<h3>Ben Carter</h3><p>Postdoc</p>',
                    '<h3><a href="https://www.linkedin.com/in/cy-dee">Cy Dee</a></h3><p>Student</p>')
        cands = {c.name: c for c in pages.parse_team_page(html, "https://x.org/p", ORG)}
        self.assertEqual(cands["Ada Lovelace"].linkedin_url, "https://uk.linkedin.com/in/ada-lovelace-1")
        self.assertEqual(cands["Ben Carter"].linkedin_url, "")
        self.assertEqual(cands["Cy Dee"].linkedin_url, "https://www.linkedin.com/in/cy-dee")

    def test_company_page_link_ignored(self):
        html = page('<h3>Ada Lovelace</h3><p>Professor</p>'
                    '<a href="https://www.linkedin.com/company/example">Us</a>'
                    '<a href="https://www.linkedin.com/school/brown">Brown</a>'
                    '<a href="https://www.linkedin.com/pulse/post-1">Post</a>')
        self.assertEqual(pages.parse_team_page(html, "https://x.org/p", ORG)[0].linkedin_url, "")

    def test_no_linkedin_fetch(self):
        seen = []

        def handler(req):
            seen.append(str(req.url))
            if req.url.path == "/team":
                return httpx.Response(200, text=page(
                    '<h3>Ada Lovelace</h3><p>Professor</p><a href="https://www.linkedin.com/in/ada">in</a>'))
            return httpx.Response(404)
        f = scout_fetch.Fetcher(client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)
        c = pages.fetch_team_page(f, "https://x.org/team", ORG)
        self.assertEqual(c[0].linkedin_url, "https://www.linkedin.com/in/ada")
        self.assertFalse([u for u in seen if "linkedin.com" in u])


class Storage(TodayBase):
    def test_candidate_profile_url_saved_not_overwritten(self):
        c = Candidate(name="New Person", org="Org Z", found_via="team_page", linkedin_url="https://www.linkedin.com/in/new")
        pid, _ = people.add_candidate(self.conn, c, CFG, scout_profile={}, scout_cfg={})
        self.assertEqual(self.conn.execute("SELECT profile_url FROM people WHERE id=?", (pid,)).fetchone()[0],
                         "https://www.linkedin.com/in/new")
        c.linkedin_url = "https://www.linkedin.com/in/other"
        people.add_candidate(self.conn, c, CFG, scout_profile={}, scout_cfg={})
        self.assertEqual(self.conn.execute("SELECT profile_url FROM people WHERE id=?", (pid,)).fetchone()[0],
                         "https://www.linkedin.com/in/new")

    def test_existing_profile_url_not_overwritten(self):
        c = Candidate(name="Rob Recruiter", org="Org S", found_via="team_page",
                      linkedin_url="https://www.linkedin.com/in/different")
        people.add_candidate(self.conn, c, CFG, scout_profile={}, scout_cfg={})
        self.assertEqual(self.conn.execute("SELECT profile_url FROM people WHERE id=?",
                                           (self.ids["Rob"],)).fetchone()[0], "https://www.linkedin.com/in/rob")

    def pick_links(self, name, profile_url):
        pid = self.person(name, "Org Q", 20.0, profile_url=profile_url)
        rows = self.today()
        row = next(r for r in rows if r["person_id"] == pid)
        return json.loads(row["links_json"])

    def test_pick_links_profile_over_search(self):
        self.assertEqual(self.pick_links("Quinn Profile", "https://www.linkedin.com/in/quinn"),
                         ["https://www.linkedin.com/in/quinn"])

    def test_pick_links_search_without_profile(self):
        links = self.pick_links("Quinn Noprofile", None)
        self.assertEqual(len(links), 1)
        self.assertIn("google.com", links[0])


if __name__ == "__main__":
    unittest.main()
