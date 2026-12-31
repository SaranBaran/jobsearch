"""Companies the owner flags: finding their job board, saving the jobs that fit, checking again. No network."""
import tempfile
import unittest
from pathlib import Path

from jobsearch import db
from jobsearch.agents import boards, scout_sources
from jobsearch.agents.scout_fetch import FetchError
from jobsearch.config import settings
from tests.test_people_today import DAY1
from tests.test_web_c import WebBase

CFG = settings["scout"]
ID = "0a1b2c3d-0000-4000-8000-00000000000%d"


def ashby(*titles, location="Berlin"):
    return {"jobs": [{"id": ID % i, "title": t, "location": location, "descriptionPlain": "We build tools.",
                      "jobUrl": f"https://jobs.ashbyhq.com/tiny-robots/{ID % i}"} for i, t in enumerate(titles)]}


ASHBY = "https://api.ashbyhq.com/posting-api/job-board/tiny-robots"
PERSONIO = """<?xml version="1.0"?><workzag-jobs><position><id>7</id><subcompany>Solar Example GmbH</subcompany>
<office>Berlin</office><name>Software Engineering Intern</name><employmentType>intern</employmentType>
<jobDescriptions><jobDescription><name>Tasks</name><value><![CDATA[<p>Build maps.</p>]]></value></jobDescription></jobDescriptions>
</position></workzag-jobs>"""


class Site:
    """Answers the addresses in `pages`; everything else is a 404."""

    def __init__(self, pages):
        self.pages, self.seen = pages, []

    def get_text(self, url):
        self.seen.append(url)
        if url not in self.pages:
            raise FetchError("answered HTTP 404")
        return self.pages[url]

    def get_json(self, url, method="GET", body=None):
        return self.get_text(url)


class Boards(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def flag(self, text, pages):
        self.site = Site(pages)
        return boards.flag(self.conn, text, self.site, cfg=CFG, postings_dir=self.dir)

    def titles(self):
        return [r["title"] for r in self.conn.execute("SELECT title FROM opportunities ORDER BY id")]

    def test_a_known_board_is_read_not_guessed_again(self):
        """Looking up a followed company by name must not replace its board with another company's."""
        org = self.flag("https://jobs.ashbyhq.com/tiny-robots", {ASHBY: ashby("Vision Intern")}).org_id
        self.conn.execute("UPDATE organizations SET name = 'Robo' WHERE id = ?", (org,))
        other = ASHBY.replace("tiny-robots", "robo")
        r = self.flag("robo", {ASHBY: ashby("Vision Intern"), other: ashby("A", "B", "C")})
        self.assertEqual((r.org_id, r.open), (org, 1))
        before = tuple(self.conn.execute("SELECT site, slug, open_jobs, checked_at FROM boards").fetchone())
        r = self.flag("Robo", {other: ashby("A", "B", "C")})               # its board doesn't answer today
        self.assertEqual((r.org_id, r.open), (org, 1))
        self.assertEqual(tuple(self.conn.execute("SELECT site, slug, open_jobs, checked_at FROM boards").fetchone()), before)

    def test_company_name(self):
        r = self.flag("Tiny Robots GmbH", {ASHBY: ashby("Robotics Intern", "Head of Sales", "Office Manager")})
        self.assertEqual((r.name, r.site, r.open, r.added), ("Tiny Robots GmbH", "ashby", 3, 1))
        self.assertEqual(self.titles(), ["Robotics Intern"])          # only jobs that can fit are saved
        self.assertEqual(self.conn.execute("SELECT g.name FROM opportunities o JOIN organizations g ON g.id = o.org_id")
                         .fetchone()[0], "Tiny Robots GmbH")

    def test_links_to_a_board_or_a_job(self):
        for link in ("https://jobs.ashbyhq.com/tiny-robots", "jobs.ashbyhq.com/tiny-robots/" + ID % 1 + "?utm_source=x"):
            r = self.flag(link, {ASHBY: ashby("Robotics Intern")})
            self.assertEqual((r.name, r.site), ("Tiny Robots", "ashby"))
        self.assertEqual(len(boards.flagged(self.conn)), 1)           # the same company twice is one row
        self.assertEqual(self.titles(), ["Robotics Intern"])

    def test_own_website_leads_to_the_board(self):
        r = self.flag("https://solar.example.org", {
            "https://solar.example.org": '<a href="/about">About</a> <a href="/karriere">Karriere</a>',
            "https://solar.example.org/karriere": '<iframe src="https://solar-ex.jobs.personio.de/?language=en"></iframe>',
            "https://solar-ex.jobs.personio.de/xml": PERSONIO})
        self.assertEqual((r.name, r.site, r.added), ("Solar Example GmbH", "personio", 1))
        row = self.conn.execute("SELECT * FROM opportunities").fetchone()
        self.assertEqual((row["location"], row["lists"], row["url"]),
                         ("Berlin", "summer", "https://solar-ex.jobs.personio.de/job/7"))
        self.assertIn("Build maps.", row["posting_text"])

    def test_no_board_still_flags_the_company(self):
        r = self.flag("Quiet Lab", {})
        self.assertIsNone(r.site)
        self.assertEqual([(b["name"], b["site"]) for b in boards.flagged(self.conn)], [("Quiet Lab", None)])

    def test_linkedin_and_empty_are_refused(self):
        for text in ("https://www.linkedin.com/company/tiny-robots", "  ", "x" * 300):
            with self.assertRaises(ValueError):
                self.flag(text, {})
            self.assertEqual(self.site.seen, [])
        self.assertEqual(boards.flagged(self.conn), [])

    def test_check_again_adds_only_new_jobs(self):
        self.flag("Tiny Robots", {ASHBY: ashby("Robotics Intern")})
        site = Site({ASHBY: ashby("Robotics Intern", "Computer Vision Intern")})
        self.assertEqual(boards.refresh(self.conn, site, cfg=CFG, postings_dir=self.dir, older_than_hours=20), 0)
        self.assertEqual(site.seen, [])                               # checked a moment ago
        self.assertEqual(boards.refresh(self.conn, site, cfg=CFG, postings_dir=self.dir), 1)
        self.assertEqual(self.titles(), ["Robotics Intern", "Computer Vision Intern"])
        self.assertEqual(boards.refresh(self.conn, Site({}), cfg=CFG, postings_dir=self.dir), 0)
        self.assertIn("404", boards.flagged(self.conn)[0]["error"])   # a broken board is reported, not dropped

    def test_new_summer_job_at_a_first_company_goes_on_today(self):
        """She waits for a job she can take there; one with the wrong dates, a long-term one or another company's isn't it."""
        profile = {"us_status": "f1", "work_authorized": []}
        self.flag("Tiny Robots", {ASHBY: ashby("Robotics Intern")})
        def look(*titles):
            jobs = ashby(*titles)
            jobs["jobs"][1]["descriptionPlain"] = "Start date: March 2027"
            boards.refresh(self.conn, Site({ASHBY: jobs}), cfg=CFG, postings_dir=self.dir, profile=profile)
            return [r["title"] for r in self.conn.execute(
                "SELECT o.title FROM rundown_items i JOIN opportunities o ON o.id = i.opportunity_id")]
        self.assertEqual(look("Robotics Intern", "Vision Intern"), [])
        boards.toggle_first(self.conn, 1)
        self.assertEqual(look("Robotics Intern", "Vision Intern", "Data Intern", "Research Scientist"), ["Data Intern"])

    def test_unflag_takes_untouched_jobs_along(self):
        self.flag("Tiny Robots", {ASHBY: ashby("Robotics Intern", "Computer Vision Intern")})
        self.conn.execute("UPDATE opportunities SET status = 'applied' WHERE title = 'Robotics Intern'")
        boards.unflag(self.conn, boards.flagged(self.conn)[0]["id"])
        self.assertEqual((boards.flagged(self.conn), self.titles()), ([], ["Robotics Intern"]))


class Fits(unittest.TestCase):
    def test_which_jobs_are_saved(self):
        def lst(title):
            return boards.fits(title, CFG)
        for t in ("Robotics Intern", "Praktikum Data Science (m/w/d)", "Working Student Software Engineering",
                  "Master Thesis Computer Vision"):
            self.assertEqual(lst(t), "summer", t)
        for t in ("Software Engineer", "Machine Learning Engineer", "Research Scientist", "Platform Engineer", "Engineering, Product"):
            self.assertEqual(lst(t), "long", t)
        for t in ("Senior Software Engineer", "Staff Research Scientist", "HR Intern", "Working Student Sales",
                  "Account Executive", "Office Manager", "Sales Engineer",
                  "Business Developer B2B"):
            self.assertIsNone(lst(t), t)


class BerlinFeed(unittest.TestCase):
    def test_arbeitnow(self):
        def job(title, place):
            return {"company_name": "Example GmbH", "title": title, "location": place, "url": f"https://www.example.org/{title[:3]}",
                    "description": "&lt;p&gt;Build maps.&lt;/p&gt;", "created_at": 1798666811, "job_types": []}
        url = "https://www.example.org/api"
        site = Site({url + "?page=1": {"data": [job("Data Intern", "Berlin"), job("Software Intern", "Bonn"),
                                               job("Senior Engineer", "Berlin")], "links": {"next": "x"}},
                     url + "?page=2": {"data": [job("Robotics Engineer", "Berlin, Germany")], "links": {"next": None}}})
        got = scout_sources.fetch_arbeitnow(site, url, {"place": "berlin", "pages": 4}, CFG)
        self.assertEqual([(p.title, p.lists_hint) for p in got], [("Data Intern", "summer"), ("Robotics Engineer", "long")])
        self.assertEqual((got[0].text, got[0].posted), ("Build maps.", "2026-12-30"))
        self.assertEqual(len(site.seen), 2)


class Page(WebBase):
    def app(self, site=None):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        return TestClient(create_app(self.db_path, today=lambda: DAY1, fetcher=site,
                                     postings_dir=Path(self.kw["out_dir"]) / "postings", allowed_hosts=("testserver",), rundown_pick=lambda c, d: []), follow_redirects=False)

    def test_bar_on_the_jobs_page(self):
        c = self.app(Site({ASHBY: ashby("Robotics Intern", "Office Manager")}))
        self.assertIn('action="/companies"', c.get("/jobs").text)
        r = c.post("/companies", data={"company": "Tiny Robots"})
        page = c.get(r.headers["location"]).text
        self.assertIn("2 open jobs", page)
        self.assertIn("Robotics Intern", page)
        only = c.get("/jobs?show=flagged").text
        self.assertIn("Robotics Intern", only)
        self.assertNotIn("Research Intern", only)                     # Org A isn't flagged
        self.assertIn("★", only)

    def test_nothing_found_and_remove(self):
        c = self.app(Site({}))
        r = c.post("/companies", data={"company": "Quiet Lab"})
        page = c.get(r.headers["location"]).text
        self.assertIn("No job board found for Quiet Lab", page)
        bid = boards.flagged(self.conn)[0]["id"]
        c.post(f"/companies/{bid}/remove")
        self.assertEqual(boards.flagged(self.conn), [])

    def test_put_first(self):
        """A company she has a referral at: its jobs lead the Jobs list and Today, whatever their score."""
        from jobsearch.agents import rundown
        c = self.app(Site({ASHBY: ashby("Data Intern", location="Nowhere")}))
        c.post("/companies", data={"company": "Tiny Robots"})
        mine = self.conn.execute("SELECT id FROM opportunities WHERE title = 'Data Intern'").fetchone()[0]
        self.conn.execute("UPDATE opportunities SET deadline = '2027-01-03' WHERE id = ?", (self.opp,))
        rundown.add(self.conn, self.opp, DAY1), rundown.add(self.conn, mine, DAY1)
        first = lambda path: "Data" if (p := c.get(path).text).index("Data Intern") < p.index("Research Intern") else "Research"
        self.assertEqual((first("/jobs"), first("/today")), ("Research", "Research"))
        bid = boards.flagged(self.conn)[0]["id"]
        c.post(f"/companies/{bid}/first")
        self.assertEqual((first("/jobs"), first("/today")), ("Data", "Data"))
        self.assertIn("Put first by you", c.get("/today").text)
        c.post(f"/companies/{bid}/first")                             # the same button undoes it
        self.assertEqual(first("/today"), "Research")

    def test_linkedin_link(self):
        c = self.app(Site({}))
        r = c.post("/companies", data={"company": "https://www.linkedin.com/company/x"})
        self.assertIn("LinkedIn", c.get(r.headers["location"]).text)
