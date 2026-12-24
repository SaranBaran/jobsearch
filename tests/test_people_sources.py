"""People finder sources (stage 5b): OpenAlex and team pages. Network replaced by httpx.MockTransport."""
import json
import unittest
from datetime import date
from pathlib import Path

import httpx

from jobsearch.agents import people_openalex as oa
from jobsearch.agents import people_pages as pages
from jobsearch.agents import scout_fetch

FIX = Path(__file__).parent / "fixtures" / "people"


def fixture(name):
    return (FIX / name).read_text(encoding="utf-8")


def make_fetcher(seen=None, fail=None):
    """Serves fixtures by path. `seen` collects requests; `fail` = set of paths that answer HTTP 500."""
    def handler(req):
        if seen is not None:
            seen.append(req)
        path = req.url.path
        if path == "/robots.txt":
            return httpx.Response(404)
        if fail and path in fail:
            return httpx.Response(500)
        if path == "/works":
            return httpx.Response(200, text=fixture("openalex_works.json"))
        if path == "/institutions":
            return httpx.Response(200, text=fixture("openalex_institutions.json"))
        if path.startswith("/authors/"):
            return httpx.Response(200, text=fixture("openalex_author.json"))
        if path == "/people":
            return httpx.Response(200, text=fixture("team_page.html"))
        return httpx.Response(404)
    return scout_fetch.Fetcher(client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)


class OpenAlex(unittest.TestCase):
    def test_topic_search_candidates(self):
        cands = oa.search_topic(make_fetcher(), "damaged buildings", today=date(2026, 12, 24))
        self.assertEqual([c.name for c in cands], ["Ana First", "Lee Senior", "Max Middle", "Rae Head"])
        lee = cands[1]
        self.assertEqual(lee.role, "Last author (likely PI)")
        self.assertEqual(lee.org, "Example Institute of XX")
        self.assertEqual(lee.paper_title, "Segmenting Damaged Buildings in Satellite Images")
        self.assertEqual(lee.paper_url, "https://doi.org/10.1/abc")
        self.assertTrue(lee.found_url.startswith("https://openalex.org/A"))
        self.assertEqual(lee.openalex_id, "A2")
        self.assertEqual(lee.found_via, "openalex")
        self.assertEqual(cands[0].role, "Author")
        self.assertEqual(cands[2].paper_url, "https://openalex.org/W200")     # no DOI: the work page

    def test_query_has_date_filter_and_no_mailto(self):
        seen = []
        oa.search_topic(make_fetcher(seen), "robots", today=date(2026, 12, 24))
        works = [r for r in seen if r.url.path == "/works"][0]
        self.assertNotIn("mailto", str(works.url))
        self.assertIn("from_publication_date:2024-12-24", str(works.url.params.get("filter")))
        self.assertEqual(works.headers["user-agent"], scout_fetch.USER_AGENT)

    def test_institution_search_keeps_only_that_institution(self):
        cands = oa.search_institution(make_fetcher(), "Example University", today=date(2026, 12, 24))
        self.assertEqual({c.name for c in cands}, {"Ana First", "Max Middle", "Rae Head"})
        self.assertTrue(all(c.org == "Example University" for c in cands))

    def test_affiliation_countries(self):
        self.assertEqual(oa.affiliation_countries(make_fetcher(), "A2"), ["US", "XX"])


class TeamPages(unittest.TestCase):
    def test_team_page_parse(self):
        cands = pages.parse_team_page(fixture("team_page.html"), "https://lab.example.org/people", "Example Vision Lab")
        self.assertEqual([c.name for c in cands], ["Ada Lopez", "Sam Rivera", "Kim Park"])
        ada, sam, kim = cands
        self.assertEqual(ada.role, "Professor and Lab Director")
        self.assertEqual(ada.email, "ada@example.org")
        self.assertIn("Example High School", ada.bio)
        self.assertEqual(sam.role, "Research Engineer")
        self.assertEqual(kim.role, "PhD Student")
        self.assertTrue(all(c.found_via == "team_page" and c.org == "Example Vision Lab" for c in cands))
        self.assertEqual(ada.found_url, "https://lab.example.org/people")

    def test_team_page_never_guesses_email(self):
        cands = pages.parse_team_page(fixture("team_page.html"), "https://lab.example.org/people", "X")
        self.assertEqual(cands[1].email, "")

    def test_page_mentions(self):
        html = fixture("team_page.html")
        self.assertTrue(pages.page_mentions(html, "ada  lopez"))
        self.assertFalse(pages.page_mentions(html, "Ada Lopezi"))

    def test_fetch_team_page(self):
        cands = pages.fetch_team_page(make_fetcher(), "https://lab.example.org/people", "Example Vision Lab")
        self.assertEqual(len(cands), 3)

    def test_linkedin_team_page_refused(self):
        with self.assertRaises(scout_fetch.Blocked):
            pages.fetch_team_page(make_fetcher(), "https://www.linkedin.com/company/x/people", "X")


if __name__ == "__main__":
    unittest.main()


class CurrentCountries(unittest.TestCase):
    def test_author_info_current_countries(self):
        import json as _json
        author = _json.loads(fixture("openalex_author.json"))
        author["last_known_institutions"] = [{"display_name": "Example College", "country_code": "us"}]

        def handler(req):
            if req.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(200, json=author)
        f = scout_fetch.Fetcher(client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)
        self.assertEqual(oa.author_info(f, "A2")["current_countries"], ["US"])
