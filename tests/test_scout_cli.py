"""Scout CLI and web page. Temp DB and temp postings dir; network replaced by a mock transport."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from jobsearch import cli, llm
from jobsearch.config import ROOT, settings
from jobsearch.agents import scout_fetch


REAL_FETCHER = scout_fetch.Fetcher


def mock_fetcher(*a, **kw):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="<html><body><p>Summer 2027 research intern in a robotics lab.</p></body></html>")
    return REAL_FETCHER(client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)


class CliBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.db = str(d / "t.db")
        patches = {"postings_dir": str(d / "postings"), "profile": str(ROOT / "config" / "scout.example.yaml"),
                   "watch": str(d / "watch.yaml")}
        self.p1 = mock.patch.dict(settings["scout"], patches)
        self.p2 = mock.patch.object(scout_fetch, "Fetcher", side_effect=mock_fetcher)
        self.p1.start()
        self.p2.start()
        self.job = d / "job.txt"
        self.job.write_text("Summer 2027. Research on robot perception in our lab. Publish papers.")

    def tearDown(self):
        self.p2.stop()
        self.p1.stop()
        self.tmp.cleanup()

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["--db", self.db, *args])
        return code, out.getvalue()


class CliTests(CliBase):
    def add(self):
        return self.run_cli("scout", "add", "--text", str(self.job), "--org", "Example Lab",
                            "--title", "Summer Research Intern", "--url", "https://ex.org/j/1")

    def test_cli_add_text_and_rank(self):
        code, out = self.add()
        self.assertEqual(code, 0)
        self.assertIn("added #1", out)
        code, out = self.run_cli("scout", "rank", "--list", "summer")
        self.assertEqual(code, 0)
        self.assertIn("Example Lab", out)
        self.assertTrue((Path(settings["scout"]["postings_dir"]) / "1.txt").exists())

    def test_cli_add_twice(self):
        self.add()
        code, out = self.add()
        self.assertIn("already have #1", out)

    def test_cli_add_url_fetches(self):
        # A generic page has no org field: the CLI asks for --org instead of guessing.
        code, out = self.run_cli("scout", "add", "https://lab.example.org/jobs/7")
        self.assertEqual(code, 1)
        self.assertIn("--org", out)
        code, out = self.run_cli("scout", "add", "https://lab.example.org/jobs/7", "--org", "Example Lab",
                                 "--title", "Research Intern")
        self.assertEqual(code, 0)
        self.assertIn("added #1", out)

    def test_cli_rank_both_headers(self):
        self.add()
        code, out = self.run_cli("scout", "rank")
        self.assertIn("SUMMER 2027", out)
        self.assertIn("LONG-TERM", out)

    def test_cli_llm_unreachable(self):
        self.add()
        with mock.patch.object(llm, "chat", side_effect=llm.LLMUnavailable("down")):
            code, out = self.run_cli("scout", "rank", "--llm")
        self.assertEqual(code, 0)
        self.assertIn("LLM not reachable", out)

    def test_cli_add_linkedin_refused(self):
        code, out = self.run_cli("scout", "add", "https://www.linkedin.com/jobs/view/1")
        self.assertEqual(code, 1)
        self.assertIn("LinkedIn", out)

    def test_cli_set_and_show(self):
        self.add()
        code, _ = self.run_cli("scout", "set", "1", "--list", "both")
        self.assertEqual(code, 0)
        code, out = self.run_cli("scout", "show", "1")
        self.assertIn("summer,long", out)
        self.assertIn("score parts", out.lower())

    def test_cli_watch_add_and_check(self):
        code, out = self.run_cli("scout", "watch", "--add", "https://lab.example.org/opps", "--name", "Lab")
        self.assertEqual(code, 0)
        code, out = self.run_cli("scout", "watch")
        self.assertIn("baseline saved", out)

    def test_cli_h1b_file(self):
        code, out = self.run_cli("scout", "h1b-update", "--file", str(ROOT / "tests/fixtures/scout/h1b_sample.csv"))
        self.assertEqual(code, 0)
        self.assertIn("2025", out)

    def test_web_scout_page(self):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        self.add()
        c = TestClient(create_app(self.db, allowed_hosts=("testserver",)))
        r = c.get("/scout?list=long")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Long-term", r.text)
        r = c.get("/scout")
        self.assertIn("Example Lab", r.text)



def refresh_fetcher(*a, **kw):
    """List at ok.example serves one markdown row; down.example answers 500."""
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.host == "down.example":
            return httpx.Response(500)
        if req.url.host == "ok.example":
            return httpx.Response(200, text="| Company | Position | Location | Posting |\n|---|---|---|---|\n"
                                            "| Example Lab | Robotics Research Intern | Berlin | "
                                            "<a href=\"https://jobs.ok.example/r1\">Apply</a> |\n")
        return httpx.Response(200, text="<html><body><p>Summer 2027 research intern in a robotics lab.</p></body></html>")
    return REAL_FETCHER(client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)


class RefreshCli(CliBase):
    def test_refresh_cli_reports_failed_source(self):
        sources = [{"name": "ok-list", "url": "https://ok.example/list.md", "format": "markdown_table",
                    "lists": "summer"},
                   {"name": "down-list", "url": "https://down.example/list.md", "format": "markdown_table",
                    "lists": "summer"}]
        with mock.patch.dict(settings["scout"], {"list_sources": sources}), \
                mock.patch.object(scout_fetch, "Fetcher", side_effect=refresh_fetcher):
            code, out = self.run_cli("scout", "refresh")
        self.assertEqual(code, 0)
        line = next(ln for ln in out.splitlines() if ln.startswith("down-list"))
        self.assertIn("FAILED", line)
        ok = next(ln for ln in out.splitlines() if ln.startswith("ok-list"))
        self.assertIn("added    1", ok)
        self.assertIn("No pages watched yet", out)          # the watch check runs too
        self.assertIn("Posting text: fetched", out)         # fetch-text runs after the imports

    def test_refresh_lists_pass_fetches_nothing_and_loads_profile_once(self):
        from jobsearch.agents import scout_sources
        sources = [{"name": "ok-list", "url": "https://ok.example/list.md", "format": "markdown_table", "lists": "summer"}]
        real = scout_sources.import_lists
        seen = {}
        def spy(*a, **kw):
            seen.update(kw)
            return real(*a, **kw)
        from jobsearch.agents import scout_profile
        real_load = scout_profile.load_profile
        loads = []
        def counting(*a, **kw):
            loads.append(1)
            return real_load(*a, **kw)
        with mock.patch.dict(settings["scout"], {"list_sources": sources}), \
                mock.patch.object(scout_fetch, "Fetcher", side_effect=refresh_fetcher), \
                mock.patch.object(scout_sources, "import_lists", side_effect=spy), \
                mock.patch.object(scout_profile, "load_profile", side_effect=counting):
            code, out = self.run_cli("scout", "refresh")
        self.assertEqual(code, 0)
        self.assertEqual(seen.get("fetch_limit"), 0)
        self.assertEqual(len(loads), 1)
        self.assertIn("Posting text: fetched 1", out)       # fetch-text did the fetching
        self.assertIn("blocked 0", out)

    def test_fetch_text_and_reclassify_cli(self):
        code, out = self.run_cli("scout", "fetch-text", "--limit", "3")
        self.assertEqual(code, 0)
        self.assertIn("Posting text: fetched 0, failed 0, LinkedIn skipped 0, blocked 0", out)
        code, out = self.run_cli("scout", "reclassify", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("0 row(s) would change", out)


if __name__ == "__main__":
    unittest.main()
