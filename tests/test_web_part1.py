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
        body = self.client().get("/today?msg=Zebra%20note%2042&next=/scout&nextlabel=Open%20jobs").text
        self.assertIn("Zebra note 42", body)
        self.assertIn('<a href="/scout">Open jobs</a>', body)

    def test_safe_next_refuses_backslash(self):
        from jobsearch.web.app import _safe_next
        self.assertEqual(_safe_next("/\\evil.example"), "")
        self.assertEqual(_safe_next("//evil.example"), "")
        self.assertEqual(_safe_next("/today#step-4"), "/today#step-4")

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
                         discover=lambda conn, org: None, rundown_pick=lambda conn, day: [],
                         reply_scan=lambda wanted: set())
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

    def client_chat(self, chat_fn):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        from tests.test_people_score import CFG
        app = create_app(self.db_path, draft_kw=self.kw, people_cfg=CFG, today=lambda: date(2027, 1, 4),
                         allowed_hosts=("testserver",), packet_runner=self.runner(), chat_fn=chat_fn,
                         discover=lambda conn, org: None, rundown_pick=lambda conn, day: [],
                         reply_scan=lambda wanted: set())
        return TestClient(app, follow_redirects=False)

    def stored(self):
        return tuple(self.conn.execute("SELECT why, why_source FROM rundown_items WHERE id=?", (self.item,)).fetchone())

    def local_llm(self, with_text=True):
        """Auto-fill needs a localhost model setting and a posting text; set both (config may differ here)."""
        p = mock.patch.dict("jobsearch.config.settings", {"llm": {"base_url": "http://localhost:11434/v1"}})
        p.start()
        self.addCleanup(p.stop)
        if with_text:
            self.conn.execute("UPDATE opportunities SET posting_text = 'Research on 3D mesh segmentation.' WHERE id=?",
                              (self.opp,))
            self.conn.commit()

    def test_autofill_stores_llm_text_and_prefills(self):
        self.local_llm()
        c = self.client_chat(lambda messages: " I like the research at Org A. ")
        r = c.post(f"/today/job/{self.item}/autofill")
        self.assertEqual(r.headers["location"], f"/today#job-{self.item}")
        self.assertEqual(self.stored(), ("I like the research at Org A.", "llm"))
        page = c.get("/today").text
        self.assertIn("I like the research at Org A.</textarea>", page)
        self.assertIn(f'/today/job/{self.item}/autofill', page)

    def test_autofill_without_llm(self):
        import httpx

        def down(messages):
            raise httpx.ConnectError("refused")
        self.local_llm()
        r = self.client_chat(down).post(f"/today/job/{self.item}/autofill")
        self.assertIn("Auto-fill+needs+the+local+model+%28Ollama%29+running%3B+type+it+instead.", r.headers["location"])
        self.assertEqual(self.stored(), (None, None))

    def test_autofill_needs_posting_text(self):
        self.local_llm(with_text=False)
        called = []
        r = self.client_chat(lambda m: called.append(1) or "x").post(f"/today/job/{self.item}/autofill")
        self.assertIn("Auto-fill+needs+the+posting+text", r.headers["location"])
        self.assertEqual((called, self.stored()), ([], (None, None)))

    def test_autofill_caps_two_sentences_400_chars(self):
        self.local_llm()
        c = self.client_chat(lambda m: "One. Two! Three? " + "x" * 500)
        c.post(f"/today/job/{self.item}/autofill")
        self.assertEqual(self.stored(), ("One. Two!", "llm"))
        c = self.client_chat(lambda m: "y" * 500)
        c.post(f"/today/job/{self.item}/autofill")
        self.assertEqual(len(self.stored()[0]), 400)

    def test_autofill_empty_reply(self):
        self.local_llm()
        r = self.client_chat(lambda m: "  ").post(f"/today/job/{self.item}/autofill")
        self.assertIn("The+local+model+gave+no+suggestion", r.headers["location"])
        self.assertEqual(self.stored(), (None, None))

    def test_autofill_refuses_remote_model(self):
        called = []
        self.local_llm()
        c = self.client_chat(lambda m: called.append(1) or "x")
        with mock.patch.dict("jobsearch.config.settings", {"llm": {"base_url": "https://api.example.com/v1"}}):
            c.post(f"/today/job/{self.item}/autofill")
        self.assertEqual((called, self.stored()), ([], (None, None)))

    def test_edit_makes_typed(self):
        self.local_llm()
        c = self.client_chat(lambda m: "I like Org A.")
        c.post(f"/today/job/{self.item}/autofill")
        c.post(f"/today/job/{self.item}/approve", data={"why": "I like Org A a lot.", "why_source": "llm"})
        self.assertEqual(self.stored(), ("I like Org A a lot.", "typed"))

    def test_unedited_llm_stays_llm(self):
        self.local_llm()
        c = self.client_chat(lambda m: "I like Org A.")
        c.post(f"/today/job/{self.item}/autofill")
        c.post(f"/today/job/{self.item}/approve", data={"why": "I like Org A.", "why_source": "typed"})
        self.assertEqual(self.stored(), ("I like Org A.", "llm"))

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
        app = create_app(self.db_path, draft_kw=self.kw, today=lambda: date(2027, 1, 4), allowed_hosts=("testserver",),
                         rundown_pick=lambda conn, day: [], reply_scan=lambda wanted: set())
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


class TodaySteps(WebBase):
    """The five-step Today page, Start today, replies and the one-person-once rule."""
    DAY = date(2027, 1, 4)

    def client_with(self, scan=None, accept=None, reply=None, pick=None):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        from tests.test_people_score import CFG
        app = create_app(self.db_path, draft_kw=self.kw, people_cfg=CFG, today=lambda: self.DAY,
                         allowed_hosts=("testserver",), reply_check=reply or self.reply,
                         accept_check=accept or (lambda conn, today: []),
                         rundown_pick=pick or (lambda conn, day: []), reply_scan=scan or (lambda wanted: set()))
        return TestClient(app, follow_redirects=False)

    def step(self, body, n):
        """The HTML of one step section."""
        start = body.index(f'<section id="step-{n}"')
        return body[start:body.index("</section>", start)]

    def connected(self, name, message="Hello there, thanks for connecting."):
        pid = tracker.upsert_person(self.conn, name, self.org_a)
        path = Path(self.kw["out_dir"])
        path.mkdir(parents=True, exist_ok=True)
        (path / f"{pid}.txt").write_text(message, encoding="utf-8")
        self.conn.execute("UPDATE people SET li_request_at=?, li_accepted_at=?, li_message_path=? WHERE id=?",
                          ("2027-01-01", "2027-01-03", str(path / f"{pid}.txt"), pid))
        self.conn.commit()
        return pid

    def test_steps_in_order(self):
        body = self.client_with().get("/today").text
        at = [body.index(f'id="step-{n}"') for n in range(1, 6)]
        self.assertEqual(at, sorted(at))
        self.assertIn("Auto-submit isn't built yet.", self.step(body, 1))
        self.assertIn("Start today", body)

    def test_empty_step_collapses(self):
        body = self.client_with().get("/today").text
        s2 = self.step(body, 2)
        self.assertIn("No replies waiting ✓", s2)
        self.assertNotIn("<form", s2)
        self.assertIn("No new connections ✓", self.step(body, 3))
        self.assertIn("No jobs yet — click Start today", self.step(body, 4))
        self.assertIn("No people for today ✓", self.step(body, 5))

    def test_start_today_with_failing_gmail(self):
        ann = tracker.upsert_person(self.conn, "Ann Example", self.org_a, email="ann@example.org")
        tracker.record_event(self.conn, "sent", person_id=ann, at=date(2027, 1, 1))
        self.conn.commit()

        def boom(*a):
            raise OSError("down")
        picked = []
        c = self.client_with(scan=boom, accept=boom, reply=boom, pick=lambda conn, day: picked.append(day) or [])
        r = c.post("/today/start")
        self.assertEqual(r.status_code, 303)
        self.assertTrue(r.headers["location"].startswith("/today?msg="))
        self.assertTrue(r.headers["location"].endswith("#step-1"))
        self.assertIn("Gmail+check+failed%3A+OSError", r.headers["location"])
        self.assertEqual(picked, [self.DAY])
        body = c.get("/today").text
        for n in range(1, 6):
            self.assertIn(f'id="step-{n}"', body)
        self.assertIn("Gmail check failed: OSError", self.step(body, 2))
        self.assertNotIn("down", self.step(body, 2))

    def test_start_today_rundown_error_is_a_line(self):
        def boom(conn, day):
            raise ValueError("bad profile")
        r = self.client_with(pick=boom).post("/today/start")
        self.assertIn("Job+list+failed%3A+ValueError", r.headers["location"])

    def test_old_make_route_still_works(self):
        r = self.client_with().post("/today/make")
        self.assertEqual(r.status_code, 303)
        self.assertTrue(r.headers["location"].endswith("#step-1"))
        self.assertTrue(self.conn.execute("SELECT count(*) FROM daily_picks").fetchone()[0] > 0)

    def test_person_shown_once(self):
        pid = self.connected("Zed Unique")
        self.conn.execute("INSERT INTO daily_picks (date, slot, kind, person_id, org_id, purpose) "
                          "VALUES (?, 200, 'person', ?, ?, 'chain')", (self.DAY.isoformat(), pid, self.org_a))
        self.conn.commit()
        body = self.client_with().get("/today").text
        self.assertEqual(body.count("Zed Unique"), 1)
        self.assertIn("Zed Unique", self.step(body, 3))

    def test_copy_button_present(self):
        pid = self.connected("Cora Copy")
        s3 = self.step(self.client_with().get("/today").text, 3)
        self.assertIn(f'data-copy="msg-{pid}"', s3)
        self.assertIn(f'id="msg-{pid}"', s3)
        self.assertIn("navigator.clipboard.writeText", s3)
        self.assertIn("✓ I sent it on LinkedIn", s3)

    def test_reply_row_and_buttons(self):
        from jobsearch.agents import replies
        ann = tracker.upsert_person(self.conn, "Ann Example", self.org_a, email="ann@example.org")
        replies.add_manual(self.conn, ann, self.DAY)
        self.conn.execute("UPDATE reply_hits SET source='gmail'")
        self.conn.commit()
        c = self.client_with()
        s2 = self.step(c.get("/today").text, 2)
        self.assertIn("Ann Example", s2)
        self.assertIn("replied by email", s2)
        self.assertIn("https://mail.google.com/mail/u/0/#search/from%3Aann%40example.org", s2)
        hit = replies.open_hits(self.conn)[0]["id"]
        r = c.post(f"/replies/{hit}/answered")
        self.assertEqual(r.headers["location"], "/today#step-2")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE type='replied'").fetchone()[0], 1)
        s2 = self.step(c.get("/today").text, 2)
        self.assertIn("No replies waiting ✓", s2)
        self.assertIn("Done today (1)", s2)

    def test_dismiss_route(self):
        from jobsearch.agents import replies
        ann = tracker.upsert_person(self.conn, "Ann Example", self.org_a, email="ann@example.org")
        replies.add_manual(self.conn, ann, self.DAY)
        r = self.client_with().post(f"/replies/{replies.open_hits(self.conn)[0]['id']}/dismiss")
        self.assertEqual(r.headers["location"], "/today#step-2")
        self.assertEqual(replies.open_hits(self.conn), [])

    def test_they_replied_button_on_status(self):
        pid = tracker.upsert_person(self.conn, "Tess Tracker", self.org_a)
        self.conn.commit()
        c = self.client_with()
        self.assertIn(f'action="/people/{pid}/replied"', c.get("/status").text)
        r = c.post(f"/people/{pid}/replied")
        self.assertEqual(r.headers["location"], "/status")
        self.assertIn("Tess Tracker", self.step(c.get("/today").text, 2))

    def test_start_today_people_error_is_a_line(self):
        from jobsearch.agents import people
        picked, scanned = [], []
        c = self.client_with(pick=lambda conn, day: picked.append(day) or [],
                             scan=lambda wanted: scanned.append(wanted) or set())
        ann = tracker.upsert_person(self.conn, "Ann Example", self.org_a, email="ann@example.org")
        tracker.record_event(self.conn, "sent", person_id=ann, at=date(2027, 1, 1))
        self.conn.commit()
        with mock.patch.object(people, "make_today", side_effect=RuntimeError("boom")):
            r = c.post("/today/start")
        self.assertEqual(r.status_code, 303)
        self.assertIn("People+list+failed%3A+RuntimeError", r.headers["location"])
        self.assertTrue(r.headers["location"].endswith("#step-1"))
        self.assertEqual((picked, len(scanned)), ([self.DAY], 1))      # the other parts still ran

    def test_send_through_app_closes_reply(self):
        from jobsearch.agents import replies
        c = self.client()
        c.post("/today/make")
        pick = self.first_pick(6)                     # Rita, the email recruiter pick
        h = self.shown_hash(c, pick["id"])
        self.assertTrue(h)
        replies.add_manual(self.conn, pick["person_id"], self.DAY)
        c.post(f"/today/{pick['id']}/send", data={"draft_hash": h})
        self.assertEqual(replies.open_hits(self.conn), [])
        self.assertEqual(self.conn.execute("SELECT answered_at FROM reply_hits").fetchone()[0], self.DAY.isoformat())

    def test_check_gmail_again(self):
        ann = tracker.upsert_person(self.conn, "Ann Example", self.org_a, email="ann@example.org")
        tracker.record_event(self.conn, "sent", person_id=ann, at=date(2027, 1, 1))
        self.conn.commit()
        accepted, picked = [], []
        c = self.client_with(scan=lambda wanted: set(wanted), accept=lambda conn, day: accepted.append(day) or [],
                             pick=lambda conn, day: picked.append(day) or [])
        self.assertNotIn('action="/today/check"', c.get("/today").text)    # before Start today: that button covers it
        c.post("/today/start")
        picks = self.conn.execute("SELECT count(*) FROM daily_picks").fetchone()[0]
        self.assertIn('action="/today/check"', self.step(c.get("/today").text, 2))
        self.conn.execute("DELETE FROM reply_hits")
        self.conn.commit()
        r = c.post("/today/check")
        self.assertEqual(r.headers["location"], "/today#step-2")
        self.assertEqual(len(accepted), 2)
        self.assertEqual(picked, [self.DAY])                                # no new job pick
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks").fetchone()[0], picks)
        from jobsearch.agents import replies
        self.assertEqual([h["name"] for h in replies.open_hits(self.conn)], ["Ann Example"])

    def test_check_gmail_again_failure_line(self):
        def boom(*a):
            raise OSError("down")
        ann = tracker.upsert_person(self.conn, "Ann Example", self.org_a, email="ann@example.org")
        tracker.record_event(self.conn, "sent", person_id=ann, at=date(2027, 1, 1))
        self.conn.commit()
        r = self.client_with(scan=boom).post("/today/check")
        self.assertTrue(r.headers["location"].endswith("#step-2"))
        self.assertIn("Gmail+check+failed%3A+OSError", r.headers["location"])

    def test_jobs_done_fold(self):
        item = self.conn.execute("INSERT INTO rundown_items (opportunity_id, list, kind, first_shown) "
                                 "VALUES (?, 'summer', 'target', ?)", (self.opp, self.DAY.isoformat())).lastrowid
        self.conn.commit()
        c = self.client_with()
        s4 = self.step(c.get("/today").text, 4)
        self.assertIn("Jobs (1 today)", s4)
        self.assertIn("4a Decide", s4)
        self.assertIn("The app doesn't apply for you here.", s4)
        c.post(f"/today/job/{item}/skip")
        s4 = self.step(c.get("/today").text, 4)
        self.assertIn("Done today (1)", s4)
        self.assertNotIn(f"/today/job/{item}/approve", s4)


if __name__ == "__main__":
    unittest.main()
