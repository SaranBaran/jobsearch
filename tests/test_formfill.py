"""Form filler: made-up answers on small copies of the two form types, in headless Chrome. No network."""
import tempfile
import unittest
from pathlib import Path

from jobsearch.agents import formfill as ff

ANSWERS = {"first_name": "Alex", "last_name": "Example", "full_name": "Alex Example", "email": "alex@example.org",
           "phone": "+1 555 0100", "github": "https://github.com/example", "start_date": "06/01/2027",
           "us_authorized": "Yes", "us_sponsorship": "Yes", "uk_authorized": "No", "location": "Springfield"}

COMBO = """<div class="field-wrapper"><label for="{id}">{label}</label>
<input id="{id}" type="text" role="combobox" onfocus="show('{id}')"><div id="{id}-list"></div></div>"""
GREENHOUSE = """<form id="application-form" onsubmit="window.sent = true; return false">
<div class="field-wrapper"><label for="first_name">First Name*</label><input id="first_name" type="text"></div>
<div class="field-wrapper"><label for="email">Email*</label><input id="email" type="text"></div>
<div class="phone-input"><label for="country">Country*</label><input id="country" role="combobox">
  <label for="phone">Phone*</label><input id="phone" type="tel"></div>
<div class="field-wrapper"><div class="label">Resume/CV*</div><label class="visually-hidden" for="resume">Attach</label><input id="resume" type="file"></div>
<div class="field-wrapper"><div class="label">Cover Letter*</div><label class="visually-hidden" for="cover_letter">Attach</label><input id="cover_letter" type="file"></div>
<div class="field-wrapper"><div class="label">Please upload a writing sample*</div><label class="visually-hidden" for="question_1">Attach</label><input id="question_1" type="file"></div>
""" + COMBO.format(id="question_2", label="Do you possess valid work authorization in the United Kingdom?*") \
    + COMBO.format(id="question_3", label="Can you come to the office?*") + """
<div class="field-wrapper"><label for="question_4">Give three references*</label><textarea id="question_4"></textarea></div>
<button type="submit">Submit application</button></form>
<script>function show(id) { const l = document.getElementById(id + "-list"); l.innerHTML = "";
  for (const t of ["Yes", "No"]) { const o = document.createElement("div"); o.setAttribute("role", "option"); o.innerText = t;
    o.onclick = () => { document.getElementById(id).dataset.chosen = t; l.innerHTML = ""; }; l.append(o); } }</script>"""

ENTRY = '<div class="x ashby-application-form-field-entry"><label>{label}</label>{control}</div>'
YESNO = """<div role="group"><button type="button" aria-pressed="false" data-option="yes" onclick="this.setAttribute('aria-pressed', 'true')">Yes</button>
<button type="button" aria-pressed="false" data-option="no" onclick="this.setAttribute('aria-pressed', 'true')">No</button><input type="checkbox" tabindex="-1"></div>"""
ASHBY = '<form onsubmit="window.sent = true; return false">' + "".join(ENTRY.format(label=a, control=b) for a, b in [
    ("Name", '<input id="name">'),
    ("Do you now or will you require visa sponsorship for employment authorization in the United States?", YESNO),
    ("Are you able to work in the office four days per week?", YESNO),
    ("Resume", '<input type="file" id="cv">'), ("Cover Letter", '<input type="file" id="letter">'),
    ("Available Date", '<div class="react-datepicker-wrapper"><input id="date"></div>'),
    ("Technical Achievement", '<textarea id="essay"></textarea>'),
    ("What gender do you identify as?", '<input type="radio" name="g" id="g1"><label for="g1">Woman</label>'),
]) + '''<fieldset class="x ashby-application-form-input-checkbox-group"><label>Which locations?</label>
<input type="checkbox" id="l1"><label for="l1">New York</label></fieldset>''' + '<button type="submit">Submit</button></form>'


class Answers(unittest.TestCase):
    def ans(self, label, **more):
        return ff.answer_for(label, {**ANSWERS, **more})

    def test_known_questions(self):
        self.assertEqual(self.ans("First Name*"), "Alex")
        self.assertEqual(self.ans("Name"), "Alex Example")
        self.assertEqual(self.ans("GitHub Profile"), "https://github.com/example")
        self.assertEqual(self.ans("Are you legally authorized to work in the United States?"), "Yes")
        self.assertEqual(self.ans("Do you possess valid work authorization in the United Kingdom?*"), "No")

    def test_unclear_questions_are_left(self):
        for q in ("Are you authorized to work in the country where this job is located?",
                  "Will you require sponsorship?",
                  "Are you authorized to work in the United States without sponsorship?",
                  "Are you authorized to work in the United States or the United Kingdom?",
                  "Are you authorized to work in the United States and do not need sponsorship?",
                  "Will you require sponsorship in the United States or the UK?",
                  "Name of your current supervisor", "Preferred first name", "Emergency contact phone",
                  "How did you hear about us (LinkedIn, friend)?", "Why do you want to work here?"):
            self.assertIsNone(self.ans(q, linkedin="https://www.linkedin.com/in/example"), q)

    def test_no_answer_typed_yet(self):
        self.assertIsNone(ff.answer_for("Email", {}))

    def test_availability_and_uk_entitlement(self):
        a = {"start_date": "05/15/2027", "availability": "May 15, 2027", "uk_authorized": "No", "us_authorized": "Yes"}
        for label, want in (("What is your availability to start / notice period?", "May 15, 2027"),
                            ("Notice period", "May 15, 2027"), ("Earliest start date", "05/15/2027"),
                            ("Are you legally entitled to work in the United Kingdom?", "No"),
                            ("Are you entitled to work in the UK?", "No"),
                            ("Are you legally entitled to work in Germany?", None),
                            ("Are you entitled to work in the UK without sponsorship?", None)):
            self.assertEqual(ff.answer_for(label, a), want, label)

    def test_why_questions(self):
        for yes in ("Motivation", "Motivation*", "Why do you want to work at Org A?", "Why are you interested in this role?",
                    "Why Org A?", "What motivates you to apply?", "Why this internship?"):
            self.assertTrue(ff.asks_why(yes), yes)
        for no in ("Technical Achievement", "Why did you leave your last job?", "Why do you want to work here, and describe a project",
                   "Why are you interested in this role? What is your biggest achievement?", "Why is the sky blue?", ""):
            self.assertFalse(ff.asks_why(no), no)

    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "answers.yaml"
            self.assertEqual(ff.load_answers(p), {})
            ff.save_answers({"us_authorized": "Yes", "phone": " +1 555 0100 ", "email": "", "hacked": "x"}, p)
            self.assertEqual(ff.load_answers(p), {"us_authorized": "Yes", "phone": "+1 555 0100"})

    def test_sites(self):
        self.assertEqual(ff.site("https://job-boards.greenhouse.io/org/jobs/1"), "greenhouse")
        self.assertEqual(ff.site("https://jobs.ashbyhq.com/org/1"), "ashby")
        for bad in ("http://jobs.ashbyhq.com/org/1", "https://jobs.ashbyhq.com.evil.example/1", "", None,
                    "https://org.wd5.myworkdayjobs.com/1"):
            self.assertIsNone(ff.site(bad), bad)
        self.assertEqual(ff.form_url("https://jobs.ashbyhq.com/org/1/application?embed=true"),
                         "https://jobs.ashbyhq.com/org/1/application")
        self.assertEqual(ff.form_url("https://jobs.ashbyhq.com/org/1"), "https://jobs.ashbyhq.com/org/1/application")

    def test_forbids_ai(self):
        for bad in ("Please do not use AI to write your application.", "Applications written with ChatGPT will not be considered.",
                    "We ask that you complete this without generative AI."):
            self.assertTrue(ff.forbids_ai(bad), bad)
        for ok in ("We study the use of AI in the military domain.", "Basic Python. We don't track hours. Our AI team is small.", None):
            self.assertFalse(ff.forbids_ai(ok), ok)


class Fill(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
            cls.pw = sync_playwright().start()
        except ImportError:
            raise unittest.SkipTest("playwright is not installed")
        try:
            cls.browser = cls.pw.chromium.launch(channel="chrome")
        except Exception:
            cls.pw.stop()
            raise unittest.SkipTest("Google Chrome is not installed")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.files = {k: Path(cls.tmp.name) / f"{k}.docx" for k in ("cv", "letter")}
        for p in cls.files.values():
            p.write_bytes(b"docx")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def run_on(self, html, why=""):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.set_content(html)
        return ff.fill(self.page, ANSWERS, self.files, why)

    def js(self, code):
        return self.page.evaluate(code)

    def test_greenhouse(self):
        r = self.run_on(GREENHOUSE)
        self.assertEqual(r["filled"], ["First Name*", "Email*", "Phone*", "Resume", "Cover Letter",
                                       "Do you possess valid work authorization in the United Kingdom?*"])
        self.assertEqual(r["left"], ["Please upload a writing sample*", "Can you come to the office?*",
                                     "Give three references*"])
        self.assertEqual(self.js("question_2.dataset.chosen"), "No")
        self.assertEqual(self.js("[resume, cover_letter].map(e => e.files[0].name)"), ["cv.docx", "letter.docx"])
        self.assertEqual(self.js("question_1.files.length"), 0)
        self.assertIsNone(self.js("window.sent || null"))              # never submitted

    def test_ashby(self):
        r = self.run_on(ASHBY)
        self.assertEqual(r["filled"], ["Name", "Do you now or will you require visa sponsorship for employment "
                                       "authorization in the United States?", "Resume", "Cover Letter", "Available Date"])
        self.assertEqual(r["left"], ["Are you able to work in the office four days per week?", "Technical Achievement",
                                     "What gender do you identify as?", "Which locations?"])
        self.assertEqual(self.js("[...document.querySelectorAll('button[aria-pressed=true]')].map(b => b.dataset.option)"),
                         ["yes"])
        self.assertEqual(self.js("date.value"), "06/01/2027")
        self.assertIn("orange", self.js("essay.closest('div').style.outline"))
        self.assertIsNone(self.js("window.sent || null"))

    def test_motivation_gets_the_approved_why(self):
        form = '<form>' + "".join(ENTRY.format(label=a, control=b) for a, b in [
            ("Motivation", '<textarea id="m"></textarea>'), ("Why Org A?", '<textarea id="short" maxlength="10"></textarea>'),
            ("Technical Achievement", '<textarea id="essay"></textarea>'), ("Resume", '<input type="file">')]) + "</form>"
        r = self.run_on(form, "I like meshes.\n\nA lot.")
        self.assertEqual((r["filled"], r["why"]), (["Motivation", "Resume"], ["Motivation"]))
        self.assertEqual(self.js("[m.value, short.value, essay.value]"), ["I like meshes.\n\nA lot.", "", ""])   # too long: not cut
        self.assertEqual(self.run_on(form)["filled"], ["Resume"])          # no approved why: left for the owner

    def test_a_page_that_wipes_its_fields_while_loading_is_filled_again(self):
        """The real Greenhouse page does this: its scripts reset the boxes shortly after they appear."""
        r = self.run_on(GREENHOUSE + "<script>setTimeout(() => { first_name.value = ''; email.value = ''; }, 1800)</script>")
        self.assertEqual(self.js("[first_name.value, email.value]"), ["Alex", "alex@example.org"])
        self.assertIn("First Name*", r["filled"])

    def test_a_box_wiped_the_moment_it_is_filled_is_tried_again(self):
        r = self.run_on(GREENHOUSE + "<script>first_name.addEventListener('input', () => { first_name.value = ''; }, {once: true})</script>")
        self.assertEqual(self.js("first_name.value"), "Alex")
        self.assertIn("First Name*", r["filled"])

    def test_a_value_the_page_refuses_is_reported_as_left(self):
        r = self.run_on(GREENHOUSE + "<script>setInterval(() => { email.value = ''; }, 50)</script>")
        self.assertIn("Email*", r["left"])
        self.assertIn("orange", self.js("email.parentElement.style.outline"))

    def test_form_that_forbids_ai_is_left_alone(self):
        with self.assertRaises(ff.FormError):
            self.run_on("<p>Please do not use AI in your answers.</p>" + ASHBY)
        self.assertEqual(self.js("document.getElementById('name').value"), "")

    def test_no_code_path_submits(self):
        src = Path(ff.__file__).read_text(encoding="utf-8")
        self.assertNotIn('press("Enter")', src)
        self.assertNotIn(".submit(", src)


if __name__ == "__main__":
    unittest.main()
