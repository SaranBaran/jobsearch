"""Stage 6: review commands, automatic review after drafting, verdict on the daily list."""
import contextlib
import io
from pathlib import Path
from unittest import mock

from jobsearch import llm
from jobsearch import cli, db
from jobsearch.agents import outreach, reviewer
from jobsearch.config import settings
from tests.test_people_today import DAY1, TodayBase


class CliBase(TodayBase):
    """TodayBase's people + facts, with settings pointed at the temp files (as the CLI reads settings)."""

    def run_cli(self, *args):
        self.conn.commit()
        out = io.StringIO()
        with mock.patch.dict(settings["outreach"], {"profile": str(self.profile), "out_dir": str(self.out)}), \
                mock.patch.object(outreach.factbank, "approved_facts",
                                  side_effect=lambda use=None, path=None, _f=outreach.factbank.approved_facts: _f(use, self.facts)), \
                mock.patch.object(outreach.factbank, "load",
                                  side_effect=lambda path=None, _f=outreach.factbank.load: _f(self.facts)), \
                contextlib.redirect_stdout(out):
            with mock.patch.object(llm, "chat", side_effect=llm.LLMUnavailable("no model in tests")):     # its notes never block
                code = cli.main(["--db", self.db_path, *args])
        return code, out.getvalue()

    def draft(self, **kw):
        return outreach.draft(self.conn, self.ids["Ada A1"], today=DAY1, **self.kw, **kw)


class ReviewCommands(CliBase):
    def test_review_file_prints_pass(self):
        d = self.draft(why="Your work on mesh segmentation is close to mine")
        code, text = self.run_cli("review", "file", str(d.path))
        self.assertEqual(code, 0)
        self.assertIn(f"REVIEW  {d.path.resolve()}   round 1 of 3   PASS", text)

    def test_review_accept_flow(self):
        d = self.draft(why="I read Dr. Chen's paper on mesh segmentation")
        _, text = self.run_cli("review", "loop", str(d.path))
        self.assertIn("NEEDS_YOU", text)
        rid = self.conn.execute("SELECT max(id) FROM reviews").fetchone()[0]
        _, text = self.run_cli("review", "accept", str(rid), "Chen", "--note", "her lab page")
        self.assertIn("PASS_WITH_OK", text)
        self.assertIn("- Chen: her lab page", text)

    def test_review_status_none_after_edit(self):
        d = self.draft(why="Your work on mesh segmentation is close to mine")
        self.run_cli("review", "file", str(d.path))
        _, text = self.run_cli("review", "status")
        self.assertIn(f"pass        {d.path}", text)
        d.path.write_text(d.path.read_text(encoding="utf-8") + "\nedited\n", encoding="utf-8")
        _, text = self.run_cli("review", "status")
        self.assertIn(f"none        {d.path}", text)

    def test_outreach_draft_runs_review(self):
        _, text = self.run_cli("outreach", "draft", str(self.ids["Ada A1"]),
                               "--why", "Your work on mesh segmentation is close to mine")
        self.assertIn("REVIEW  ", text)


class TodayVerdicts(CliBase):
    def test_people_today_shows_verdicts(self):
        _, text = self.run_cli("people", "today")
        self.assertIn("review: ", text)

    def test_today_page_shows_verdict(self):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        from tests.test_people_today import CFG
        self.today()
        self.conn.commit()
        page = TestClient(create_app(self.db_path, draft_kw=self.kw, people_cfg=CFG, today=lambda: DAY1,
                                      allowed_hosts=("testserver",))).get("/today")
        self.assertIn("Review:", page.text)


class SavePosting(CliBase):
    def test_posting_copied(self):
        job = self.out.parent / "job.txt"
        job.write_text("Research intern at Example Lab")
        with mock.patch.dict(settings["scout"], {"postings_dir": str(self.out.parent / "postings")}):
            rel = cli._save_posting(str(job), "eth-lab")
        self.assertRegex(rel, r"eth-lab-[0-9a-f]{8}\.txt$")
        self.assertEqual(Path(rel).read_text(), "Research intern at Example Lab")


class RelativePaths(CliBase):
    def test_relative_path_matches_status(self):
        import os
        d = self.draft(why="Your work on mesh segmentation is close to mine")
        cwd = os.getcwd()
        os.chdir(d.path.parent)
        try:
            _, text = self.run_cli("review", "file", d.path.name)
        finally:
            os.chdir(cwd)
        self.assertIn("PASS", text)
        self.assertEqual(reviewer.current_status(self.conn, d.path), "pass")

    def test_needs_you_prints_review_id(self):
        d = self.draft(why="I read Dr. Chen's paper on mesh segmentation")
        _, text = self.run_cli("review", "file", str(d.path))
        rid = self.conn.execute("SELECT max(id) FROM reviews").fetchone()[0]
        self.assertIn(f"review accept {rid} <item>", text)
