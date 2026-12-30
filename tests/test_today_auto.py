"""Industry jobs are made ready without waiting for the owner's Why; "Dive deeper" jobs wait. Submit stays manual."""
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from jobsearch import db, tracker
from jobsearch.agents import coverletter, formfill, packet, reviewer, rundown, scout_profile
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
        self.started, self.opened, self.cant = [], [], {}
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

        def opener(jobs, answers):
            self.opened.append(jobs)
            for j in jobs:
                j["report"]({"filled": ["Name"], "left": [], "why": []})
            self.hold and time.sleep(self.hold)
        self.hold = 0
        self.app = create_app(self.db_path, draft_kw=self.kw, people_cfg=CFG, today=lambda: DAY, prewrite=True,
                              allowed_hosts=("testserver",), packet_runner=runner, rundown_pick=lambda conn, d: [],
                              reply_scan=lambda w: set(), accept_check=lambda *a: [], chat_fn=chat, form_opener=opener)
        return TestClient(self.app, follow_redirects=False)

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

    def test_start_today_readies_industry_jobs_only(self):
        easy, _ = self.job()
        dive, _ = self.job(org="Lumen Optics")
        cannot, oid = self.job(title="Vision Intern 2")
        self.cant[oid] = ["Needs a work permit"]
        no_ai, _ = self.job(title="Vision Intern 3", text="Please do not use AI to write your application.")
        c = self.make_client()
        c.post("/today/start")
        self.finish_threads()
        self.assertEqual(self.started, [easy])
        self.assertEqual([self.status(i) for i in (easy, dive, cannot, no_ai)], ["ready", "shown", "shown", "shown"])
        page = c.get("/today").text
        self.assertIn("Dive deeper:", page)
        self.assertIn("I like meshes.", page[page.index("4b "):])          # she can read what the app wrote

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
        self.job(title="Not ready", org="Lumen Optics")     # a "Dive deeper" job: waits for her
        _, oid = self.job(title="Cannot apply", status="ready")
        self.cant[oid] = ["Needs a work permit"]          # its own button still works; the shared one skips it
        c = self.make_client()
        self.assertIn("Open the next 5 forms, filled in", c.get("/today").text)
        self.hold = 0.5                                   # the Chrome window is still open
        c.post("/today/fill-all")
        time.sleep(0.2)
        self.assertEqual([len(self.opened), len(self.opened[0])], [1, 5])
        self.assertEqual(self.opened[0][0]["why"], "")
        self.hold = 0
        c.post("/today/fill-all")                         # only the one that is not open yet
        self.finish_threads()
        self.assertEqual([len(j) for j in self.opened], [5, 1])
        self.assertEqual({self.status(i) for i in ids}, {"ready"})         # opening is not applying


del WebBase

if __name__ == "__main__":
    unittest.main()
