"""Stage 7a sources: Jobdrop Europe, ReliefWeb RSS, 80,000 Hours, refresh. No network."""
import json
import unittest
from datetime import date
from pathlib import Path

from jobsearch.agents import scout_sources as ss
from tests.test_scout_sources import CFG, FakeFetcher, ImportBase

FIX = Path(__file__).parent / "fixtures" / "scout"
TODAY = date(2026, 12, 25)


class JobdropTests(unittest.TestCase):
    def setUp(self):
        self.rows = ss.parse_jobdrop_html((FIX / "jobdrop_germany.md").read_text(), "summer", TODAY)

    def test_jobdrop_rows(self):
        self.assertEqual(len(self.rows), 3)
        p = self.rows[0]
        self.assertEqual(p.org, "Airbus")
        self.assertEqual(p.title, "Working Student (d/f/m) within the field of AOG Supply Management")
        self.assertEqual(p.location, "Hamburg Area")
        self.assertEqual(p.url, "https://ag.wd3.myworkdayjobs.com/Airbus/job/Hamburg-Area/Working-Student_JR10468247-1")
        self.assertEqual(p.posted, "2026-12-25")
        self.assertEqual((p.source, p.lists_hint), ("list", "summer"))
        self.assertEqual(self.rows[1].title, "Praktikant:in (m/w/d) AI & Automation – Operations")

    def test_jobdrop_no_link_skipped(self):
        self.assertNotIn("Closed GmbH", [p.org for p in self.rows])
        self.assertTrue(all(p.url for p in self.rows))

    def test_jobdrop_age_to_date(self):
        self.assertEqual(self.rows[1].posted, "2026-12-23")
        self.assertEqual(self.rows[2].posted, "2026-12-16")


JOBDROP = {"name": "jobdrop-germany", "url": "https://raw.example/germany.md", "format": "jobdrop_html",
           "lists": "summer"}


class JobdropImport(ImportBase):

    def test_jobdrop_import_dispatch(self):
        self.f.files[JOBDROP["url"]] = (FIX / "jobdrop_germany.md").read_text()
        r = self.run_import([JOBDROP], today="2026-12-25")
        self.assertNotIn("error", r["per_source"]["jobdrop-germany"])
        self.assertEqual(r["per_source"]["jobdrop-germany"]["rows"], 3)
        self.assertIn("Lab Example", self.orgs())          # research CV title passes the summer filter


RW = {"name": "reliefweb-research", "url": "https://reliefweb.example/rss.xml?search=research",
      "format": "reliefweb_rss", "lists": "auto"}


class ReliefWebTests(ImportBase):
    def test_reliefweb_fields(self):
        ps = ss.parse_reliefweb_rss((FIX / "reliefweb.xml").read_text())
        self.assertEqual(len(ps), 2)
        p = ps[0]
        self.assertEqual((p.title, p.org, p.location), ("Caseworker", "International Rescue Committee",
                                                         "United States of America"))
        self.assertEqual(p.url, "https://reliefweb.int/job/4244410/caseworker")
        self.assertEqual((p.deadline, p.posted), ("2027-03-31", "2026-12-24"))
        self.assertIn("humanitarian", p.text)
        self.assertIn("clients & families", p.text)
        self.assertNotIn("<p>", p.text)
        self.assertEqual(ps[1].org, "Example Relief Org")       # no Organization line: <author>
        self.assertIsNone(ps[1].deadline)

    def test_reliefweb_intern_is_summer(self):
        ps = ss.parse_reliefweb_rss((FIX / "reliefweb.xml").read_text())
        self.assertEqual([p.lists_hint for p in ps], ["long", "summer"])

    def test_reliefweb_empty_body_fails_source(self):
        self.f.files[RW["url"]] = ""                            # ReliefWeb once answered 202 with no body
        r = self.run_import([RW])
        self.assertEqual(r["failed"], ["reliefweb-research"])
        self.assertEqual(r["per_source"]["reliefweb-research"]["rows"], 0)

    def test_reliefweb_auto_lists_from_hint(self):
        self.f.files[RW["url"]] = (FIX / "reliefweb.xml").read_text()
        self.run_import([RW])
        got = dict(self.conn.execute("SELECT o.title, o.lists FROM opportunities o"))
        self.assertIn("summer", got["Data and Research Internship"])
        self.assertIn("long", got["Caseworker"])


K80 = {"name": "80000-hours", "url": "https://jobs.80k.example/", "format": "80k_algolia", "lists": "auto",
       "facetFilters": [["tags_exp_required:Entry-level", "tags_role_type:Internship"]]}
K80_PAGE = (FIX / "80k_page.html").read_text()
K80_HITS = (FIX / "80k_hits.json").read_text()


class K80Fetcher(FakeFetcher):
    """FakeFetcher that answers the search POST and records its URL and body."""

    def __init__(self, files, fail=()):
        super().__init__(files, fail)
        self.posts = []

    def get_json(self, url, method="GET", body=None):
        if method == "POST":
            self.posts.append((url, body))
            return json.loads(K80_HITS)
        return super().get_json(url, method, body)


class K80Tests(ImportBase):
    def setUp(self):
        super().setUp()
        self.f = K80Fetcher({K80["url"]: K80_PAGE})

    def test_80k_hits_to_postings(self):
        ps = ss.fetch_80k(self.f, K80["url"], K80)
        self.assertEqual(len(ps), 2)
        p = ps[0]
        self.assertEqual((p.title, p.org), ("Machine Learning Research Intern", "Example Alignment Lab"))
        self.assertEqual((p.location, p.url), ("London, UK, Remote", "https://jobs.example-lab.org/ml-intern"))
        self.assertEqual((p.deadline, p.posted), ("2027-01-29", "2026-12-24"))
        self.assertEqual(p.text, "Work on interpretability research.")
        self.assertEqual([q.lists_hint for q in ps], ["summer", "long"])
        self.assertIsNone(ps[1].deadline)

    def test_80k_request_uses_page_key(self):
        ss.fetch_80k(self.f, K80["url"], K80)
        url, body = self.f.posts[0]
        self.assertTrue(url.startswith("https://APP1-dsn.algolia.net/1/indexes/jobs_x/query?"))
        self.assertIn("x-algolia-api-key=KEY1", url)
        self.assertIn("x-algolia-application-id=APP1", url)
        self.assertEqual(body["facetFilters"], K80["facetFilters"])

    def test_80k_missing_key_fails_source(self):
        self.f.files[K80["url"]] = "<html>redesigned page</html>"
        r = self.run_import([K80])
        self.assertEqual(r["failed"], ["80000-hours"])
        self.assertIn("changed", r["per_source"]["80000-hours"]["error"])


class RefetchAndDedupe(ImportBase):
    def test_row_with_text_not_fetched(self):
        self.f.files[RW["url"]] = (FIX / "reliefweb.xml").read_text()
        self.run_import([RW])
        self.assertEqual([u for u in self.f.seen if "reliefweb.int/job/" in u], [])   # no posting-page fetch
        text = self.conn.execute("SELECT posting_text FROM opportunities WHERE title='Caseworker'").fetchone()[0]
        self.assertIn("humanitarian", text)

    def test_same_url_two_sources_one_opportunity(self):
        f = K80Fetcher({K80["url"]: K80_PAGE, "https://raw.example/dup.md":
                        "| Company | Position | Location | Posting |\n|---|---|---|---|\n"
                        "| Example Alignment Lab | Machine Learning Research Intern | London, UK | "
                        "<a href=\"https://jobs.example-lab.org/ml-intern\">Apply</a> |\n"})
        self.f = f
        self.run_import([K80, {"name": "dup-list", "url": "https://raw.example/dup.md",
                               "format": "markdown_table", "lists": "summer"}])
        n = self.conn.execute("SELECT count(*) FROM opportunities WHERE url LIKE '%example-lab.org/ml-intern%'"
                              ).fetchone()[0]
        self.assertEqual(n, 1)


class ReviewFixes(ImportBase):
    def test_jobdrop_promo_link_only_row_skipped(self):
        md = ("<table><tbody><tr><td><strong>Promo Co</strong></td><td>Vision Intern</td><td>Berlin</td>"
              "<td><div><a href=\"https://jobdrop.email/?src=github-row\"><img alt=\"Get similar roles\"></a>"
              "</div></td><td>1d</td></tr></tbody></table>")
        self.assertEqual(ss.parse_jobdrop_html(md, "summer", TODAY), [])

    def test_80k_non_object_answer_fails_source_only(self):
        class ListAnswer(K80Fetcher):
            def get_json(self, url, method="GET", body=None):
                if method == "POST":
                    return ["not", "an", "object"]
                return super().get_json(url, method, body)
        self.f = ListAnswer({K80["url"]: K80_PAGE, RW["url"]: (FIX / "reliefweb.xml").read_text()})
        r = self.run_import([K80, RW])
        self.assertEqual(r["failed"], ["80000-hours"])
        self.assertEqual(r["per_source"]["reliefweb-research"]["rows"], 2)     # later sources still run

    def test_summer_fellowship_not_forced_long(self):
        hits = {"hits": [{"title": "Summer Research Fellowship in Machine Learning", "company_name": "Lab",
                          "url_external": "https://lab.example/f", "tags_role_type": ["Fellowship"]}]}
        class FellowAnswer(K80Fetcher):
            def get_json(self, url, method="GET", body=None):
                return hits if method == "POST" else super().get_json(url, method, body)
        ps = ss.fetch_80k(FellowAnswer({K80["url"]: K80_PAGE}), K80["url"], K80)
        self.assertIsNone(ps[0].lists_hint)            # left to classify_lists, which sees "summer"


if __name__ == "__main__":
    unittest.main()
