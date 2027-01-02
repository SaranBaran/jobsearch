"""UI part 1, task 1: shared nav, / -> /today, tracker at /status, renamed applied button, next links."""
import tempfile
import time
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
        for path in ("/today", "/status", "/followups", "/jobs", "/people?show=new"):
            body = c.get(path).text
            for href in ("/today", "/status", "/followups", "/jobs", "/people?show=new"):
                self.assertIn(f'href="{href}"', body, (path, href))

    def test_applied_button_renamed(self):
        body = self.client().get(f"/jobs/{self.opp}").text
        self.assertIn("✓ I applied on their site", body)
        self.assertIn("only if you submitted somewhere else", body)
        self.assertNotIn(">I applied<", body)

    def test_message_carries_next_link(self):
        body = self.client().get("/today?msg=Zebra%20note%2042&next=/scout&nextlabel=Open%20jobs").text
        self.assertIn("Zebra note 42", body)
        self.assertIn('<a href="/scout">Open jobs</a>', body)

    def test_safe_next_refuses_backslash(self):
        from jobsearch.web.app import _safe_next
        self.assertEqual(_safe_next("/\\evil.example"), "")
        self.assertEqual(_safe_next("//evil.example"), "")
        self.assertEqual(_safe_next("/today#step-3"), "/today#step-3")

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
                         reply_scan=lambda wanted: set(), accept_check=lambda conn, today: [])
        return TestClient(app, follow_redirects=False)

    def test_web_approve_twice_starts_once(self):
        c = self.client_with(self.runner())
        for _ in range(2):
            r = c.post(f"/today/job/{self.item}/approve", data={"why": "I like it"})
            self.assertEqual(r.headers["location"], "/today#step-3")
        self.assertEqual(self.started, [self.item])

    def test_a_corrected_company_name_makes_its_open_letters_again(self):
        c = self.client_with(self.runner())
        name = self.conn.execute("SELECT name FROM organizations WHERE id = ?", (self.org_a,)).fetchone()[0]
        change = lambda new: c.post(f"/today/job/{self.item}/letter-company", data={"name": new})
        row = lambda: self.conn.execute("SELECT status, why, why_source FROM rundown_items WHERE id = ?", (self.item,)).fetchone()
        c.post(f"/today/job/{self.item}/approve", data={"why": f"At {name}, I would build. Not {name}x."})
        self.assertIn("Company name in the letter: " + name, c.get("/today").text)
        change(f" {name}   Labs ")
        self.assertEqual(tuple(row()), ("ready", f"At {name} Labs, I would build. Not {name}x.", "typed"))
        self.assertEqual(self.started, [self.item] * 2)
        self.assertIn(f"Company name in the letter: {name} Labs", c.get("/today").text)
        change(f"{name} Labs")                                     # the same again: nothing to do
        self.assertEqual(len(self.started), 2)
        self.conn.execute("UPDATE rundown_items SET why = 'I like it' WHERE id = ?", (self.item,))
        self.conn.commit()
        change("")                                                  # back to the saved name, also when the Why does not name it
        self.assertEqual(len(self.started), 3)
        self.assertEqual(tuple(self.conn.execute("SELECT name, letter_name FROM organizations WHERE id = ?", (self.org_a,)).fetchone()), (name, None))
        self.conn.execute("UPDATE rundown_items SET status = 'making' WHERE id = ?", (self.item,))
        self.conn.commit()
        self.assertIn("being+made+right+now", change("Other").headers["location"])
        self.assertIsNone(self.conn.execute("SELECT letter_name FROM organizations WHERE id = ?", (self.org_a,)).fetchone()[0])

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

    def client_chat(self, chat_fn, **kw):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        from tests.test_people_score import CFG
        app = create_app(self.db_path, draft_kw=self.kw, people_cfg=CFG, today=lambda: date(2027, 1, 4),
                         allowed_hosts=("testserver",), packet_runner=self.runner(), chat_fn=chat_fn,
                         discover=lambda conn, org: None, rundown_pick=lambda conn, day: [],
                         reply_scan=lambda wanted: set(), **{"accept_check": lambda conn, today: [], **kw})
        self.app = app
        return TestClient(app, follow_redirects=False)

    def stored(self):
        return tuple(self.conn.execute("SELECT why, why_source FROM rundown_items WHERE id=?", (self.item,)).fetchone())

    HERS = "I would bring my experience with Lab B to this work."

    def local_llm(self, with_text=True):
        """Auto-fill needs a localhost model setting and a posting text; set both (config may differ here)."""
        p = mock.patch.dict("jobsearch.config.settings", {"llm": {"base_url": "http://localhost:11434/v1"}})
        p.start()
        self.addCleanup(p.stop)
        # Her part comes from the real fact bank: a fixed sentence here.
        p = mock.patch("jobsearch.agents.coverletter.auto_why",
                       side_effect=lambda job, reply, org, turn=0: f"{reply.strip()} {self.HERS}" if reply.strip() else "")
        p.start()
        self.addCleanup(p.stop)
        if with_text:
            self.conn.execute("UPDATE opportunities SET posting_text = 'Research on 3D mesh segmentation.' WHERE id=?",
                              (self.opp,))
            self.conn.commit()

    def test_autofill_stores_llm_text_and_prefills(self):
        self.local_llm()
        c = self.client_chat(lambda messages: " The role studies meshes at Org A. ")
        r = c.post(f"/today/job/{self.item}/autofill")
        self.assertEqual(r.headers["location"], f"/today#job-{self.item}")
        self.assertEqual(self.stored(), (f"The role studies meshes at Org A. {self.HERS}", "llm"))
        page = c.get("/today").text
        self.assertIn(f"The role studies meshes at Org A. {self.HERS}</textarea>", page)
        self.assertIn(f'/today/job/{self.item}/autofill', page)

    def test_autofill_asks_once_more_when_the_answer_is_unusable(self):
        self.local_llm()
        replies = ["", "The role studies meshes."]
        self.client_chat(lambda messages: replies.pop(0)).post(f"/today/job/{self.item}/autofill")
        self.assertEqual(self.stored(), (f"The role studies meshes. {self.HERS}", "llm"))

    def test_autofill_without_llm(self):
        import httpx

        def down(messages):
            raise httpx.ConnectError("refused")
        self.local_llm()
        r = self.client_chat(down).post(f"/today/job/{self.item}/autofill")
        self.assertIn("Auto-fill+needs+the+local+model+%28Ollama%29+running%3B+type+it+instead.", r.headers["location"])
        self.assertEqual(self.stored(), (None, None))

    def test_autofill_fetches_missing_posting_text(self):
        """Item 3b: no posting text yet -> Auto-fill fetches it (packet's helper) and grounds the model in it."""
        from types import SimpleNamespace
        from jobsearch.agents import scout_sources
        self.local_llm(with_text=False)
        self.conn.execute("UPDATE opportunities SET url = 'https://jobs.example.org/1' WHERE id=?", (self.opp,))
        self.conn.commit()
        seen = []
        with mock.patch.object(scout_sources, "fetch_posting",
                               return_value=SimpleNamespace(text="Research on 3D mesh segmentation.")):
            r = self.client_chat(lambda m: seen.append(m[1]["content"]) or "Meshes are studied.").post(
                f"/today/job/{self.item}/autofill")
        self.assertEqual(r.headers["location"], f"/today#job-{self.item}")
        self.assertIn("3D mesh segmentation", seen[0])
        self.assertEqual(self.stored(), (f"Meshes are studied. {self.HERS}", "llm"))
        self.assertIn("3D mesh", self.conn.execute("SELECT posting_text FROM opportunities WHERE id=?",
                                                   (self.opp,)).fetchone()[0])

    def test_autofill_fetch_failure_links_to_posting(self):
        from jobsearch.agents import scout_fetch, scout_sources
        self.local_llm(with_text=False)
        self.conn.execute("UPDATE opportunities SET url = 'https://jobs.example.org/1' WHERE id=?", (self.opp,))
        self.conn.commit()
        called = []
        c = self.client_chat(lambda m: called.append(1) or "x")
        with mock.patch.object(scout_sources, "fetch_posting", side_effect=scout_fetch.FetchError("404")):
            r = c.post(f"/today/job/{self.item}/autofill")
        q = self._nextlink(r)
        self.assertEqual(q["msg"], ["Couldn't get the posting text; type it instead."])
        self.assertEqual(q["next"], [f"/today/job/{self.item}/posting"])
        self.assertEqual((called, self.stored()), ([], (None, None)))
        r = c.get(f"/today/job/{self.item}/posting")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "https://jobs.example.org/1"))

    def test_autofill_empty_reply(self):
        self.local_llm()
        r = self.client_chat(lambda m: "  ").post(f"/today/job/{self.item}/autofill")
        self.assertIn("The+local+model+gave+no+suggestion", r.headers["location"])
        self.assertEqual(self.stored(), (None, None))

    def test_autofill_says_so_when_the_fact_bank_cannot_be_read(self):
        from jobsearch.facts import FactBankError
        self.local_llm()
        with mock.patch("jobsearch.agents.coverletter.auto_why", side_effect=FactBankError("bad fact x")):
            r = self.client_chat(lambda m: "It studies meshes.").post(f"/today/job/{self.item}/autofill")
        self.assertIn("bad+fact+x", r.headers["location"])
        self.assertEqual(self.stored(), (None, None))

    def test_autofill_waits_five_minutes_for_a_slow_laptop(self):
        """Measured 67-100 s on an Intel i5; llm.chat's usual 120 s limit is too close."""
        self.local_llm()
        with mock.patch("jobsearch.llm.chat", return_value="It studies meshes.") as chat:
            self.client_chat(None).post(f"/today/job/{self.item}/autofill")
        self.assertEqual(chat.call_args.kwargs.get("timeout"), 300)

    def start_and_wait(self, c):
        c.post("/today/start")
        for t in self.app.state.packet_threads:
            t.join(10)

    def test_start_today_writes_the_whys_ahead_so_autofill_is_instant(self):
        self.local_llm()
        calls = []
        c = self.client_chat(lambda m: calls.append(1) or "It studies meshes.", prewrite=True)
        self.start_and_wait(c)
        self.assertEqual(self.stored(), (f"It studies meshes. {self.HERS}", "llm"))
        c.post(f"/today/job/{self.item}/autofill")
        self.assertEqual(len(calls), 1)                # the click used the stored text

    def test_autofill_on_a_filled_box_words_it_differently_without_the_model(self):
        """The model always picks the same two things from a posting, so a second click only takes the next wording."""
        self.local_llm()
        calls, turns = [], []

        def auto_why(job, reply, *, org, turn=0):
            turns.append(turn)
            return f"{reply} Wording {turn}."
        c = self.client_chat(lambda m: calls.append(1) or "It studies meshes.")
        with mock.patch("jobsearch.agents.coverletter.auto_why", side_effect=auto_why):
            c.post(f"/today/job/{self.item}/autofill")
            self.assertIn('name="again" value="1"', c.get("/today").text)   # the page shows the text: a click redoes it
            for _ in range(2):
                c.post(f"/today/job/{self.item}/autofill", data={"again": "1"})
            self.assertEqual((len(calls), turns), (1, [0, 1, 2]))
            self.assertEqual(self.stored(), ("It studies meshes. Wording 2.", "llm"))
            self.conn.execute("UPDATE opportunities SET posting_text = 'Another posting.' WHERE id=?", (self.opp,))
            self.conn.commit()
            c.post(f"/today/job/{self.item}/autofill", data={"again": "1"})
        self.assertEqual(len(calls), 2)                 # a changed posting is read again

    def test_server_start_fills_empty_boxes(self):
        self.local_llm()
        self.client_chat(lambda m: "It studies meshes.", prewrite=True)
        for t in self.app.state.packet_threads:
            t.join(10)
        self.assertEqual(self.stored(), (f"It studies meshes. {self.HERS}", "llm"))

    def test_writing_ahead_leaves_her_own_text_alone(self):
        self.local_llm()
        self.conn.execute("UPDATE rundown_items SET why = 'Mine.', why_source = 'typed' WHERE id=?", (self.item,))
        self.conn.commit()
        self.start_and_wait(self.client_chat(lambda m: "It studies meshes.", prewrite=True))
        self.assertEqual(self.stored(), ("Mine.", "typed"))

    def test_writing_ahead_does_not_overwrite_a_job_approved_meanwhile(self):
        self.local_llm()

        def slow(messages):          # she types and approves while the model is writing
            c2 = db.connect(self.db_path)           # the model runs in another thread
            c2.execute("UPDATE rundown_items SET why='Mine.', why_source='typed', status='making' WHERE id=?",
                       (self.item,))
            c2.commit()
            c2.close()
            return "It studies meshes."
        self.start_and_wait(self.client_chat(slow, prewrite=True))
        self.assertEqual(self.stored(), ("Mine.", "typed"))

    def test_autofill_reads_only_the_focused_posting(self):
        self.local_llm()
        self.conn.execute("UPDATE opportunities SET posting_text=? WHERE id=?", ("word " * 2000, self.opp))
        self.conn.commit()
        seen = []
        self.client_chat(lambda m: seen.append(m[1]["content"]) or "It studies meshes.").post(
            f"/today/job/{self.item}/autofill")
        self.assertLess(len(seen[0]), 2000)

    def test_autofill_refuses_remote_model(self):
        called = []
        self.local_llm()
        c = self.client_chat(lambda m: called.append(1) or "x")
        with mock.patch.dict("jobsearch.config.settings", {"llm": {"base_url": "https://api.example.com/v1"}}):
            c.post(f"/today/job/{self.item}/autofill")
        self.assertEqual((called, self.stored()), ([], (None, None)))

    def test_edit_makes_typed(self):
        self.local_llm()
        c = self.client_chat(lambda m: "Org A studies meshes.")
        c.post(f"/today/job/{self.item}/autofill")
        c.post(f"/today/job/{self.item}/approve", data={"why": "I like Org A a lot.", "why_source": "llm"})
        self.assertEqual(self.stored(), ("I like Org A a lot.", "typed"))

    def test_unedited_llm_stays_llm(self):
        self.local_llm()
        c = self.client_chat(lambda m: "Org A studies meshes.")
        c.post(f"/today/job/{self.item}/autofill")
        c.post(f"/today/job/{self.item}/approve", data={"why": f"Org A studies meshes. {self.HERS}", "why_source": "typed"})
        self.assertEqual(self.stored(), (f"Org A studies meshes. {self.HERS}", "llm"))

    def test_web_skip(self):
        self.client_with(self.runner()).post(f"/today/job/{self.item}/skip")
        self.assertEqual(self.conn.execute("SELECT status FROM rundown_items").fetchone()[0], "skipped")

    def _nextlink(self, r):
        from urllib.parse import parse_qs, urlparse
        return parse_qs(urlparse(r.headers["location"]).query)

    def test_web_applied_with_dive(self):
        c = self.client_with(self.runner())
        c.post(f"/today/job/{self.item}/approve", data={"why": "I like it"})
        r = c.post(f"/today/job/{self.item}/applied", data={"dive": "1"})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.conn.execute("SELECT status FROM opportunities WHERE id=?", (self.opp,)).fetchone()[0],
                         "applied")
        self.assertEqual(self.conn.execute("SELECT status FROM rundown_items").fetchone()[0], "applied")
        # Org A has people in the pool, so a dive pick is made and the message links to step 4.
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks WHERE purpose='dive'").fetchone()[0], 1)
        q = self._nextlink(r)
        self.assertEqual((q["next"], q["nextlabel"]), (["/today#step-4"], ["Open Today"]))

    def _empty_org_item(self):
        org = tracker.get_or_create_org(self.conn, "Lumen Optics", in_tracker=0)
        opp = tracker.add_opportunity(self.conn, org, "Camera Software Intern", lists="summer")
        item = self.conn.execute("INSERT INTO rundown_items (opportunity_id, list, first_shown) VALUES (?, 'summer', ?)",
                                 (opp, "2027-01-04")).lastrowid
        self.conn.commit()
        return opp, item

    def test_applied_dive_nobody_found_links_to_the_job_with_backup_links(self):
        opp, item = self._empty_org_item()
        r = self.client_with(self.runner(), search=lambda o, t: []).post(f"/today/job/{item}/applied",
                                                                         data={"dive": "1"})
        q = self._nextlink(r)
        self.assertTrue(q["next"][0].startswith(f"/jobs/{opp}"))
        self.assertIn("google.com", q["next"][0])           # the backup search links travel with it
        self.assertIn("nobody either", q["msg"][0])

    def test_applied_dive_search_error_links_to_the_job(self):
        from jobsearch.agents import people_search as ps
        opp, item = self._empty_org_item()

        def boom(o, t):
            raise ps.NoKey("no key")
        r = self.client_with(self.runner(), search=boom).post(f"/today/job/{item}/applied", data={"dive": "1"})
        q = self._nextlink(r)
        self.assertTrue(q["next"][0].startswith(f"/jobs/{opp}"))
        self.assertTrue(q["nextlabel"][0])

    def test_applied_dive_suggestions_link_to_the_job(self):
        from jobsearch.agents import people_search as ps
        opp, item = self._empty_org_item()
        hit = ps.Hit("team", "Alex Example", "Engineer", "https://www.linkedin.com/in/alex")
        r = self.client_with(self.runner(), search=lambda o, t: [hit]).post(f"/today/job/{item}/applied",
                                                                           data={"dive": "1"})
        self.assertEqual(self._nextlink(r)["next"][0], f"/jobs/{opp}")

    def test_applied_unknown_job_has_next_link(self):
        r = self.client_with(self.runner()).post("/today/job/9999/applied")
        q = self._nextlink(r)
        self.assertEqual((q["next"], q["nextlabel"]), (["/today#step-3"], ["Back to jobs"]))

    def test_approve_needs_a_why(self):
        """Item 3a: an empty Why changes nothing and says so in step 3, linking to the job."""
        c = self.client_with(self.runner())
        self.assertNotIn("(optional)", c.get("/today").text)
        r = c.post(f"/today/job/{self.item}/approve", data={"why": "   "})
        q = self._nextlink(r)
        self.assertEqual(q["msg"], ["Type a sentence on why this job, or click Auto-fill."])
        self.assertEqual(q["next"], [f"/today#job-{self.item}"])
        self.assertEqual(q["at"], ["step-3"])
        self.assertTrue(r.headers["location"].endswith("#step-3"))
        self.assertEqual(self.started, [])
        self.assertEqual(self.conn.execute("SELECT status FROM rundown_items").fetchone()[0], "shown")

    def test_needs_you_row_remakes_with_new_why(self):
        """Item 3c: a needs_you row shows the stored why in a Why box and a Remake button that re-runs it."""
        c = self.client_with(self.runner("needs_you"))
        c.post(f"/today/job/{self.item}/approve", data={"why": "First why."})
        body = c.get("/today").text
        self.assertIn("Needs you: Check the dates.", body)
        self.assertIn("First why.</textarea>", body)
        self.assertIn(">Remake</button>", body)
        c.post(f"/today/job/{self.item}/approve", data={"why": "Better why."})
        self.assertEqual(self.started, [self.item, self.item])
        self.assertEqual(self.stored(), ("Better why.", "typed"))

    def test_ready_rows_have_skip(self):
        """Item 4: ready and needs_you rows can leave the list with Skip."""
        c = self.client_with(self.runner())
        c.post(f"/today/job/{self.item}/approve", data={"why": "w"})
        body = c.get("/today").text
        sub = body[body.index("3b You submit these"):]
        self.assertIn(f'action="/today/job/{self.item}/skip"', sub)
        c.post(f"/today/job/{self.item}/skip")
        self.assertEqual(self.conn.execute("SELECT status FROM rundown_items").fetchone()[0], "skipped")

    def test_making_row_says_reload(self):
        c = self.client_with(lambda item_id: self.started.append(item_id))      # never finishes
        c.post(f"/today/job/{self.item}/approve", data={"why": "w"})
        page = c.get("/today").text
        self.assertIn("Making CV + letter… (about 30 seconds, this page updates by itself)", page)
        self.assertIn("data-wait", page)                         # what the page's script watches

    def test_job_message_renders_inside_its_row(self):
        """Item 2: a message aimed at job-N shows inside that job's row, not at the top of the page."""
        body = self.client_with(self.runner()).get(f"/today?msg=Zebra+42&at=job-{self.item}").text
        row = body[body.index(f'id="job-{self.item}"'):]
        self.assertIn("Zebra 42", row[:row.index("</form>")])
        self.assertEqual(body.count("Zebra 42"), 1)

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

    def test_default_runner_makes_it_again_when_she_changed_the_why_meanwhile(self):
        app, c = self._default_runner_client()
        used = []

        def make(conn, opp_id, *, why, why_source, keep_cv=False):
            used.append((why, keep_cv))
            if len(used) == 1:
                c.post(f"/today/job/{self.item}/approve", data={"why": "her text"})
            return packet.Result("Org-A", None, None, "pass", [])
        with mock.patch.object(packet, "make", side_effect=make):
            c.post(f"/today/job/{self.item}/approve", data={"why": "w"})
            for t in app.state.packet_threads:
                t.join(5)
            c.post(f"/today/job/{self.item}/approve", data={"why": "later"})       # a ready job: its CV stays
            for t in app.state.packet_threads:
                t.join(5)
        self.assertEqual(used, [("w", False), ("her text", False), ("later", True)])
        self.assertEqual(self.conn.execute("SELECT status FROM rundown_items").fetchone()[0], "ready")

    def test_default_runner_makes_one_packet_at_a_time(self):
        app, c = self._default_runner_client()
        other = tracker.add_opportunity(self.conn, None, "Second job", posting_text="Text")
        second = self.conn.execute("INSERT INTO rundown_items (opportunity_id, list, kind, first_shown) "
                                   "VALUES (?, 'summer', 'target', '2027-01-04')", (other,)).lastrowid
        self.conn.commit()
        running, most = [], []

        def make(*a, **kw):
            running.append(1)
            most.append(len(running))
            time.sleep(0.2)
            running.pop()
            return packet.Result("Org-A", None, None, "pass", [])
        with mock.patch.object(packet, "make", side_effect=make):
            for i in (self.item, second):
                c.post(f"/today/job/{i}/approve", data={"why": "w"})
            for t in app.state.packet_threads:
                t.join(5)
        self.assertEqual(most, [1, 1])
        self.assertEqual({r[0] for r in self.conn.execute("SELECT status FROM rundown_items")}, {"ready"})

    def test_server_start_goes_on_with_unfinished_packets(self):
        """`serve` stopped while jobs were being made or waiting: they are made again, however old they are."""
        from jobsearch.web.app import create_app
        self.conn.execute("UPDATE rundown_items SET status = 'making', why = 'w', started_at = '2020-01-01T00:00:00'")
        self.conn.commit()
        started = []
        create_app(self.db_path, packet_runner=started.append, prewrite=True)
        self.assertEqual(started, [self.item])
        self.assertEqual(self.conn.execute("SELECT status FROM rundown_items").fetchone()[0], "making")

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
        at = [body.index(f'id="step-{n}"') for n in range(1, 5)]
        self.assertEqual(at, sorted(at))
        self.assertNotIn("Auto-submit", body)
        self.assertIn("1. Answer replies", self.step(body, 1))
        self.assertIn("Start today", body)

    def test_empty_step_collapses(self):
        body = self.client_with().get("/today").text
        s1 = self.step(body, 1)
        self.assertIn("No replies waiting ✓", s1)
        self.assertNotIn("<form", s1)
        self.assertIn("No new connections ✓", self.step(body, 2))
        self.assertIn("No jobs yet — click Start today", self.step(body, 3))
        self.assertIn("No people for today ✓", self.step(body, 4))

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
        for n in range(1, 5):
            self.assertIn(f'id="step-{n}"', body)
        self.assertIn("Gmail check failed: OSError", self.step(body, 1))
        self.assertNotIn("down", self.step(body, 1))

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
        self.assertEqual(body.count('data-title="Zed Unique"'), 1)          # one card
        self.assertIn("Zed Unique", self.step(body, 2))

    def test_copy_button_present(self):
        pid = self.connected("Cora Copy")
        page = self.client_with().get("/today").text
        s2 = self.step(page, 2)
        self.assertIn(f'data-copy="msg-{pid}"', s2)
        self.assertIn(f'id="msg-{pid}"', s2)
        self.assertIn("navigator.clipboard.writeText", page)
        self.assertIn("✓ I sent it on LinkedIn", s2)

    def test_reply_row_and_buttons(self):
        from jobsearch.agents import replies
        ann = tracker.upsert_person(self.conn, "Ann Example", self.org_a, email="ann@example.org")
        replies.add_manual(self.conn, ann, self.DAY)
        self.conn.execute("UPDATE reply_hits SET source='gmail'")
        self.conn.commit()
        c = self.client_with()
        s1 = self.step(c.get("/today").text, 1)
        self.assertIn("Ann Example", s1)
        self.assertIn("replied by email", s1)
        self.assertIn("https://mail.google.com/mail/u/0/#search/from%3Aann%40example.org", s1)
        hit = replies.open_hits(self.conn)[0]["id"]
        r = c.post(f"/replies/{hit}/answered")
        self.assertEqual(r.headers["location"], "/today#step-1")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE type='replied'").fetchone()[0], 1)
        s1 = self.step(c.get("/today").text, 1)
        self.assertIn("No replies waiting ✓", s1)
        self.assertIn("Done today (1)", s1)

    def test_dismiss_route(self):
        from jobsearch.agents import replies
        ann = tracker.upsert_person(self.conn, "Ann Example", self.org_a, email="ann@example.org")
        replies.add_manual(self.conn, ann, self.DAY)
        r = self.client_with().post(f"/replies/{replies.open_hits(self.conn)[0]['id']}/dismiss")
        self.assertEqual(r.headers["location"], "/today#step-1")
        self.assertEqual(replies.open_hits(self.conn), [])

    def test_they_replied_button_on_status(self):
        pid = tracker.upsert_person(self.conn, "Tess Tracker", self.org_a)
        self.conn.commit()
        c = self.client_with()
        self.assertIn(f'action="/people/{pid}/replied"', c.get(f"/people/{pid}").text)
        r = c.post(f"/people/{pid}/replied")
        self.assertTrue(r.headers["location"].startswith("/status?"))
        self.assertIn("next=%2Ftoday%23step-1", r.headers["location"])        # item 8: onward link to Today
        self.assertIn("nextlabel=Open+Today", r.headers["location"])
        self.assertIn("Tess Tracker", self.step(c.get("/today").text, 1))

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
        self.assertIn('action="/today/check"', self.step(c.get("/today").text, 1))
        self.conn.execute("DELETE FROM reply_hits")
        self.conn.commit()
        r = c.post("/today/check")
        self.assertEqual(r.headers["location"], "/today#step-1")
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
        self.assertTrue(r.headers["location"].endswith("#step-1"))
        self.assertIn("Gmail+check+failed%3A+OSError", r.headers["location"])

    def test_copy_shows_only_message_body(self):
        """Item 1: the Copy textarea holds only the message under the dashes; CHECK FIRST lines show above it."""
        draft = ("=== DRAFT: not sent. Read it, then copy it into your mail client or LinkedIn yourself. ===\n"
                 "CHECK FIRST: confirm the lab name\nNOTE: shared Brown line\nTo: https://www.linkedin.com/in/x\n"
                 + "-" * 60 + "\nHello Cora,\n\nThanks for connecting.\n")
        pid = self.connected("Cora Copy", draft)
        s2 = self.step(self.client_with().get("/today").text, 2)
        area = s2[s2.index(f'id="msg-{pid}">') + len(f'id="msg-{pid}">'):]
        area = area[:area.index("</textarea>")]
        self.assertEqual(area.strip(), "Hello Cora,\n\nThanks for connecting.")
        self.assertNotIn("=== DRAFT", s2)
        self.assertNotIn("NOTE: shared", s2)
        self.assertIn('class="warn">CHECK FIRST: confirm the lab name', s2)
        self.assertLess(s2.index("CHECK FIRST"), s2.index(f'id="msg-{pid}"'))

    def test_go_passes_target_step(self):
        from jobsearch.web.app import _go
        loc = _go("/today", "step-3", "hello").headers["location"]
        self.assertIn("at=step-3", loc)
        self.assertNotIn("at=", _go("/today", "step-3").headers["location"])      # no message: no target

    def test_message_renders_in_target_step(self):
        body = self.client_with().get("/today?msg=Zebra+42&next=/scout&nextlabel=Open+jobs&at=step-3").text
        self.assertEqual(body.count("Zebra 42"), 1)
        s3 = self.step(body, 3)
        self.assertIn('Zebra 42 <a href="/scout">Open jobs</a>', s3)
        self.assertLess(s3.index("Zebra 42"), s3.index("Apply to jobs ("))        # top of the section
        # Other pages keep the top banner.
        self.assertIn("Zebra 42", self.client_with().get("/status?msg=Zebra+42&at=step-3").text)

    def test_unknown_target_falls_back_to_top(self):
        body = self.client_with().get("/today?msg=Zebra+42&at=job-9999").text
        self.assertEqual(body.count("Zebra 42"), 1)
        self.assertLess(body.index("Zebra 42"), body.index('id="step-1"'))

    def _pick(self, name, day, li_request_at=None):
        pid = tracker.upsert_person(self.conn, name, self.org_a)
        self.conn.execute("UPDATE people SET li_request_at = ? WHERE id = ?", (li_request_at, pid))
        slot = self.conn.execute("SELECT count(*) + 1 FROM daily_picks").fetchone()[0]     # one slot each
        self.conn.execute("INSERT INTO daily_picks (date, slot, kind, person_id, org_id, purpose) "
                          "VALUES (?, ?, 'person', ?, ?, 'daily')", (day, slot, pid, self.org_a))
        self.conn.commit()
        return pid

    def test_requested_pick_counts_as_done(self):
        """Item 5: a LinkedIn pick whose request is sent is done on Today (Done fold), not open or counted."""
        self._pick("Rhea Requested", self.DAY.isoformat(), li_request_at=self.DAY.isoformat())
        self._pick("Opal Open", self.DAY.isoformat())
        s4 = self.step(self.client_with().get("/today").text, 4)
        self.assertIn("Reach out (1)", s4)
        done = s4[s4.index("Done today"):]
        self.assertIn("Rhea Requested", done)
        self.assertNotIn("Rhea Requested", s4[:s4.index("Done today")])
        self.assertIn("Opal Open", s4[:s4.index("Done today")])

    def test_requested_earlier_pick_leaves_still_open(self):
        self._pick("Ezra Earlier", "2027-01-02", li_request_at="2027-01-02")
        s4 = self.step(self.client_with().get("/today").text, 4)
        self.assertNotIn("Still open from earlier", s4)
        self.assertIn("Reach out (0)", s4)

    def test_job_list_failure_shows_in_step3_with_start_again(self):
        """Item 6: the job list failure is a line in step 3 and Start today comes back."""
        def boom(conn, day):
            raise ValueError("bad profile")
        c = self.client_with(pick=boom)
        c.post("/today/start")
        body = c.get("/today").text
        self.assertIn("Job list failed: ValueError", self.step(body, 3))
        self.assertIn('action="/today/start"', body)

    def test_people_list_failure_shows_in_step4_with_start_again(self):
        from jobsearch.agents import people
        c = self.client_with()
        with mock.patch.object(people, "make_today", side_effect=RuntimeError("boom")):
            c.post("/today/start")
        self.conn.execute("INSERT INTO rundown_items (opportunity_id, list, kind, first_shown) "
                          "VALUES (?, 'summer', 'target', ?)", (self.opp, self.DAY.isoformat()))
        self.conn.commit()                                      # jobs were made: only the failure brings Start back
        body = c.get("/today").text
        self.assertIn("People list failed: RuntimeError", self.step(body, 4))
        self.assertIn('action="/today/start"', body)

    def test_start_button_hidden_after_clean_start(self):
        self.conn.execute("INSERT INTO rundown_items (opportunity_id, list, kind, first_shown) "
                          "VALUES (?, 'summer', 'target', ?)", (self.opp, self.DAY.isoformat()))
        self.conn.commit()
        self.assertNotIn('action="/today/start"', self.client_with().get("/today").text)

    def test_jobs_done_fold(self):
        item = self.conn.execute("INSERT INTO rundown_items (opportunity_id, list, kind, first_shown) "
                                 "VALUES (?, 'summer', 'target', ?)", (self.opp, self.DAY.isoformat())).lastrowid
        self.conn.commit()
        c = self.client_with()
        s3 = self.step(c.get("/today").text, 3)
        self.assertIn("Apply to jobs (1 today)", s3)
        self.assertIn("3a Decide", s3)
        self.assertIn("You always press Submit.", s3)
        c.post(f"/today/job/{item}/skip")
        s3 = self.step(c.get("/today").text, 3)
        self.assertIn("Done today (1)", s3)
        self.assertNotIn(f"/today/job/{item}/approve", s3)


if __name__ == "__main__":
    unittest.main()
