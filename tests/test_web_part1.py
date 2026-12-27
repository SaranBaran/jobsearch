"""UI part 1, task 1: shared nav, / -> /today, tracker at /status, renamed applied button, next links."""
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from jobsearch import db, tracker
from jobsearch.agents import packet, rundown
from tests.test_web_c import WebBase


class NavAndRedirects(WebBase):
    def test_root_redirects_to_today(self):
        r = self.client().get("/")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "/today")

    def test_every_page_has_nav(self):
        c = self.client()
        for path in ("/today", "/status", "/scout"):
            body = c.get(path).text
            for href in ("/today", "/status", "/scout"):
                self.assertIn(f'href="{href}"', body, (path, href))

    def test_applied_button_renamed(self):
        body = self.client().get("/scout").text
        self.assertIn("✓ I applied on their site", body)
        self.assertIn("The app doesn't apply for you here.", body)
        self.assertNotIn(">I applied<", body)

    def test_message_carries_next_link(self):
        body = self.client().get("/today?msg=x&next=/scout&nextlabel=Open%20jobs").text
        self.assertIn("x", body)
        self.assertIn('<a href="/scout">Open jobs</a>', body)

    def test_status_shows_waiting_lists(self):
        pid = tracker.upsert_person(self.conn, "Waiting Wendy", self.org_a)
        self.conn.execute("UPDATE people SET li_request_at = ? WHERE id = ?", ("2026-12-20", pid))
        self.conn.commit()
        body = self.client().get("/status").text
        self.assertIn("Waiting for LinkedIn acceptance", body)
        self.assertIn("Waiting Wendy", body)


class TodayJobs(WebBase):
    """Approve / skip / retry / applied on the Today jobs block, with an inline fake packet runner."""

    def setUp(self):
        super().setUp()
        self.out = tempfile.TemporaryDirectory()
        self.addCleanup(self.out.cleanup)
        self.dirs = (Path(self.out.name) / "cvs", Path(self.out.name) / "covers")
        for d in self.dirs:
            d.mkdir()
        p = mock.patch.object(packet, "out_dirs", lambda: self.dirs)
        p.start()
        self.addCleanup(p.stop)
        self.item = self.conn.execute(
            "INSERT INTO rundown_items (opportunity_id, list, kind, first_shown) VALUES (?, 'summer', 'target', ?)",
            (self.opp, "2027-01-04")).lastrowid
        self.conn.commit()
        self.started = []

    def runner(self, verdict="pass"):
        def run(item_id):
            self.started.append(item_id)
            for d in self.dirs:
                (d / "Org-A.docx").write_bytes(b"docx")
            c = db.connect(self.db_path)
            rundown.finish(c, item_id, packet.Result("Org-A", self.dirs[0] / "Org-A.docx", self.dirs[1] / "Org-A.docx",
                                                     verdict, [] if verdict == "pass" else ["Check the dates."]))
            c.close()
        return run

    def client_with(self, runner, search=None):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        from tests.test_people_score import CFG
        app = create_app(self.db_path, draft_kw=self.kw, people_cfg=CFG, today=lambda: date(2027, 1, 4),
                         allowed_hosts=("testserver",), packet_runner=runner, people_search=search,
                         discover=lambda conn, org: None)
        return TestClient(app, follow_redirects=False)

    def test_web_approve_twice_starts_once(self):
        c = self.client_with(self.runner())
        for _ in range(2):
            r = c.post(f"/today/job/{self.item}/approve", data={"why": "I like it"})
            self.assertEqual(r.headers["location"], "/today#step-4")
        self.assertEqual(self.started, [self.item])

    def test_web_approve_to_ready(self):
        c = self.client_with(self.runner())
        body = c.get("/today").text
        self.assertIn("Decide", body)
        self.assertIn("Why this job?", body)
        c.post(f"/today/job/{self.item}/approve", data={"why": "I like it"})
        row = self.conn.execute("SELECT * FROM rundown_items WHERE id=?", (self.item,)).fetchone()
        self.assertEqual((row["status"], row["why"], row["why_source"]), ("ready", "I like it", "typed"))
        body = c.get("/today").text
        self.assertIn("You submit these", body)
        self.assertIn(f'/today/job/{self.item}/cv', body)
        self.assertIn(f'/today/job/{self.item}/letter', body)
        self.assertIn("✓ I applied on their site", body)
        self.assertEqual(c.get(f"/today/job/{self.item}/cv").content, b"docx")
        self.assertEqual(c.get(f"/today/job/{self.item}/letter").status_code, 200)

    def test_file_route_refuses_other_files(self):
        c = self.client_with(self.runner())
        (Path(self.out.name) / "secret.docx").write_bytes(b"no")
        self.conn.execute("UPDATE rundown_items SET packet_name = '../secret' WHERE id=?", (self.item,))
        self.conn.commit()
        self.assertEqual(c.get(f"/today/job/{self.item}/cv").status_code, 404)
        self.assertEqual(c.get(f"/today/job/{self.item}/other").status_code, 404)

    def test_failed_shows_error_and_retry(self):
        c = self.client_with(self.runner("failed"))
        c.post(f"/today/job/{self.item}/approve", data={"why": "x"})
        body = c.get("/today").text
        self.assertIn("Check the dates.", body)
        self.assertIn(f"/today/job/{self.item}/retry", body)
        c.post(f"/today/job/{self.item}/retry")
        self.assertEqual(self.started, [self.item, self.item])      # failed -> making again keeps the stored why
        self.assertEqual(self.conn.execute("SELECT why FROM rundown_items").fetchone()[0], "x")

    def test_web_skip(self):
        self.client_with(self.runner()).post(f"/today/job/{self.item}/skip")
        self.assertEqual(self.conn.execute("SELECT status FROM rundown_items").fetchone()[0], "skipped")

    def _nextlink(self, r):
        from urllib.parse import parse_qs, urlparse
        return parse_qs(urlparse(r.headers["location"]).query)

    def test_web_applied_with_dive(self):
        c = self.client_with(self.runner())
        c.post(f"/today/job/{self.item}/approve", data={"why": ""})
        r = c.post(f"/today/job/{self.item}/applied", data={"dive": "1"})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.conn.execute("SELECT status FROM opportunities WHERE id=?", (self.opp,)).fetchone()[0],
                         "applied")
        self.assertEqual(self.conn.execute("SELECT status FROM rundown_items").fetchone()[0], "applied")
        # Org A has people in the pool, so a dive pick is made and the message links to step 5.
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks WHERE purpose='dive'").fetchone()[0], 1)
        q = self._nextlink(r)
        self.assertEqual((q["next"], q["nextlabel"]), (["/today#step-5"], ["Open Today"]))

    def _empty_org_item(self):
        org = tracker.get_or_create_org(self.conn, "Lumen Optics", in_tracker=0)
        opp = tracker.add_opportunity(self.conn, org, "Camera Software Intern", lists="summer")
        item = self.conn.execute("INSERT INTO rundown_items (opportunity_id, list, first_shown) VALUES (?, 'summer', ?)",
                                 (opp, "2027-01-04")).lastrowid
        self.conn.commit()
        return opp, item

    def test_applied_dive_nobody_found_links_to_scout_with_backup_links(self):
        opp, item = self._empty_org_item()
        r = self.client_with(self.runner(), search=lambda o, t: []).post(f"/today/job/{item}/applied",
                                                                         data={"dive": "1"})
        q = self._nextlink(r)
        self.assertTrue(q["next"][0].startswith("/scout?"))
        self.assertIn("google.com", q["next"][0])           # the backup search links travel with it
        self.assertIn("nobody either", q["msg"][0])

    def test_applied_dive_search_error_links_to_scout(self):
        from jobsearch.agents import people_search as ps
        opp, item = self._empty_org_item()

        def boom(o, t):
            raise ps.NoKey("no key")
        r = self.client_with(self.runner(), search=boom).post(f"/today/job/{item}/applied", data={"dive": "1"})
        q = self._nextlink(r)
        self.assertTrue(q["next"][0].startswith("/scout?"))
        self.assertTrue(q["nextlabel"][0])

    def test_applied_dive_suggestions_link_to_scout_pick(self):
        from jobsearch.agents import people_search as ps
        opp, item = self._empty_org_item()
        hit = ps.Hit("team", "Alex Example", "Engineer", "https://www.linkedin.com/in/alex")
        r = self.client_with(self.runner(), search=lambda o, t: [hit]).post(f"/today/job/{item}/applied",
                                                                           data={"dive": "1"})
        self.assertIn(f"pick={opp}", self._nextlink(r)["next"][0])

    def test_applied_unknown_job_has_next_link(self):
        r = self.client_with(self.runner()).post("/today/job/9999/applied")
        q = self._nextlink(r)
        self.assertEqual((q["next"], q["nextlabel"]), (["/today#step-4"], ["Back to jobs"]))

    def _default_runner_client(self):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        app = create_app(self.db_path, draft_kw=self.kw, today=lambda: date(2027, 1, 4), allowed_hosts=("testserver",))
        return app, TestClient(app, follow_redirects=False)

    def test_default_runner_makes_packet_in_thread(self):
        app, c = self._default_runner_client()
        res = packet.Result("Org-A", None, None, "pass", [])
        with mock.patch.object(packet, "make", return_value=res) as m:
            c.post(f"/today/job/{self.item}/approve", data={"why": "w"})
            for t in app.state.packet_threads:
                t.join(5)
        self.assertEqual(m.call_args.kwargs["why"], "w")
        self.assertEqual(self.conn.execute("SELECT status FROM rundown_items").fetchone()[0], "ready")

    def test_default_runner_failure_becomes_failed(self):
        app, c = self._default_runner_client()
        with mock.patch.object(packet, "make", side_effect=RuntimeError("boom")):
            c.post(f"/today/job/{self.item}/approve", data={"why": "w"})
            for t in app.state.packet_threads:
                t.join(5)
        row = self.conn.execute("SELECT status, error FROM rundown_items").fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertIn("RuntimeError", row["error"])


if __name__ == "__main__":
    unittest.main()
