"""Scout fetcher: LinkedIn refusal, robots.txt, pacing, ATS detection and parsing. No network:
httpx.MockTransport serves every request; fixtures are trimmed real public ATS responses."""
import json
import unittest
from pathlib import Path

import httpx

from jobsearch.agents import scout_fetch as sf

FIX = Path(__file__).parent / "fixtures" / "scout"


def load(name):
    return json.loads((FIX / name).read_text())


class Recorder:
    """A mock transport that records requests; robots.txt allows all unless set."""

    def __init__(self, robots="User-agent: *\nAllow: /\n", pages=None, error=None):
        self.robots, self.pages, self.error, self.seen = robots, pages or {}, error, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(str(request.url))
        if self.error:
            raise self.error
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=self.robots)
        body = self.pages.get(str(request.url), "<html><body><p>hello page</p></body></html>")
        return httpx.Response(200, text=body)


def fetcher(rec, **kw):
    clock = {"t": 0.0}
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        clock["t"] += s

    f = sf.Fetcher(client=httpx.Client(transport=httpx.MockTransport(rec)), sleep=sleep,
                   clock=lambda: clock["t"], **kw)
    return f, sleeps


class GuardTests(unittest.TestCase):
    def test_linkedin_refused(self):
        rec = Recorder()
        f, _ = fetcher(rec)
        for url in ("https://www.linkedin.com/jobs/view/1", "https://linkedin.com/in/x",
                    "https://uk.linkedin.com/company/y"):
            with self.assertRaises(sf.Blocked):
                f.get_text(url)
        self.assertEqual(rec.seen, [])

    def test_robots_disallow(self):
        f, _ = fetcher(Recorder(robots="User-agent: *\nDisallow: /jobs\n"))
        with self.assertRaises(sf.Blocked):
            f.get_text("https://ex.org/jobs/1")

    def test_pacing(self):
        f, sleeps = fetcher(Recorder())
        f.get_text("https://ex.org/a")
        f.get_text("https://ex.org/b")
        self.assertTrue(any(s > 0 for s in sleeps))
        sleeps.clear()
        f.get_text("https://other.org/a")
        # Only the wait between other.org's own robots.txt and its page; nothing carried from ex.org.
        self.assertEqual(len([s for s in sleeps if s > 0]), 1)

    def test_network_error_is_fetcherror(self):
        f, _ = fetcher(Recorder(error=httpx.ConnectError("down")))
        with self.assertRaises(sf.FetchError) as cm:
            f.get_text("https://ex.org/a")
        self.assertNotIsInstance(cm.exception, httpx.HTTPError)

    def test_http_429_is_fetcherror(self):
        def handler(req):
            if req.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(429, text="slow down")
        f = sf.Fetcher(client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)
        with self.assertRaises(sf.FetchError):
            f.get_text("https://ex.org/a")


class DetectTests(unittest.TestCase):
    def test_detect_ats(self):
        self.assertEqual(sf.detect_ats("https://boards.greenhouse.io/acme/jobs/123"),
                         ("greenhouse", {"board": "acme", "id": "123"}))
        self.assertEqual(sf.detect_ats("https://job-boards.greenhouse.io/acme/jobs/456?gh_jid=456"),
                         ("greenhouse", {"board": "acme", "id": "456"}))
        u = "6ed76ce8-4156-4b60-b120-403538bd66cd"
        self.assertEqual(sf.detect_ats(f"https://jobs.lever.co/acme/{u}"), ("lever", {"company": "acme", "id": u}))
        self.assertEqual(sf.detect_ats(f"https://jobs.ashbyhq.com/acme/{u}"), ("ashby", {"board": "acme", "id": u}))
        name, keys = sf.detect_ats(
            "https://acme.wd5.myworkdayjobs.com/en-US/External/job/Boston-MA/Robotics-Intern_R123")
        self.assertEqual(name, "workday")
        self.assertEqual(keys["tenant"], "acme")
        self.assertEqual(keys["site"], "External")
        self.assertEqual(keys["path"], "/job/Boston-MA/Robotics-Intern_R123")
        self.assertIsNone(sf.detect_ats("https://example.org/careers"))


class ParseTests(unittest.TestCase):
    def check(self, p, ext_id):
        self.assertTrue(p.org and p.title and p.text)
        self.assertNotIn("<", p.text)
        self.assertNotIn("&lt;", p.text)
        self.assertEqual(p.external_id, ext_id)

    def test_parse_greenhouse(self):
        p = sf.parse_greenhouse(load("greenhouse.json"))
        self.check(p, "8851677002")
        self.assertEqual(p.org, "Duolingo")
        self.assertEqual(p.location, "New York, NY")
        self.assertEqual(p.ats, "greenhouse")

    def test_parse_lever(self):
        p = sf.parse_lever(load("lever.json"), company="palantir")
        self.check(p, "6ed76ce8-4156-4b60-b120-403538bd66cd")
        self.assertEqual(p.org, "Palantir")
        self.assertIn("Singapore", p.location)

    def test_parse_ashby(self):
        p = sf.parse_ashby(load("ashby.json"), "085e48b9-793b-4d35-840f-bd3f36640648", board="ramp")
        self.check(p, "085e48b9-793b-4d35-840f-bd3f36640648")
        self.assertEqual(p.title, "Organic Growth Lead, International")
        self.assertEqual(p.org, "Ramp")

    def test_parse_workday(self):
        p = sf.parse_workday(load("workday.json"))
        self.check(p, "R12345")
        self.assertEqual(p.org, "Example Robotics Inc.")
        self.assertIn("Boston, MA", p.location)
        self.assertIn("Toronto, ON", p.location)


class TextTests(unittest.TestCase):
    def test_html_to_text(self):
        t = sf.html_to_text((FIX / "page.html").read_text())
        self.assertNotIn("SECRET_SCRIPT", t)
        self.assertNotIn("NAVMENU", t)
        self.assertNotIn("color:red", t)
        self.assertIn("We study computer vision for human rights research.", t)

    def test_links(self):
        ls = sf.links((FIX / "page.html").read_text(), "https://lab.example.org/careers")
        self.assertIn(("https://lab.example.org/jobs/summer-fellowship", "Summer Research Fellowship 2027"), ls)
        self.assertIn(("https://other.org/apply", "Apply elsewhere"), ls)

    def test_normalize_url(self):
        self.assertEqual(sf.normalize_url("https://www.Ex.org/jobs/1/?utm_source=x#top"), "https://ex.org/jobs/1")
        self.assertEqual(sf.normalize_url("https://ex.org/jobs?gh_jid=55&utm_medium=y"),
                         "https://ex.org/jobs?gh_jid=55")


class FetchPostingTests(unittest.TestCase):
    def test_fetch_greenhouse_via_api(self):
        api = "https://boards-api.greenhouse.io/v1/boards/duolingo/jobs/8851677002"
        rec = Recorder(pages={api: json.dumps(load("greenhouse.json"))})
        f, _ = fetcher(rec)
        p = sf.fetch_posting("https://boards.greenhouse.io/duolingo/jobs/8851677002", f)
        self.assertEqual(p.org, "Duolingo")
        self.assertEqual(p.source, "ats")
        self.assertIn(api, rec.seen)

    def test_fetch_generic_page(self):
        url = "https://lab.example.org/careers"
        f, _ = fetcher(Recorder(pages={url: (FIX / "page.html").read_text()}))
        p = sf.fetch_posting(url, f)
        self.assertIn("computer vision", p.text)
        self.assertEqual(p.source, "paste")

    def test_fetch_empty_text_raises(self):
        url = "https://lab.example.org/empty"
        f, _ = fetcher(Recorder(pages={url: "<html><script>x</script></html>"}))
        with self.assertRaises(sf.FetchError):
            sf.fetch_posting(url, f)


if __name__ == "__main__":
    unittest.main()


class SharedHostPacingTests(unittest.TestCase):
    def test_workday_tenants_share_pacing(self):
        # Different Workday tenants run on the same servers (they 429 together), so they share one pace.
        f, sleeps = fetcher(Recorder())
        f.get_text("https://a.wd5.myworkdayjobs.com/x")
        sleeps.clear()
        f.get_text("https://b.wd1.myworkdayjobs.com/y")
        self.assertTrue(any(s >= 3 - 1e-9 for s in sleeps))
