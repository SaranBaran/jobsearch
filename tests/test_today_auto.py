"""Industry jobs are made ready without waiting for the owner's Why; "Dive deeper" jobs wait. Submit stays manual."""
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from jobsearch import db, tracker
from jobsearch.agents import coverletter, extension, formfill, packet, reviewer, rundown, scout_fetch, scout_profile
from tests.test_people_score import CFG
from tests.test_web_c import WebBase

DAY = date(2027, 1, 4)
PROFILE = {"dive_orgs": ["Lumen Optics"]}
URL = "https://jobs.ashbyhq.com/org-a/1"


class Auto(WebBase):
    def setUp(self):
        super().setUp()
        self.out = tempfile.TemporaryDirectory()
        self.addCleanup(self.out.cleanup)
        self.dirs = (Path(self.out.name) / "cvs", Path(self.out.name) / "covers")
        for d in self.dirs:
            d.mkdir()
        self.started, self.opened, self.cant, self.notes, self.tabs = [], [], {}, [], []
        for p in (mock.patch.object(packet, "out_dirs", lambda: self.dirs),
                  mock.patch.object(scout_profile, "load_profile", lambda *a: PROFILE),
                  mock.patch.object(rundown, "warnings_for", lambda c, it, *a: self.cant.get(it.opportunity_id, [])),
                  mock.patch.object(coverletter, "auto_why", lambda *a, **k: "I like meshes."),
                  mock.patch.object(formfill, "load_answers", lambda *a: {"full_name": "Alex Example"}),
                  mock.patch.object(reviewer, "current_status", lambda c, path: "pass")):
            p.start()
            self.addCleanup(p.stop)

    def job(self, title="Vision Intern", org="Org A", text="We make cameras.", track="cv_robotics_research", status="shown"):
        oid = tracker.add_opportunity(self.conn, tracker.get_or_create_org(self.conn, org), title, lists="summer",
                                      posting_text=text, track=track, url=URL)
        i = self.conn.execute("INSERT INTO rundown_items (opportunity_id, list, kind, first_shown, status, packet_name) "
                              "VALUES (?, 'summer', 'target', ?, ?, ?)",
                              (oid, DAY.isoformat(), status, "p" if status == "ready" else None)).lastrowid
        self.conn.commit()
        return i, oid

    def make_client(self, chat=lambda m: "{}"):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app

        def runner(item_id):
            self.started.append(item_id)
            c = db.connect(self.db_path)
            rundown.finish(c, item_id, packet.Result("p", None, None, "pass", []))
            c.close()

        def opener(jobs, answers, more=None):
            self.opened.append(jobs)
            self.more = more
            for j in jobs:
                j["report"]({"filled": ["Name"], "left": [], "why": []})
            self.reported = True
            self.hold and time.sleep(self.hold)
        self.hold, self.reported = 0, False
        self.app = create_app(self.db_path, draft_kw=self.kw, people_cfg=CFG, today=lambda: DAY, prewrite=True,
                              allowed_hosts=("testserver",), packet_runner=runner, rundown_pick=lambda conn, d: [],
                              reply_scan=lambda w: set(), accept_check=lambda *a: [], chat_fn=chat, form_opener=opener,
                              notify=self.notes.append, postings_dir=self.out.name, open_tab=lambda url: self.tabs.append(url))
        return TestClient(self.app, follow_redirects=False)

    def wait_open(self):
        """Until the form window has opened and said what it filled in (a busy computer needs longer)."""
        for _ in range(200):
            if self.reported:
                return
            time.sleep(0.05)

    def finish_threads(self):
        for t in self.app.state.packet_threads:
            t.join(10)

    def status(self, item):
        return self.conn.execute("SELECT status FROM rundown_items WHERE id = ?", (item,)).fetchone()[0]

    def test_why_a_job_deserves_a_dive(self):
        for kw, word in (({"track": "ai_for_good"}, "AI for good"), ({"track": "investigative"}, "nvestigative"),
                         ({"title": "Research Intern, Vision"}, "esearch"), ({"org": "Lumen Optics Inc."}, "your list"),
                         ({}, None), ({"title": "Data Scientist Intern"}, None), ({"org": "Lumen Opticsware"}, None)):
            _, oid = self.job(**{"title": f"Vision Intern {word}", "org": "Org B", **kw} if "title" not in kw
                              else {"org": "Org B", **kw})
            got = rundown.dive_reason(self.conn, oid, PROFILE)
            self.assertEqual(got is None, word is None, kw)
            self.assertIn(word or "", got or "", kw)
        ann = tracker.upsert_person(self.conn, "Ann Example", tracker.get_or_create_org(self.conn, "Org C"))
        _, oid = self.job(org="Org C")
        self.assertIsNone(rundown.dive_reason(self.conn, oid, PROFILE))
        tracker.record_event(self.conn, "sent", person_id=ann, at=DAY)
        self.assertIn("Org C", rundown.dive_reason(self.conn, oid, PROFILE))

    def test_apply_on_the_job_page_opens_the_filled_in_form_and_submitting_marks_it_applied(self):
        oid = tracker.add_opportunity(self.conn, tracker.get_or_create_org(self.conn, "Org A"), "Vision Intern", lists="summer",
                                      posting_text="We make cameras.", url=URL)
        self.conn.commit()
        c = self.make_client()
        c.post(f"/jobs/{oid}/apply")
        self.finish_threads()
        self.finish_threads()                                   # the form window starts from the first thread
        self.assertEqual(len(self.opened), 1)
        self.assertEqual(self.opened[0][0]["url"], URL)
        self.assertEqual(self.conn.execute("SELECT status FROM opportunities WHERE id = ?", (oid,)).fetchone()[0], "new")      # not yet
        self.opened[0][0]["report"]({"submitted": True})
        self.assertIn("Applied on 2027-01-04", self.ext(c, "job", URL)["text"])
        c.post(f"/jobs/{oid}/apply")                            # a second click does nothing
        self.finish_threads()
        self.assertEqual(len(self.opened), 1)

    def ext(self, c, path, url, **body):
        return c.post(f"/ext/{path}", json={"url": url, **body}, headers={"origin": extension.ORIGIN}).json()

    def test_apply_on_a_site_with_a_login_makes_the_letter_and_says_what_is_next(self):
        url = "https://www.ycombinator.com/companies/org-z/jobs/47AbCdE-robot-intern"
        new = scout_fetch.Posting(org="Org Z", title="Robot Intern", location="Berlin", text="Build robots.", url=url, source="page")
        c = self.make_client()
        with mock.patch.object(scout_fetch, "fetch_posting", return_value=new):
            self.assertEqual(self.ext(c, "apply", url)["state"], "working")
            self.finish_threads()
        r = self.ext(c, "job", url)
        self.assertEqual((r["state"], r.get("form"), r.get("button"), self.opened, self.tabs), ("ready", None, None, [], []))
        self.assertIn("sign in", r["text"])

    def test_an_amazon_job_is_found_from_its_new_address(self):
        _, oid = self.job(status="skipped")
        self.conn.execute("UPDATE opportunities SET url = 'https://www.amazon.jobs/jobs/10000001/apply' WHERE id = ?", (oid,))
        self.conn.commit()
        c = self.make_client()
        self.assertEqual(self.ext(c, "job", "https://atoz.amazon/en-us/jobs/job/10000001")["state"], "skipped")
        self.assertEqual(self.ext(c, "job", "https://atoz.amazon/en-us/jobs/job/1000000")["state"], "new")

    def test_not_interested_on_a_posting(self):
        item, oid = self.job()
        url = "https://jobs.smartrecruiters.com/OrgA/7440001"
        self.conn.execute("UPDATE opportunities SET url = ? WHERE id = ?", (url, oid))
        self.conn.commit()
        c = self.make_client()
        page = url.replace("OrgA", "orga") + "-vision-intern?x=1"
        copy = tracker.add_opportunity(self.conn, tracker.get_or_create_org(self.conn, "Org A"), "Vision Intern 2", lists="summer", url=url + "-vision?oga=true")
        self.conn.commit()
        for _ in range(200):                                    # the app writes its CV and letter when it starts
            if self.status(item) == "ready" and self.ext(c, "job", page)["state"] == "ready":
                break
            time.sleep(0.05)
        self.assertTrue(self.ext(c, "job", page)["no"])
        r = self.ext(c, "skip", page)
        self.assertEqual((r["state"], self.status(item)), ("skipped", "skipped"))
        self.assertEqual(self.conn.execute("SELECT status FROM rundown_items WHERE opportunity_id = ?", (copy,)).fetchone()[0], "skipped")      # its copy too
        self.assertEqual(self.ext(c, "job", page.replace("7440001", "744000"))["state"], "new")      # another number
        new = scout_fetch.Posting(org="Org Z", title="Robot Intern", location="Berlin", text="Build robots.", url=URL + "9", source="page")
        with mock.patch.object(scout_fetch, "fetch_posting", return_value=new):
            self.assertEqual(self.ext(c, "skip", "https://org-z.jobs.personio.de/job/77")["state"], "skipped")      # saved, so it stays away
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events").fetchone()[0], 0)
        self.assertEqual(self.ext(c, "apply", page)["state"], "working")                            # she changed her mind
        self.finish_threads()
        r = self.ext(c, "job", page)
        self.assertEqual((r["state"], r["form"], self.status(item)), ("ready", True, "ready"))

    def test_apply_button_saves_a_new_posting_first(self):
        url = "https://jobs.ashbyhq.com/org-z/11111111-2222-3333-4444-555555555555"
        new = scout_fetch.Posting(org="Org Z", title="Robot Intern", location="Berlin", text="Build robots.", url=url, ats="ashby",
                                  external_id=url[-36:], source="ats")
        with mock.patch.object(scout_fetch, "fetch_posting", return_value=new) as fetch:
            c = self.make_client()
            self.assertEqual(self.ext(c, "job", url)["button"], "Apply")
            self.assertEqual(fetch.call_count, 0)               # nothing is read or saved before her click
            self.assertEqual(self.conn.execute("SELECT count(*) FROM opportunities WHERE title = 'Robot Intern'").fetchone()[0], 0)
            self.assertEqual(self.ext(c, "apply", url + "/application?utm_source=x")["state"], "working")
            self.finish_threads()
            self.finish_threads()
            self.ext(c, "apply", url)
            self.finish_threads()
            self.finish_threads()
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM opportunities WHERE title = 'Robot Intern'").fetchone()[0], 1)
        self.assertEqual(len(self.opened), 2)                   # she closed the form without submitting: it opens again

    def test_apply_says_why_it_stopped(self):
        c = self.make_client()
        self.assertIn("doesn't know", self.ext(c, "apply", "https://example.org/jobs/1")["text"])
        with mock.patch.object(scout_fetch, "fetch_posting", side_effect=scout_fetch.FetchError("gone")):
            self.assertIn("may be closed", self.ext(c, "apply", "https://jobs.ashbyhq.com/org-z/11111111-2222-3333-4444-555555555555")["text"])
        self.assertEqual(c.post("/ext/apply", json={"url": URL}).status_code, 403)           # only the extension may ask
        self.assertEqual(self.opened, [])

    def test_a_submit_in_her_own_chrome_marks_it_applied(self):
        i, oid = self.job(status="ready")
        lever = "https://jobs.lever.co/org-a/11111111-2222-3333-4444-555555555555"
        self.conn.execute("UPDATE opportunities SET url = ? WHERE id = ?", (lever, oid))
        self.conn.commit()
        c = self.make_client()
        self.assertEqual(self.ext(c, "submitted", lever + "/thanks", text="Please fill in the form"), {"applied": False})
        self.assertEqual(self.ext(c, "submitted", lever + "/thanks", text="Thank you for applying!"), {"applied": True})
        self.assertEqual(self.status(i), "applied")

    def test_start_today_readies_every_job_without_a_click(self):
        easy, _ = self.job()
        dive, _ = self.job(org="Lumen Optics")
        cannot, oid = self.job(title="Vision Intern 2")
        self.cant[oid] = ["Needs a work permit"]
        spring, oid = self.job(title="Vision Intern 4")
        self.cant[oid] = ["Not summer: starts in March"]
        no_ai, _ = self.job(title="Vision Intern 3", text="Please do not use AI to write your application.")
        c = self.make_client()
        c.post("/today/start")
        self.finish_threads()
        self.assertEqual(self.started, [easy, dive, cannot, no_ai])
        self.assertEqual([self.status(i) for i in (easy, dive, cannot, no_ai, spring)], ["ready"] * 4 + ["shown"])
        why = lambda i: self.conn.execute("SELECT why FROM rundown_items WHERE id = ?", (i,)).fetchone()[0]
        self.assertEqual((why(spring), why(no_ai)), ("I like meshes.",) * 2)
        page = c.get("/today").text
        self.assertEqual(page.count("asks applicants not to use AI"), 1)
        self.assertIn("Please do not use AI to write your application", page)
        self.assertIn("Dive deeper:", page)
        self.assertIn("I like meshes.", page[page.index("3b "):])          # she can read what the app wrote

    def test_one_slow_answer_does_not_leave_the_other_boxes_empty(self):
        ids = [self.job(title=f"Vision Intern {n}")[0] for n in range(3)]
        calls = []

        def slow_once(m):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("timed out")
            return "{}"
        self.make_client(slow_once)
        self.finish_threads()
        whys = [self.conn.execute("SELECT why FROM rundown_items WHERE id = ?", (i,)).fetchone()[0] for i in ids]
        self.assertEqual([bool(w) for w in whys], [False, True, True])

    def test_opening_today_writes_the_boxes_still_empty(self):
        item, oid = self.job()
        self.cant[oid] = ["Not summer: starts in March"]
        on = []

        def later(m):
            if not on:
                raise OSError("no model yet")
            return "{}"
        c = self.make_client(later)
        self.finish_threads()
        on.append(1)
        with mock.patch("jobsearch.web.app.time.monotonic", return_value=time.monotonic() + 600):   # some minutes later
            self.assertIn(f'data-why="job-{item}"', c.get("/today").text)
        self.finish_threads()
        page = c.get("/today").text
        self.assertNotIn(f'data-why="job-{item}"', page)
        self.assertIn("I like meshes.</textarea>", page)

    def test_a_ban_on_ai_read_only_now_is_flagged(self):
        item, oid = self.job()
        self.conn.execute("UPDATE opportunities SET posting_text = NULL WHERE id = ?", (oid,))
        self.conn.commit()
        def read(conn, opp, fetcher):                 # like the real one: saved on the job
            conn.execute("UPDATE opportunities SET posting_text = 'Please do not use AI to write your application.' WHERE id = ?", (opp["id"],))
            conn.commit()
            return "Please do not use AI to write your application."
        with mock.patch.object(packet, "_fetch_text", read):
            c = self.make_client()
            self.finish_threads()
            c.post(f"/today/job/{item}/autofill")
        self.assertTrue(self.conn.execute("SELECT why FROM rundown_items WHERE id = ?", (item,)).fetchone()[0])
        self.assertIn("asks applicants not to use AI", c.get("/today").text)

    def test_only_one_background_run_at_a_time(self):
        import threading
        first, _ = self.job()
        go, together, most = threading.Event(), [], []

        def slow(m):
            together.append(1)
            most.append(len(together))
            go.wait(5)
            together.pop()
            return "{}"
        c = self.make_client(slow)                       # one run is on
        second, _ = self.job(title="Vision Intern 2")
        c.post("/today/start")                           # new jobs came while it was busy
        self.assertEqual(len(self.app.state.packet_threads), 1)
        self.assertIn(f'data-why="job-{second}"', c.get("/today").text)
        go.set()
        self.finish_threads()
        self.assertEqual((self.started, max(most)), ([first, second], 1))

    def test_changing_the_why_closes_the_book_on_a_form_already_filled_in(self):
        item, _ = self.job(status="ready")
        for d in self.dirs:
            (d / "p.docx").write_bytes(b"docx")
        c = self.make_client()
        self.hold = 2
        c.post("/today/fill-all")
        self.wait_open()
        self.assertIn("Filled in 1 answers", c.get("/today").text)
        c.post(f"/today/job/{item}/approve", data={"why": "My text."})
        page = c.get("/today").text
        self.assertNotIn("Filled in 1 answers", page)
        self.assertIn("has the old letter", page)
        self.finish_threads()
        self.assertIn("has the old letter", c.get("/today").text)

    def test_her_text_sent_while_the_letter_is_being_made_is_used(self):
        c = self.make_client()
        item, _ = self.job(status="making")
        n = len(self.started)
        r = c.post(f"/today/job/{item}/approve", data={"why": "My text."})
        self.assertIn("goes+into+the+letter", r.headers["location"])
        self.assertEqual(len(self.started), n)
        self.assertEqual(self.conn.execute("SELECT why FROM rundown_items WHERE id = ?", (item,)).fetchone()[0], "My text.")

    def test_a_box_that_cannot_be_written_says_why(self):
        item, oid = self.job(org="Lumen Optics")
        self.conn.execute("UPDATE opportunities SET posting_text = NULL, url = NULL WHERE id = ?", (oid,))
        self.conn.commit()
        c = self.make_client()
        self.finish_threads()
        n = len(self.app.state.packet_threads)
        self.assertIn("get the posting text", c.get("/today").text)
        self.assertEqual(len(self.app.state.packet_threads), n)           # not tried again on every page view

    def test_the_why_of_a_ready_job_can_be_changed(self):
        item, _ = self.job(status="ready")
        self.conn.execute("UPDATE rundown_items SET why = 'App text.', why_source = 'llm' WHERE id = ?", (item,))
        self.conn.commit()
        c = self.make_client()
        self.assertIn("App text.</textarea>", c.get("/today").text)
        c.post(f"/today/job/{item}/approve", data={"why": "App text."})   # unchanged: nothing to make
        self.assertEqual(self.started, [])
        c.post(f"/today/job/{item}/approve", data={"why": "My text."})
        self.assertEqual(self.started, [item])
        r = self.conn.execute("SELECT why, why_source FROM rundown_items WHERE id = ?", (item,)).fetchone()
        self.assertEqual(tuple(r), ("My text.", "typed"))

    def test_no_model_leaves_the_job_to_her(self):
        easy, _ = self.job()

        def down(m):
            raise OSError("no model")
        c = self.make_client(chat=down)
        c.post("/today/start")
        self.finish_threads()
        self.assertEqual((self.started, self.status(easy)), ([], "shown"))
        self.assertIn(f'action="/today/job/{easy}/approve"', c.get("/today").text)

    def test_open_forms_together_five_at_a_time(self):
        ids = [self.job(title=f"Vision Intern {n}", status="ready")[0] for n in range(6)]
        _, oid = self.job(title="Not ready")
        self.cant[oid] = ["Not summer: starts in March"]                                         # waits for her
        _, oid = self.job(title="Cannot apply", status="ready")
        self.cant[oid] = ["Needs a work permit"]          # its own button still works; the shared one skips it
        c = self.make_client()
        self.assertIn("Apply to the next 5 of 6", c.get("/today").text)
        self.hold = 3                                   # the Chrome window is still open
        c.post("/today/fill-all")
        self.wait_open()
        self.assertEqual([len(self.opened), len(self.opened[0])], [1, 5])
        self.assertEqual(self.opened[0][0]["why"], "")
        self.hold = 0
        c.post("/today/fill-all")                         # only the one that is not open yet
        self.finish_threads()
        self.assertEqual([len(j) for j in self.opened], [5, 1])
        self.assertEqual({self.status(i) for i in ids}, {"ready"})         # opening is not applying

    def test_apply_to_all_opens_both_kinds_and_tells_how_each_job_is_doing(self):
        for d in self.dirs:
            (d / "p.docx").write_bytes(b"docx")
        here, _ = self.job(title="Vision Intern", status="ready")
        there, oid = self.job(title="Robot Intern", status="ready")
        url = "https://org-a.wd5.myworkdayjobs.com/x/job/Berlin/Robot-Intern_R123"
        self.conn.execute("UPDATE opportunities SET url = ? WHERE id = ?", (url, oid))
        _, oid = self.job(title="Permit Intern", status="ready")
        self.cant[oid] = ["Needs a work permit"]
        odd, oid = self.job(title="Odd Site Intern", status="ready")
        self.conn.execute("UPDATE opportunities SET url = 'https://example.org/job/1' WHERE id = ?", (oid,))
        self.conn.commit()
        c = self.make_client()
        panel = lambda: c.get("/today/apply-all").text
        for page in (c.get("/today").text, panel()):
            for text in ("4 jobs to send", "Apply to all 2", "Check first: Needs a work permit", "can&#39;t fill in this site", "extension hasn't connected yet"):
                self.assertIn(text, page)
        self.hold = 3
        c.post("/today/fill-all")
        self.wait_open()
        self.assertEqual(([j["url"] for j in self.opened[0]], self.tabs), ([URL], [url]))
        for text in ("Filled in. Check it and press Submit.", "Open in your Chrome: press Apply there", "data-live"):
            self.assertIn(text, panel())
        self.assertNotIn("/today/fill-all", panel())                       # nothing left to open
        self.ext(c, "answers", url + "/apply", text="", fields=[])
        self.assertIn("The extension is filling it in", panel())
        self.assertNotIn("hasn't connected", panel())
        self.opened[0][0]["report"]({"submitted": True})
        self.assertIn("1 of 4 applied", panel())
        self.finish_threads()
        c.post("/today/fill-all")
        self.assertEqual((len(self.opened), len(self.tabs)), (1, 1))       # a second click opens nothing twice
        self.assertEqual([self.status(i) for i in (here, there, odd)], ["applied", "ready", "ready"])

    def test_a_submitted_form_is_marked_applied_and_the_next_one_opens(self):
        ids = [self.job(title=f"Vision Intern {n}", status="ready")[0] for n in range(6)]
        c = self.make_client()
        c.post("/today/fill-all")
        self.finish_threads()
        self.opened[0][0]["report"]({"submitted": True})  # the site said "application received"
        self.assertEqual([self.status(i) for i in ids], ["applied"] + ["ready"] * 5)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE type = 'applied'").fetchone()[0], 1)
        self.opened[0][0]["report"]({"submitted": True})  # seen twice: still one application
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE type = 'applied'").fetchone()[0], 1)
        self.conn.execute("UPDATE rundown_items SET status = 'skipped' WHERE id = ?", (ids[1],))
        self.conn.commit()
        self.assertIsNotNone(self.more())
        self.assertEqual(c.get("/today").status_code, 200)

    def test_morning_run(self):
        easy, _ = self.job()
        _, spring = self.job(title="Vision Intern 2")
        self.cant[spring] = ["Not summer: starts in March"]
        self.conn.execute("UPDATE rundown_items SET first_shown = '2027-01-03'")
        self.conn.commit()
        self.make_client()
        self.app.state.morning()
        self.finish_threads()
        self.assertEqual((self.started, [len(j) for j in self.opened]), ([easy], [1]))
        self.assertEqual(self.status(easy), "ready")                       # filled in, never submitted by the app
        self.assertEqual(len(self.notes), 1)
        self.assertIn("1 form", self.notes[0])
        self.assertIn("1 job", self.notes[0])                              # the one that waits for her Why

    def test_morning_run_after_she_started_the_day_herself(self):
        self.job()                                                         # first shown today
        self.make_client()
        self.app.state.morning()
        self.finish_threads()
        self.assertEqual((self.opened, self.notes), ([], []))

    def test_when_the_morning_run_is_due(self):
        from datetime import datetime
        from jobsearch.web.app import morning_due
        at = lambda h, m=0: datetime(2027, 1, 4, h, m)
        self.assertEqual([morning_due(at(*t), "09:00", None) for t in ((8, 59), (9,), (15, 1), (23, 30))],
                         [False, True, True, True])                        # the Mac was asleep at 9: whenever it wakes
        self.assertFalse(morning_due(at(9, 5), "09:00", DAY))              # once a day


del WebBase

if __name__ == "__main__":
    unittest.main()
