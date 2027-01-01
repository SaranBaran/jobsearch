"""Stage 10 on the page: the Answers page and the "Fill in the form" button (the browser part is faked)."""
import re
import tempfile
from pathlib import Path
from unittest import mock

from jobsearch import llm
from jobsearch.agents import formfill, formwrite, outreach, packet, reviewer
from tests.test_people_score import CFG
from tests.test_web_c import DAY1, WebBase

URL = "https://jobs.ashbyhq.com/org-a/1"


class Forms(WebBase):
    def setUp(self):
        super().setUp()
        self.out2 = tempfile.TemporaryDirectory()
        self.addCleanup(self.out2.cleanup)
        root = Path(self.out2.name)
        self.dirs = (root / "cvs", root / "covers")
        for d in self.dirs:
            d.mkdir()
            (d / "org-a-1.docx").write_bytes(b"docx")
        self.answers = root / "answers.yaml"
        self.verdict = "pass"
        for p in (mock.patch.object(packet, "out_dirs", lambda: self.dirs),
                  mock.patch.object(formfill, "answers_path", lambda: self.answers),
                  mock.patch.object(formfill, "transcript_path", lambda: self.answers.with_name("transcript.pdf")),
                  mock.patch.object(formfill, "learned_path", lambda: self.answers.with_name("learned.yaml")),
                  mock.patch.object(llm, "chat", mock.Mock(side_effect=llm.LLMUnavailable("no model in tests"))),
                  mock.patch.object(reviewer, "current_status", lambda conn, path: self.verdict)):
            p.start()
            self.addCleanup(p.stop)
        self.conn.execute("UPDATE opportunities SET url = ?, posting_text = 'We study meshes.' WHERE id = ?", (URL, self.opp))
        self.item = self.conn.execute(
            "INSERT INTO rundown_items (opportunity_id, list, kind, first_shown, status, packet_name) "
            "VALUES (?, 'summer', 'target', ?, 'ready', 'org-a-1')", (self.opp, DAY1.isoformat())).lastrowid
        self.conn.commit()
        self.opened = []

    def forms_client(self, result=None, error=None, to_pdf=None):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app

        def opener(jobs, answers, more=None):
            self.job = jobs[0]
            url, files, report, self.why = (jobs[0][k] for k in ("url", "files", "report", "why"))
            self.opened.append((url, answers, files))
            if error:
                raise error
            report(result or {"filled": ["Name"], "left": ["Zebra essay"], "why": ["Motivation"]})
        self.app = create_app(self.db_path, draft_kw=self.kw, people_cfg=CFG, today=lambda: DAY1,
                              allowed_hosts=("testserver",), rundown_pick=lambda conn, d: [],
                              reply_scan=lambda wanted: set(), form_opener=opener, to_pdf=to_pdf)
        return TestClient(self.app, follow_redirects=False)

    def click(self, c):
        r = c.post(f"/today/job/{self.item}/fill")
        for t in self.app.state.packet_threads:
            t.join(5)
        return r.headers["location"]

    def test_forms_get_word_pdfs_when_word_can_make_them(self):
        formfill.save_answers({"full_name": "Alex Example"})
        pdf = self.dirs[0] / "org-a-1.pdf"
        pdf.write_bytes(b"%PDF cv")
        c = self.forms_client(to_pdf=lambda p: pdf if p.parent.name == "cvs" else None)
        self.click(c)
        self.assertEqual([p.name for p in self.opened[0][2].values()], ["org-a-1.pdf", "org-a-1.docx"])
        r = c.get(f"/today/job/{self.item}/cv?pdf=1")
        self.assertEqual((r.content, r.headers["content-type"]), (b"%PDF cv", "application/pdf"))
        r = c.get(f"/today/job/{self.item}/letter?pdf=1")                  # no PDF: a sentence, not the .docx by surprise
        self.assertIn("Word", r.text)

    def test_what_she_typed_is_remembered_after_she_submits(self):
        formfill.save_answers({"full_name": "Alex Example"})
        learned = self.answers.with_name("learned.yaml")
        with mock.patch.object(formfill, "learned_path", lambda: learned):
            c = self.forms_client(result={"submitted": True, "typed": {"do you drive": "Yes", "hobby": "Zebras"}})
            self.click(c)
            self.assertEqual(self.conn.execute("SELECT status FROM rundown_items").fetchone()[0], "applied")
            page = c.get("/answers").text
            self.assertIn("do you drive", page)
            self.assertIn("Zebras", page)
            c.post("/answers", data={"full_name": "Alex Example", "question": ["do you drive", "hobby"], "learned": ["No", ""]})
            self.assertEqual(formfill.load_learned(), {"do you drive": "No"})
            self.assertEqual(formfill.load_answers(), {"full_name": "Alex Example"})

    def test_typed_answers_are_kept_without_a_submit(self):
        formfill.save_answers({"full_name": "Alex Example"})
        self.click(self.forms_client(result={"typed": {"do you drive": "Yes"}}))
        self.assertEqual(formfill.load_learned(), {"do you drive": "Yes"})
        self.assertEqual(self.conn.execute("SELECT status FROM rundown_items").fetchone()[0], "ready")      # not applied

    def test_a_box_nothing_fits_is_written_and_kept(self):
        formfill.save_answers({"full_name": "Alex Example"})
        c = self.forms_client()
        profile = mock.patch.object(outreach, "load_profile", return_value=mock.Mock(never_say=[]))     # not the owner's real one
        profile.start()
        self.addCleanup(profile.stop)
        with mock.patch.object(formwrite, "write", return_value=("I built a mesh tool.", True)) as write:
            box = {"label": "Which tools have you built?", "kind": "long", "hint": "", "max": 900}
            self.click(c)
            self.assertEqual(self.job["write"](box), "I built a mesh tool.")
            self.assertEqual(self.job["write"]({**box, "label": "What salary do you expect?"}), "")       # hers
            self.assertEqual((write.call_count, write.call_args.kwargs["room"]), (1, 900))
            write.return_value = ("I would like to test meshes.", False)                               # fits this company only
            self.job["write"]({**box, "label": "Which of our tools interest you most?"})
        self.assertEqual(formfill.load_learned(), {"which tools have you built": "I built a mesh tool.",
                                                   "which of our tools interest you most (for Org A)": "I would like to test meshes."})
        self.assertEqual(self.job["write"]({**box, "label": "Which tools do you know?"}), "")            # no model: hers, no error

    def test_answers_page_offers_menus_for_personal_questions(self):
        c = self.forms_client()
        c.post("/answers", data={"gender": "Woman", "ethnicity": ["Asian", "White"]})
        self.assertEqual(formfill.load_answers(), {"gender": "Woman", "ethnicity": "Asian; White"})
        page = c.get("/answers").text
        self.assertIn('<option selected>Woman</option>', page)
        self.assertIn('value="White" checked', page)
        self.assertNotIn('value="Black" checked', page)

    def test_answers_page_saves_what_is_typed(self):
        c = self.forms_client()
        self.assertIn('name="us_authorized"', c.get("/answers").text)
        c.post("/answers", data={"full_name": "Alex Example", "phone": ""})
        self.assertEqual(formfill.load_answers(), {"full_name": "Alex Example"})
        self.assertIn('value="Alex Example"', c.get("/answers").text)

    def test_fill_opens_the_form_and_lists_what_is_left(self):
        formfill.save_answers({"full_name": "Alex Example"})
        self.conn.execute("UPDATE rundown_items SET why = 'I like meshes.'")
        self.conn.commit()
        c = self.forms_client()
        self.assertIn("Fill in the form", c.get("/today").text)
        self.assertEqual(self.click(c), f"/today#job-{self.item}")
        url, answers, files = self.opened[0]
        self.assertEqual((url, answers), (URL, {"full_name": "Alex Example"}))
        self.assertEqual([files[k].parent.name for k in ("cv", "letter")], ["cvs", "covers"])
        page = c.get("/today").text
        self.assertIn("Zebra essay", page)
        self.assertEqual(self.why, "I like meshes.")
        self.assertIn("your approved facts: Motivation", page)
        self.assertEqual(self.conn.execute("SELECT status FROM rundown_items").fetchone()[0], "ready")   # not "applied"

    def test_not_opened_when_a_rule_says_no(self):
        c = self.forms_client()
        self.assertIn("next=%2Fanswers", self.click(c))                        # no answers yet
        formfill.save_answers({"full_name": "Alex Example"})
        self.verdict = "needs_you"
        self.assertIn("msg=", self.click(c))
        self.verdict = None                                                    # edited since the review
        self.assertIn("msg=", self.click(c))
        self.verdict = "pass"
        for sql in ("UPDATE opportunities SET posting_text = 'x', url = 'https://example.org/1'",
                    f"UPDATE opportunities SET url = '{URL}'"):
            self.conn.execute(sql)
            if sql.endswith(f"'{URL}'"):
                self.conn.execute("UPDATE rundown_items SET status = 'needs_you'")
            self.conn.commit()
            self.assertIn("msg=", self.click(c), sql)
        self.assertEqual(self.opened, [])

    def test_a_posting_against_ai_is_filled_in_and_flagged(self):
        formfill.save_answers({"full_name": "Alex Example"})
        self.conn.execute("UPDATE opportunities SET posting_text = 'Please do not use AI to apply.'")
        self.conn.commit()
        c = self.forms_client()
        self.click(c)
        self.assertEqual(len(self.opened), 1)
        self.assertIn("No-AI job", c.get("/today").text)

    def test_no_button_for_other_sites(self):
        self.conn.execute("UPDATE opportunities SET url = 'https://example.org/1'")
        self.conn.commit()
        self.assertNotIn("Fill in the form", self.forms_client().get("/today").text)

    def org_warning(self, *others):
        """The row waits for her: the letter's name for the company is not in the posting."""
        letter = self.dirs[1] / "org-a-1.docx"
        items = [reviewer.Item("packet_org", 'cover letter names "Org A", which is not in the posting')]
        reviewer.save_report(self.conn, reviewer.Report(
            path=str(letter), kind="cover", verdict="needs_you", blocking=items + list(others),
            file_hash=reviewer.file_hash(letter), packet="org-a-1"))
        self.conn.execute("UPDATE rundown_items SET status = 'needs_you', error = 'names \"Org A\"'")
        self.conn.commit()

    def confirm(self, c, reports):
        with mock.patch.object(reviewer, "review_packet", lambda conn, name: reports):
            r = c.post(f"/today/job/{self.item}/right-company")
        self.assertIn(f"#job-{self.item}", r.headers["location"])
        return tuple(self.conn.execute("SELECT status, error FROM rundown_items").fetchone())

    def test_right_company_makes_the_row_ready(self):
        c = self.forms_client()
        self.assertNotIn("right company", c.get("/today").text)
        self.org_warning()
        self.assertIn("Yes, Org A is the right company", c.get("/today").text)
        ok = reviewer.Report(path="x", kind="cover", verdict="pass_with_ok")
        self.assertEqual(self.confirm(c, [ok, ok]), ("ready", None))
        self.assertIn("Fill in the form", c.get("/today").text)

    def test_right_company_keeps_other_problems(self):
        c = self.forms_client()
        self.org_warning()
        bad = reviewer.Report(path="x", kind="cv", verdict="needs_you", blocking=[reviewer.Item("pages", "2 pages; must be 1")])
        self.assertEqual(self.confirm(c, [bad]), ("needs_you", "2 pages; must be 1"))

    def test_right_company_without_a_warning_changes_nothing(self):
        c = self.forms_client()
        self.conn.execute("UPDATE rundown_items SET status = 'needs_you', error = 'zebra'")
        self.conn.commit()
        self.assertEqual(self.confirm(c, []), ("needs_you", "zebra"))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM review_oks").fetchone()[0], 0)

    def test_warning_when_she_cannot_apply(self):
        c = self.forms_client()
        self.assertNotIn("Check first", c.get("/today").text)
        self.conn.execute("UPDATE opportunities SET posting_text = 'Eligibility: PhD student'")
        self.conn.commit()
        self.assertIn("Check first: Asks for a master", c.get("/today").text)
        self.conn.execute("UPDATE opportunities SET posting_text = NULL")
        self.conn.commit()
        self.assertIn("Check first: The app has not read this posting", c.get("/today").text)

    def test_a_job_outside_summer_says_probably_skip_first(self):
        c = self.forms_client()
        self.conn.execute("UPDATE opportunities SET posting_text = 'Start: January 2027, or as soon as you can'")
        self.conn.commit()
        page = c.get("/today").text
        self.assertIn("Probably skip: Not summer: Start: January 2027", page)
        self.assertNotIn("Check first", page)
        self.assertLess(page.index("Probably skip"), page.index("Open posting"))

    def test_copy_page_for_sites_the_app_cannot_fill(self):
        from jobsearch.agents import coverletter
        formfill.save_answers({"full_name": "Alex Example", "uk_authorized": "No", "gender": "Woman", "all_locations": "Yes"})
        learned = self.answers.with_name("learned.yaml")
        self.conn.execute("UPDATE rundown_items SET why = 'I like <meshes>.'")
        self.conn.execute("UPDATE opportunities SET url = 'https://org.wd5.myworkdayjobs.com/x/1'")
        self.conn.commit()
        with mock.patch.object(formfill, "learned_path", lambda: learned), \
                mock.patch.object(coverletter, "project_story", lambda text, why="": "I built a mesh tool."):
            formfill.learn({"do you drive": "Yes"})
            c = self.forms_client()
            url = f"/today/job/{self.item}/copy"
            self.assertIn(url, c.get("/today").text)
            page = c.get(url).text
            for x in ("Alex Example", "I like &lt;meshes&gt;.", "I built a mesh tool.", "do you drive", "Woman", "myworkdayjobs.com",
                      f"/today/job/{self.item}/cv?pdf=1", "data-copy"):
                self.assertIn(x, page)
            ids = re.findall(r'<td id="([^"]+)"', page)
            self.assertEqual(len(ids), len(set(ids)), ids)                 # each button copies its own text
            self.assertNotIn("Tick every location", page)                  # an instruction to the app, not an answer
            self.assertNotIn("(Yes / No)", page)
            formfill.save_answers({"full_name": "Alex Example", "project": "My own words."})
            page = c.get(url).text
            self.assertIn("My own words.", page)
            self.assertNotIn("I built a mesh tool.", page)
            # A posting that forbids AI: everything is there, with a warning.
            self.conn.execute("UPDATE opportunities SET posting_text = 'Please do not use AI in your application.'")
            self.conn.execute("UPDATE rundown_items SET why_source = 'llm'")
            self.conn.commit()
            formfill.save_answers({"full_name": "Alex Example"})
            page = c.get(url).text
            self.assertIn("Alex Example", page)
            self.assertIn("not to use AI", page)
            self.assertIn("meshes", page)
            self.assertIn("I built a mesh tool.", page)
            self.assertEqual(c.get("/today/job/9999/copy").status_code, 404)

    def test_problem_is_shown_in_the_row(self):
        formfill.save_answers({"full_name": "Alex Example"})
        c = self.forms_client(error=formfill.FormError("Couldn't open Google Chrome."))
        self.click(c)
        self.assertIn("Couldn&#39;t open Google Chrome.", c.get("/today").text)


del WebBase         # imported base class: don't run its tests here
