"""Form filler: made-up answers on small copies of the two form types, in headless Chrome. No network."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
                            ("Are you entitled to work in the UK without sponsorship?", "No")):
            self.assertEqual(ff.answer_for(label, a), want, label)

    def test_the_same_question_in_other_words(self):
        for label, want in (("First and Last Name", "Alex Example"), ("First Name, Last Name", "Alex Example"),
                            ("Last Name*", "Example"), ("E-mail", "alex@example.org"), ("Nom", "Alex Example"),
                            ("Numéro de téléphone", "+1 555 0100"), ("What is your current city?", "Springfield"),
                            ("Location (City)*", "Springfield")):
            self.assertEqual(self.ans(label), want, label)
        self.assertEqual(self.ans("How did you hear about us?*", heard="A friend"), "A friend")

    def test_project_questions(self):
        for label, hint in (("Technical Achievement", "What is your most significant technical achievement?"),
                            ("Technical Achievement", ""),
                            ("Provide an example of something impressive you have done, built or created that demonstrates your skill", ""),
                            ("Tell us about a project you are proud of.", ""),
                            ("Please tell us about the research project that you found most exciting. The project does not need to be in AI.", "")):
            self.assertTrue(ff.asks_project(label, hint), label)
        for label, hint in (("Please describe a research project that you are most proud of and why?", ""),
                            ("What recent advance do you find most exciting?", ""), ("Project start date", ""),
                            ("What project would you like to work on with our team?", ""), ("Motivation", ""),
                            ("Technical Achievement", "Describe one, and what you would do differently."),
                            ("Tell us about a team conflict in a project and how you solved it", "")):
            self.assertFalse(ff.asks_project(label, hint), label)

    def test_what_the_app_may_remember(self):
        q = lambda label, kind="text": ff.learnable(label, kind, "Example Institute")
        self.assertEqual(q("Have you used Example before?"), "have you used us before")
        self.assertEqual(q("Do you have a driving licence?*"), "do you have a driving licence")
        self.assertTrue(q("Are you legally eligible to work in Canada for any employer?", "yesno"))
        self.assertEqual(q("Veteran Status"), "veteran status")            # she asked to have every answer kept (2026-12-31)
        for label in ("Social security number", "Passport number",         # never stored
                      "Are you authorized to work where this job is based?", "Do you need sponsorship?",   # differs per job
                      "Can you come to our office four days a week?", "Does this timeline work for you?",
                      "Are you available for a 12 week internship?", "How did you hear about us?", "What are your salary expectations?",
                      "Have you applied to Example before?", "What do you like about our work?", "What are you excited about?", "",
                      "Data Consent", "I certify that all information is true", "Do you agree to the terms?"):   # each is a new promise
            self.assertIsNone(q(label), label)

    def test_us_permit_wordings_and_working_anywhere(self):
        a = {"us_authorized": "Yes", "us_sponsorship": "No", "uk_authorized": "No", "in_person": "Yes", "permit_details": "In the US: a permit."}
        for label, want in (("Are you legally eligible to work in the U.S.?*", "Yes"),
                            ("Are you presently authorized under U.S. immigration laws to work in the United States?*", "Yes"),
                            ("Will you now, or in the future, require sponsorship to work in the U.S.?", "No"),
                            ("Work Authorization (additional details)", "In the US: a permit."),
                            ("Are you willing and able to work in person in the office four days per week?", "Yes"),
                            ("Are you able to regularly attend the Springfield office in-person?*", "Yes"),
                            ("This role is in Springfield. If you are not currently local, are you willing to relocate? *", "Yes"),
                            ("Are you legally eligible to work in Canada for any employer?", None),
                            ("Do you need relocation assistance?", None)):
            self.assertEqual(ff.answer_for(label, a), want, label)

    def test_personal_questions_only_with_the_owners_answer(self):
        labels = {"gender": ("What is your gender identity?", "Gender", "I identify my gender as:"), "transgender": ("Do you identify as transgender?",),
                  "orientation": ("I identify my sexual orientation as:",), "hispanic": ("Are you Hispanic/Latino?",),
                  "ethnicity": ("Which ethnicity(ies) do you identify with? Please select all that apply.", "Race"),
                  "veteran": ("Veteran Status",), "disability": ("Do you have a disability?",), "age": ("What is your current age?",),
                  "communities": ("Which of the following communities do you belong to?",)}
        for key, names in labels.items():
            for label in names:
                self.assertIsNone(self.ans(label), label)
                self.assertEqual(self.ans(label, **{key: "x"}), "x", label)

    def test_learned_answers_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "learned.yaml"
            self.assertEqual(ff.load_learned(p), {})
            ff.learn({"do you drive": "Yes", "links": "a\nb"}, p)
            ff.learn({"do you drive": "No", "empty": " "}, p)
            self.assertEqual(ff.load_learned(p), {"do you drive": "No", "links": "a\nb"})
            ff.learn({"links": ""}, p, forget=True)
            self.assertEqual(ff.load_learned(p), {"do you drive": "No"})

    def test_why_questions(self):
        for yes in ("Motivation", "Motivation*", "Why do you want to work at Org A?", "Why are you interested in this role?",
                    "Why Org A?", "What motivates you to apply?", "Why this internship?"):
            self.assertTrue(ff.asks_why(yes), yes)
        for no in ("Technical Achievement", "Why did you leave your last job?", "Why do you want to work here, and describe a project",
                   "Why are you interested in this role? What is your biggest achievement?", "Why is the sky blue?", ""):
            self.assertFalse(ff.asks_why(no), no)

    def test_interest_in_the_company_is_a_why_question(self):
        for q in ("What interests you about Org A?", "What interests you about this internship, and why Org A?"):
            self.assertTrue(ff.asks_why(q), q)
        for q in ("What interests you about our work, and which paper would you improve?", "What interests you about this role? Give an example of a project."):
            self.assertFalse(ff.asks_why(q), q)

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

    def test_address_questions(self):
        a = {"street": "Example Street", "city": "Exampletown", "postal_code": "00000", "state": "Ohio", "country": "United States", "location": "Here"}
        for label, want in (("Street name", "Example Street"), ("City*", "Exampletown"), ("City or Town", "Exampletown"), ("Postal Code", "00000"),
                            ("ZIP code", "00000"), ("State", "Ohio"), ("Country", "United States"), ("Address Line 1", None),
                            ("Current city", "Here"),
                            ("Neighborhood or City*", "Exampletown"), ("What city do you live in?", "Exampletown"), ("City of birth", None), ("Country Phone Code", None), ("Country of citizenship", None), ("School city", None)):
            self.assertEqual(ff.answer_for(label, a), want, label)
        self.assertEqual(ff.answer_for("Address Line 1*", {**a, "address": "1 Example Street"}), "1 Example Street")

    def test_how_did_you_hear_takes_something_true_enough(self):
        """The owner: "just pick something". Never one that names a person or an event."""
        q = next(x for x in ff.questions() if x["id"] == "heard")
        for offered, want in ((["Employee Referral", "LinkedIn", "Alumni Network"], 2), (["Select One", "Career Fair", "Company Website", "LinkedIn"], 2),
                              (["Referral", "Other"], 1), (["Select One", "Agency", "Print magazine"], 2), (["Employee referral", "Campus event"], None)):
            self.assertEqual(ff._matching(q, "Through alumni", offered), [] if want is None else [want], offered)

    def test_pronouns_and_extension(self):
        a = {"pronouns": "She/her", "phone_ext": "0", "phone": "1"}
        self.assertEqual([ff.answer_for(x, a) for x in ("Pronouns", "What are your preferred pronouns?", "Phone Extension")], ["She/her", "She/her", "0"])
        q = next(x for x in ff.questions() if x["id"] == "pronouns")
        self.assertEqual(ff._matching(q, "She/her", ["He/Him/His", "She/Her/Hers", "She/They"]), [1])

    def test_school_graduation_citizenship_and_other_website(self):
        a = {"school": "Example University", "graduation": "May 2030", "graduation_month": "May", "graduation_year": "2030",
             "citizenship": "Czech Republic", "website": "https://example.org", "company": "Lab A"}
        for label, want in (("School or University*", a["school"]), ("Expected graduation date", "May 2030"), ("When do you graduate?", "May 2030"),
                            ("Graduation year", "2030"), ("End date month", "May"), ("Country of Citizenship", "Czech Republic"), ("Nationality", "Czech Republic"),
                            ("Are you a U.S. citizen?", None), ("Citizenship status", None), ("Other website", a["website"]), ("URL", a["website"]),
                            ("Websites", a["website"]), ("Current company", "Lab A"), ("Current or most recent employer", "Lab A"), ("Company", None)):
            self.assertEqual(ff.answer_for(label, a), want, label)

    def test_graduation_and_country_in_a_menu(self):
        q = {x["id"]: x for x in ff.questions()}
        for offered, want in ((["May 2029", "May 2030"], [1]), (["Fall 2029", "Spring 2030", "Fall 2030"], [1]), (["2029", "2030", "2031 or later"], [1]),
                              (["May/June 2030", "December 2030"], [0]), (["2028", "2029"], [])):
            self.assertEqual(ff._matching(q["graduation"], "May 2030", offered), want, offered)
        for offered, want in ((["Slovakia", "Czechia"], [1]), (["Czechia (Czech Republic)"], [0]), (["Slovakia"], [])):
            self.assertEqual(ff._matching(q["citizenship"], "Czech Republic", offered), want, offered)

    def test_current_company_goes_by_the_kind_of_job(self):
        a = {"company": "Center C", "company_rights": "Group R", "company_graphics": "Lab G"}
        for text, want in (("Human rights investigations with OSINT methods", "Group R"), ("Robot perception, 3D geometry and computer vision", "Lab G"),
                           ("Data engineering and dashboards", "Center C"), ("", "Center C")):
            self.assertEqual(ff.for_job(a, text)["company"], want, text)
        self.assertEqual(ff.for_job({"company": "Center C"}, "Human rights and OSINT")["company"], "Center C")
        self.assertEqual(ff.for_job({}, "Human rights and OSINT"), {})

    def test_place_with_the_country_written_short(self):
        self.assertTrue(ff.same_place("Springfield, RI, United States", "Springfield, RI, USA"))

    def test_forbids_ai(self):
        for bad in ("Please do not use AI to write your application.", "Applications written with ChatGPT will not be considered.",
                    "Do not use AI in your application or during interviews.", "AI is not permitted in cover letters or interviews.",
                    "Please do not use AI tools at any stage of the hiring or interview process.",
                    "We do not view AI-generated submissions favorably.", "Do not use ChatGPT for your motivation statement or interviews.",
                    "We don't treat AI kindly, so do not use it or any LLM.", "We do not expect AI in your application, but experience.",
                    "We ask that you complete this without generative AI."):
            self.assertTrue(ff.forbids_ai(bad), bad)
        self.assertEqual(ff.ai_rule("We build robots. Please do not use AI to write your application. Thanks!"), "Please do not use AI to write your application")
        self.assertEqual(ff.ai_rule("We build robots."), "")
        for ok in ("The use of AI or recording tools during live interviews is not permitted unless approved in advance.",
                   "AI-first culture: We don’t treat AI as a demo, we use it to build better products.",
                   "We do not expect every intern to arrive with expertise in both AI and systems security.",
                   "We study the use of AI in the military domain.", "Basic Python. We don't track hours. Our AI team is small.", None):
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

    def run_on(self, html, why="", **more):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.set_content(html)
        return ff.fill(self.page, ANSWERS, more.pop("files", self.files), why, **more)

    def js(self, code):
        return self.page.evaluate(code)

    def test_greenhouse(self):
        r = self.run_on(GREENHOUSE)
        self.assertEqual(r["filled"], ["First Name*", "Email*", "Phone*", "Resume", "Cover Letter",
                                       "Do you possess valid work authorization in the United Kingdom?*"])
        self.assertEqual(r["left"], ["Please upload a writing sample*", "Can you come to the office?*",
                                     "Give three references*"])
        self.assertEqual(r["must"], r["left"])                         # all three are required
        self.assertEqual(self.js("document.querySelectorAll('[style*=orange]').length"), 3)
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
        self.assertLessEqual(set(r["must"]), set(r["left"]))
        self.assertEqual(self.js("document.querySelectorAll('[style*=orange]').length"), len(r["must"]))      # only these are orange
        self.assertEqual(self.js("[...document.querySelectorAll('button[aria-pressed=true]')].map(b => b.dataset.option)"),
                         ["yes"])
        self.assertEqual(self.js("date.value"), "06/01/2027")
        self.assertIsNone(self.js("window.sent || null"))

    def test_motivation_gets_the_approved_why(self):
        form = '<form>' + "".join(ENTRY.format(label=a, control=b) for a, b in [
            ("Motivation", '<textarea id="m"></textarea>'), ("Why Org A?", '<textarea id="short" maxlength="10"></textarea>'),
            ("Technical Achievement", '<textarea id="essay"></textarea>'), ("Resume", '<input type="file">')]) + "</form>"
        r = self.run_on(form, "I like meshes.\n\nA lot.")
        self.assertEqual((r["filled"], r["why"]), (["Motivation", "Resume"], ["Motivation"]))
        self.assertEqual(self.js("[m.value, short.value, essay.value]"), ["I like meshes.\n\nA lot.", "", ""])   # too long: not cut
        self.assertEqual(self.run_on(form)["filled"], ["Resume"])          # no approved why: left for the owner

    def test_project_box_and_learned_answers(self):
        r = self.run_on(ASHBY, project="I built a mesh tool.", org="Org A", learned={
            "are you able to work in the office four days per week": "No", "which locations": "New York"})
        self.assertEqual(self.js("essay.value"), "I built a mesh tool.")
        self.assertEqual(r["why"], ["Technical Achievement"])              # listed as "read this one"
        self.assertTrue(self.js("l1.checked"))
        self.assertIn("Which locations?", r["filled"])
        self.assertEqual(self.js("[...document.querySelectorAll('button[aria-pressed=true]')].map(b => b.dataset.option)"),
                         ["yes", "no"])
        r = self.run_on(ASHBY, project="I built a mesh tool.", learned={"technical achievement": "My own words."})
        self.assertEqual(self.js("essay.value"), "My own words.")          # what she wrote before wins

    def test_experience_question_is_ticked_when_a_fact_says_so(self):
        tick = "".join(f'<input type="radio" name="t" id="t{i}"><label for="t{i}">{o}</label>' for i, o in enumerate(["Yes", "No"]))
        form = "<form>" + ENTRY.format(label="Do you have experience with Docker?", control=tick) + ENTRY.format(label="Resume", control='<input type="file">') + "</form>"
        r = self.run_on(form, write=lambda f: "Yes")
        self.assertEqual((self.js("[t0.checked, t1.checked]"), r["left"], r["why"]), ([True, False], [], ["Do you have experience with Docker?"]))
        self.assertEqual(self.run_on(form, write=lambda f: "")["left"], ["Do you have experience with Docker?"])

    def test_boxes_nothing_fits_are_written(self):
        form = "<form>" + "".join(ENTRY.format(label=a, control=b) for a, b in [
            ("Which tools have you built?", '<textarea id="t" maxlength="500"></textarea>'), ("What was a hard bug?", '<textarea id="h"></textarea>'),
            ("Resume", '<input type="file">')]) + "</form>"
        asked = []
        def write(f):
            asked.append((f["label"], f["max"]))
            return "I built a mesh tool." if "tools" in f["label"] else ""
        with mock.patch.object(ff, "learned_path", lambda: Path(self.tmp.name) / "learned.yaml"):
            r = self.run_on(form, write=write)
            self.assertEqual(asked, [("Which tools have you built?", 500), ("What was a hard bug?", 0)])
            self.assertEqual(self.js("[t.value, h.value]"), ["I built a mesh tool.", ""])
            self.assertEqual((r["left"], r["why"]), (["What was a hard bug?"], ["Which tools have you built?"]))
            self.js("t.value = 'I built two.'")
            self.assertEqual(ff.typed(self.page), {"which tools have you built": "I built two."})     # her change is kept
            ff.remember("What draws you to our tools?", "long", "I would like to test meshes.", "Org A", False)
            self.assertEqual(ff.known(ff.load_learned(), "What draws you to our tools?", "Org A"), "I would like to test meshes.")
            self.assertIsNone(ff.known(ff.load_learned(), "What draws you to our tools?", "Org B"))

    def test_internship_links_and_about_you_boxes(self):
        """Wording from two real Ashby forms (2026-12-31) whose boxes stayed empty."""
        radio = "".join(f'<input type="radio" name="t" id="t{i}"><label for="t{i}">{o}</label>' for i, o in enumerate(["Voluntary internship", "Mandatory Internship"]))
        form = "<form>" + "".join(ENTRY.format(label=a, control=b) for a, b in [
            ("Duration of the internship", '<input id="d">'), ("Type of Internship", radio), ("Links", '<input id="links">'),
            ("GITHUB, LINKEDIN OR WEBSITE URL", '<input id="one">'), ("Tell us about yourself", '<textarea id="me"></textarea>'),
            ("What are some examples of your extraordinary accomplishments?", '<textarea id="best"></textarea>'),
            ("Tell us about yourself and your salary", '<textarea id="other"></textarea>'), ("Resume", '<input type="file">')]) + "</form>"
        mine = {"months": "3.5 months (May 15 to September 1)", "internship_type": "Voluntary", "github": "https://github.com/alex",
                "linkedin": "https://www.linkedin.com/in/alex", "website": "https://github.com/alex"}
        with mock.patch.dict(ANSWERS, **mine):
            r = self.run_on(form, "I study meshes.", project="I built a mesh tool.", learned={"type of internship": "Mandatory Internship"})
        self.assertEqual(self.js("[d.value, t0.checked, t1.checked, links.value, one.value, me.value, best.value]"),
                         [mine["months"], True, False, "https://www.linkedin.com/in/alex, https://github.com/alex", "https://github.com/alex",
                          "I study meshes.", "I built a mesh tool."])
        self.assertEqual(r["left"], ["Tell us about yourself and your salary"])
        self.assertEqual(r["why"], ["Tell us about yourself", "What are some examples of your extraordinary accomplishments?"])   # to read

    def test_personal_answers_in_each_forms_own_words(self):
        tick = lambda kind, name, opts: "".join(f'<input type="{kind}" name="{name}" id="{name}{i}"><label for="{name}{i}">{o}</label>'
                                                for i, o in enumerate(opts))
        box = lambda label, opts, kind="radio": ENTRY.format(label=label, control=tick(kind, "q" + str(abs(hash(label))), opts))
        form = "<form>" + box("What is your gender identity?", ["Male", "Female", "I prefer not to answer"]) \
            + box("Veteran Status", ["I am not a protected veteran", "I identify as one or more", "I don\u2019t wish to answer"]) \
            + box("Which ethnicity(ies) do you identify with?", ["Asian or Asian American", "White", "Other"], "checkbox") \
            + box("Which location(s) are you willing and able to be in?", ["Springfield", "Shelbyville", "Other"], "checkbox") \
            + box("Data Consent", ["I agree"], "checkbox") + ENTRY.format(label="Resume", control='<input type="file">') + "</form>"
        on = "[...document.querySelectorAll('input:checked')].map(e => e.labels[0].innerText)"
        with mock.patch.dict(ANSWERS, gender="Woman", veteran="Prefer not to answer", ethnicity="Asian; White", all_locations="Yes"):
            r = self.run_on(form)
        self.assertEqual(self.js(on), ["Female", "I don\u2019t wish to answer", "Asian or Asian American", "White", "Springfield", "Shelbyville"])
        self.assertEqual(r["left"], ["Data Consent"])
        with mock.patch.dict(ANSWERS, ethnicity="Middle Eastern"):              # not offered: "Other", as she asked
            self.run_on(form)
        self.assertEqual(self.js(on), ["Other"])
        with mock.patch.dict(ANSWERS, ethnicity="Middle Eastern"):              # no "Other" either: hers to decide
            self.run_on(form.replace("Other", "Unknown"))
        self.assertEqual(self.js(on), [])

    def test_age_finds_its_range(self):
        q = next(q for q in ff.questions() if q["id"] == "age")
        for offered, want in ((["Under 30", "30-39", "60 or older", "I prefer not to answer"], [0]), (["Under 18", "18 - 24", "25\u201334", "65+"], [1]),
                              (["18-21", "22 or older"], [1]), (["30-39", "Over 40"], [])):
            self.assertEqual(ff._matching(q, "22", offered), want, offered)

    def test_two_answers_in_a_drop_down_that_allows_several(self):
        extra = """<div class="select__container"><label for="so">I identify my sexual orientation as:</label>
          <div class="select__value-container--is-multi"><span id="shown"></span><input id="so" role="combobox"></div><div id="menu"></div></div>
          <script>so.onclick = () => { menu.innerHTML = ""; for (const t of ["Asexual", "Lesbian and/or gay", "Bisexual, pansexual, and/or queer"]) {
            const o = document.createElement("div"); o.setAttribute("role", "option"); o.innerText = t;
            o.onclick = () => { shown.innerHTML += "<b class=select__multi-value>" + t + "</b>"; menu.innerHTML = ""; }; menu.append(o); } }</script><button type="submit">"""
        html = GREENHOUSE.replace('<button type="submit">', extra)
        with mock.patch.dict(ANSWERS, orientation="Gay; Queer"):
            self.run_on(html)
            self.assertEqual(self.js("[...shown.children].map(e => e.innerText)"), ["Lesbian and/or gay", "Bisexual, pansexual, and/or queer"])
            r = self.run_on(html.replace("--is-multi", ""))                 # only one allowed: hers to decide
            self.assertIn("I identify my sexual orientation as:", r["left"])

    def test_personal_answer_in_a_drop_down(self):
        with mock.patch.dict(ANSWERS, disability_physical="No"):
            self.run_on(GREENHOUSE.replace("Can you come to the office?*", "I have a physical disability:"))
        self.assertEqual(self.js("question_3.dataset.chosen"), "No")

    def test_drop_down_outside_a_field_wrapper(self):
        """The personal questions on real Greenhouse forms: the choice is shown a few levels above the input."""
        extra = """<div class="select__container"><label for="vet">Veteran Status</label><div><div id="shown"></div><div><input id="vet" role="combobox"
          onclick="menu.innerHTML = '<div role=option onclick=&quot;shown.innerHTML=\\'<b class=select__single-value>x</b>\\'; menu.innerHTML=\\'\\'&quot;>Decline To Self Identify</div>'">
          </div></div><div id="menu"></div></div><button type="submit">"""
        with mock.patch.dict(ANSWERS, veteran="Prefer not to answer"):
            r = self.run_on(GREENHOUSE.replace('<button type="submit">', extra))
            self.assertIn("Veteran Status", r["filled"])
            several = extra.replace("select__single-value", "select__multi-value")     # a list that allows several choices
            self.assertIn("Veteran Status", self.run_on(GREENHOUSE.replace('<button type="submit">', several))["filled"])

    def test_her_own_project_text_from_the_answers_page_wins(self):
        with mock.patch.dict(ANSWERS, project="My words."):
            self.run_on(ASHBY, project="A story.")
        self.assertEqual(self.js("essay.value"), "My words.")

    def test_city_list_that_spells_out_the_state(self):
        """Like the real Greenhouse box: only typing the city, key by key, brings up places."""
        self.assertTrue(ff.same_place("Springfield, RI, United States", "Springfield, Rhode Island, United States"))
        for other in ("Springfield, Utah, United States", "Springfield, United States", "East Springfield, Rhode Island, United States"):
            self.assertFalse(ff.same_place("Springfield, RI, United States", other), other)
        form = GREENHOUSE + """<form></form><script>
          document.getElementById("application-form").insertAdjacentHTML("beforeend", `<div class="field-wrapper"><label for="city">Location (City)*</label>
            <input id="city" role="combobox"><div id="cities"></div></div>`);
          city.onkeyup = () => { cities.innerHTML = ""; if (city.value !== "Springfield") return;
            for (const t of ["Springfield, Utah, United States", "Springfield, Rhode Island, United States"]) {
              const o = document.createElement("div"); o.setAttribute("role", "option"); o.innerText = t;
              o.onclick = () => { city.dataset.chosen = t; cities.innerHTML = ""; }; cities.append(o); } };</script>"""
        with mock.patch.dict(ANSWERS, location="Springfield, RI, United States"):
            r = self.run_on(form)
        self.assertEqual(self.js("city.dataset.chosen"), "Springfield, Rhode Island, United States")
        self.assertIn("Location (City)*", r["filled"])

    def test_word_limit_is_respected(self):
        form = "<form>" + ENTRY.format(label="Tell us about a project you are proud of. Please use 4 words or less.",
                                       control='<textarea id="p"></textarea>') + ENTRY.format(label="Resume", control='<input type="file">') + "</form>"
        self.assertEqual(self.run_on(form, project="I built a mesh tool.")["why"], [])
        self.assertEqual(self.js("p.value"), "")

    def test_what_she_typed_herself_is_read_back(self):
        self.run_on(ASHBY)
        self.js("""() => { essay.value = "Mine."; l1.checked = true; g1.checked = true;
                           document.querySelectorAll('button[data-option=yes]')[1].click(); }""")
        self.assertEqual(ff.typed(self.page, "Org A"), {
            "technical achievement": "Mine.", "which locations": "New York", "what gender do you identify as": self.js("g1.labels[0].innerText"),
            "are you able to work in the office four days per week (for Org A)": "Yes"})     # an office differs per company
        self.assertEqual(ff.typed(self.page).get("are you able to work in the office four days per week"), None)     # which company? not kept

    def test_her_change_to_a_filled_box_is_kept_for_that_company(self):
        form = "<form>" + "".join(ENTRY.format(label=a, control=b) for a, b in [
            ("Email", '<input id="e">'), ("Tell us about yourself", '<textarea id="me"></textarea>'), ("Why Org A?", '<textarea id="w"></textarea>'),
            ("Resume", '<input type="file">')]) + "</form>"
        self.run_on(form, "I study meshes.", org="Org A")
        self.assertEqual(ff.typed(self.page, "Org A", ANSWERS), {})                 # nothing changed: nothing to keep
        self.js("() => { e.value = 'other@example.org'; me.value = 'I draw meshes.'; w.value = 'My own why.'; }")
        kept = ff.typed(self.page, "Org A", ANSWERS)
        self.assertEqual(kept, {"email (for Org A)": "other@example.org", "tell us about yourself": "I draw meshes."})     # a Why belongs to its job
        self.run_on(form, "I study meshes.", org="Org A", learned=kept)
        self.assertEqual(self.js("[e.value, me.value]"), ["other@example.org", "I draw meshes."])
        self.run_on(form, "I study meshes.", org="Org B", learned=kept)
        self.assertEqual(self.js("[e.value, me.value]"), [ANSWERS["email"], "I draw meshes."])

    def test_what_is_kept_of_what_she_typed(self):
        keep = lambda label, value="Yes", kind="text", org="Org A": ff.to_keep([{"label": label, "kind": kind, "value": value}], {"salary": "Open"}, org)
        self.assertEqual(keep("Do you drive?"), {"do you drive": "Yes"})
        self.assertEqual(keep("What are your salary expectations?", "50000"), {"what are your salary expectations (for Org A)": "50000"})
        self.assertEqual(keep("Hardest bug?", "Org A has one.", "long"), {"hardest bug (for Org A)": "Org A has one."})
        for label in ("I agree to the terms", "I confirm this is my own work", "Did you use AI to write your answers?", "Passport number",
                      "Do you need sponsorship?", "Why do you want to work here?"):
            self.assertEqual(keep(label), {}, label)
        self.assertEqual(keep("What is your notice period and start date?", org=""), {})

    def test_pdf_shown_by_name_counts_as_attached(self):
        """Ashby empties the file input and shows the file's name instead."""
        pdf = Path(self.tmp.name) / "cv.pdf"
        pdf.write_bytes(b"%PDF")
        form = "<form>" + ENTRY.format(label="Resume", control="""<input type="file" onchange="this.insertAdjacentHTML('afterend',
            '<p>' + this.files[0].name + '</p>'); this.value = ''">""") + "</form>"
        self.assertEqual(self.run_on(form, files={"cv": pdf, "letter": pdf})["filled"], ["Resume"])

    def test_greenhouse_tick_boxes_are_read_under_their_question(self):
        """The question is in the legend; each label is only one answer."""
        group = lambda id, legend, names: f'<div class="field-wrapper"><fieldset class="checkbox" aria-required="true"><legend>{legend}<span>*</span></legend>' + "".join(
            f'<div><input type="checkbox" required id="{id}_{i}" name="{id}[]"><label for="{id}_{i}">{n}</label></div>' for i, n in enumerate(names)) + "</fieldset></div>"
        html = GREENHOUSE.replace('<button type="submit">', group("ai", "Do you consent to the use of an AI interview assistant to help with note-taking during your conversation?", ["Yes, I consent.", "No, I've updated my preference in the link below."])
                                  + group("true", "By submitting this application, I affirm that all statements are accurate and truthful.", ["I agree"])
                                  + group("odd", "Which of these do you like?", ["Tea", "Coffee"]) + '<button type="submit">')
        with mock.patch.dict(ANSWERS, ai_notes="Yes", consent="Yes"):
            r = self.run_on(html)
        self.assertEqual(self.js("[ai_0, ai_1, true_0, odd_0, odd_1].map(e => e.checked)"), [True, False, True, False, False])
        self.assertEqual([x for x in r["left"] if "like" in x], ["Which of these do you like?*"])

    def test_phone_number_next_to_the_text_message_choices(self):
        radio = lambda g, i, n: f'<label for="{g}{i}">{n}</label><input type="radio" name="{g}" id="{g}{i}">'
        form = "<form>" + ENTRY.format(label="Phone", control='<input id="tel" type="tel" required>' + radio("sms", 1, "Yes - I consent to receiving SMS text messages") + radio("sms", 2, "No - I do not consent to receiving SMS text messages")) \
            + ENTRY.format(label="Number", control='<input id="tel2" type="tel">') + ENTRY.format(label="Resume", control='<input type="file">') + "</form>"
        with mock.patch.dict(ANSWERS, sms="Yes"):
            r = self.run_on(form)
        self.assertEqual(self.js("[tel.value, tel2.value, sms1.checked]"), ["+1 555 0100", "+1 555 0100", True])
        self.assertEqual(r["left"], [])

    def test_salary_box_that_only_takes_a_number(self):
        form = "<form>" + ENTRY.format(label="What is your target annual salary (*gross*)?", control='<input id="pay" type="number">') \
            + ENTRY.format(label="What are your salary expectations?", control='<input id="words">') + ENTRY.format(label="Resume", control='<input type="file">') + "</form>"
        with mock.patch.dict(ANSWERS, salary="Open", salary_us="90000", salary_other="40000", job_country="other"):
            self.run_on(form)
        self.assertEqual(self.js("[pay.value, words.value]"), ["40000", "Open"])

    def test_school_list_that_answers_slowly(self):
        """The real list is searched on the site's server: the options can take a few seconds."""
        slow = """<div class="field-wrapper"><label for="school--0">School*</label><input id="school--0" role="combobox" oninput="clearTimeout(window.t); if (this.value) window.t = setTimeout(() => {
          sl.innerHTML = ''; for (const n of ['Example University', 'New Example University']) { const o = document.createElement('div'); o.setAttribute('role', 'option'); o.innerText = n;
            o.onclick = () => { document.getElementById('school--0').dataset.chosen = n; sl.innerHTML = ''; }; sl.append(o); } }, 2200)"><div id="sl"></div></div>"""
        with mock.patch.dict(ANSWERS, school="Example University"):
            r = self.run_on(GREENHOUSE.replace('<button type="submit">', slow + '<button type="submit">'))
        self.assertEqual(self.js("document.getElementById('school--0').dataset.chosen"), "Example University")
        self.assertIn("School*", r["filled"])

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

    def test_form_that_forbids_ai_is_filled_in_and_flagged(self):
        """Owner decision 2026-12-31: do the whole thing, flag it, she checks."""
        r = self.run_on("<p>Please do not use AI in your answers.</p>" + ASHBY)
        self.assertEqual(r["no_ai"], "Please do not use AI in your answers")
        self.assertNotEqual(self.js("document.getElementById('name').value"), "")
        self.assertEqual(self.run_on(ASHBY)["no_ai"], "")

    def test_a_statement_about_using_ai_is_always_hers(self):
        for label in ("I confirm that I did not use AI to write this application", "I certify that my answers are true and my own work", "Did you use AI tools to prepare your application?",
                      "I acknowledge the AI usage policy", "I affirm this application was written without generative AI",
                      "I haven’t used ChatGPT for my answers", "No part of this application was generated by AI", "This is entirely my own writing"):
            self.assertTrue(ff.about_her_ai_use(label), label)
        for label in ("May an AI assistant take notes in your interview?", "I certify that the information is true and complete", "Do you consent to our privacy policy?",
                      "Are you proficient with using coding agents for development? Briefly describe your experience.", "Describe a project where you used AI",
                      "Tell us about a research project. It does not need to be in AI.",
                      "We use AI to help review applications. Do you consent?"):
            self.assertFalse(ff.about_her_ai_use(label), label)

    def test_no_code_path_submits(self):
        src = Path(ff.__file__).read_text(encoding="utf-8")
        self.assertNotIn('press("Enter")', src)
        self.assertNotIn(".submit(", src)


class Learned(unittest.TestCase):
    def test_answers_saved_and_read_at_the_same_time_are_all_kept(self):
        import tempfile
        from concurrent.futures import ThreadPoolExecutor
        from jobsearch.agents import formfill
        with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(8) as pool:
            p = Path(tmp) / "learned.yaml"
            jobs = [pool.submit(f) for n in range(40) for f in (lambda n=n: formfill.learn({f"q{n}": "a"}, p), lambda: formfill.load_learned(p))]
            for j in jobs:
                j.result()
            self.assertEqual(len(formfill.load_learned(p)), 40)


if __name__ == "__main__":
    unittest.main()
